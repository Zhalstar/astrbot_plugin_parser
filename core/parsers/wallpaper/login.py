"""Steam QR login flow and credential parsing for Wallpaper Engine."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncGenerator
from io import BytesIO
from typing import TYPE_CHECKING, Any

import aiohttp
from astrbot.api import logger

from ...constants import COMMON_HEADER
from ...models import LoginEvent, LoginStatus
from ...models.login import LoginCredential

if TYPE_CHECKING:
    from ...config import PluginConfig

STEAM_AUTH_API = "https://api.steampowered.com/IAuthenticationService"
STEAM_CLIENT_PLATFORM = 1  # EAuthTokenPlatformType_SteamClient
STEAM_OS_WIN10 = 16
POLL_TIMEOUT_SECONDS = 60
SCANNED_GRACE_SECONDS = 30
ERESULT_OK = 1
ERESULT_EXPIRED = 27
RETRYABLE_ERESULTS = frozenset({10, 16, 20, 35, 84})  # Busy/Timeout/Unavailable/TryAnotherCM/RateLimit
MAX_TRANSIENT_ERRORS = 3


class _SteamAuthEResultError(RuntimeError):
    """Raised when Steam returns a non-OK x-eresult header for auth polling."""

    def __init__(self, eresult: int) -> None:
        super().__init__(f"Steam auth EResult={eresult}")
        self.eresult = eresult


def render_qr_png(url: str) -> bytes:
    """Render a Steam QR challenge URL into PNG bytes."""
    import qrcode  # type: ignore[import-not-found]

    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def decode_jwt_payload(token: str) -> dict[str, Any]:
    """Decode JWT payload without signature verification (local metadata only)."""
    parts = token.strip().split(".")
    if len(parts) != 3:
        return {}
    segment = parts[1]
    padding = "=" * (-len(segment) % 4)
    try:
        raw = base64.urlsafe_b64decode(segment + padding)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def is_refresh_token_valid(token: str, *, now: float | None = None) -> bool | None:
    """Return True if JWT exp is in the future, False if expired, None if unknown."""
    payload = decode_jwt_payload(token)
    if not payload:
        return None
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return None
    return exp > (time.time() if now is None else now) + 30


def extract_steamid_from_token(token: str) -> int:
    """Extract SteamID64 from a Steam refresh token JWT `sub` claim."""
    sub = decode_jwt_payload(token).get("sub")
    if isinstance(sub, str) and sub.isdigit():
        return int(sub)
    if isinstance(sub, int) and sub > 0:
        return sub
    return 0


def parse_steam_credential_blob(raw: str) -> tuple[str, str]:
    """Parse (account_name, refresh_token) from JSON or bare JWT stored in cookies."""
    text = raw.strip()
    if not text:
        return "", ""
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return "", ""
        if isinstance(data, dict):
            account = str(data.get("account_name") or "").strip()
            token = str(data.get("refresh_token") or "").strip()
            return account, token
        return "", ""
    if text.count(".") == 2 and "=" not in text and ";" not in text:
        return "", text
    return "", ""


def extract_web_cookies(raw: str) -> str:
    """Return raw cookie string only when it is HTTP cookie text, not Steam JWT/JSON."""
    text = raw.strip()
    if not text:
        return ""
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return ""
        if isinstance(data, dict):
            return str(data.get("web_cookies") or "").strip()
        return ""
    if text.count(".") == 2 and "=" not in text and ";" not in text:
        return ""
    return text


def resolve_steam_credentials(config: PluginConfig) -> tuple[str, str]:
    """Resolve (account_name, refresh_token) from saved wallpaper credentials."""
    return parse_steam_credential_blob(config.get_cookies("wallpaper"))


class SteamQRLogin:
    """Official Steam IAuthenticationService QR code login flow."""

    def __init__(self, proxy: str | None = None, timeout: float = 15.0) -> None:
        self._proxy = proxy
        self._timeout = timeout

    async def _post_auth(
        self, session: aiohttp.ClientSession, method: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        url = f"{STEAM_AUTH_API}/{method}/v1/"
        form = {"input_json": json.dumps(payload, separators=(",", ":"))}
        async with session.post(url, data=form, proxy=self._proxy) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Steam auth HTTP {resp.status}")
            raw_eresult = (resp.headers.get("x-eresult") or "").strip()
            if raw_eresult.isdigit():
                eresult = int(raw_eresult)
                if eresult != ERESULT_OK:
                    raise _SteamAuthEResultError(eresult)
            data = await resp.json(content_type=None)
        if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
            raise RuntimeError("Invalid Steam auth response")
        return data["response"]

    async def run(self) -> AsyncGenerator[LoginEvent | LoginCredential, None]:
        """Yield QR image and confirmed Steam refresh token credential."""
        timeout = aiohttp.ClientTimeout(total=self._timeout)
        headers = {"User-Agent": COMMON_HEADER["User-Agent"]}
        try:
            async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
                started = await self._post_auth(
                    session,
                    "BeginAuthSessionViaQR",
                    {
                        "device_friendly_name": "AstrBot Wallpaper Parser",
                        "platform_type": STEAM_CLIENT_PLATFORM,
                        "device_details": {
                            "device_friendly_name": "AstrBot Wallpaper Parser",
                            "platform_type": STEAM_CLIENT_PLATFORM,
                            "os_type": STEAM_OS_WIN10,
                        },
                        "website_id": "Client",
                    },
                )
                client_id = str(started.get("client_id") or "")
                request_id = str(started.get("request_id") or "")
                challenge_url = str(started.get("challenge_url") or "")
                interval = max(2.0, min(10.0, float(started.get("interval") or 5.0)))
                if not client_id or not request_id or not challenge_url:
                    yield LoginEvent(LoginStatus.FAILED)
                    return

                yield LoginEvent(LoginStatus.QR_READY, qr_code=render_qr_png(challenge_url))
                deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
                scanned_sent = False
                transient_errors = 0

                while (remaining := deadline - time.monotonic()) > 0:
                    await asyncio.sleep(min(interval, remaining))
                    poll_remaining = deadline - time.monotonic()
                    if poll_remaining <= 0:
                        break
                    try:
                        polled = await asyncio.wait_for(
                            self._post_auth(
                                session,
                                "PollAuthSessionStatus",
                                {"client_id": client_id, "request_id": request_id},
                            ),
                            timeout=min(self._timeout, poll_remaining),
                        )
                    except TimeoutError:
                        if time.monotonic() >= deadline:
                            break
                        transient_errors += 1
                        if transient_errors > MAX_TRANSIENT_ERRORS:
                            raise
                        continue
                    except _SteamAuthEResultError as exc:
                        if exc.eresult in RETRYABLE_ERESULTS:
                            transient_errors += 1
                            if transient_errors <= MAX_TRANSIENT_ERRORS:
                                continue
                        raise
                    transient_errors = 0
                    if new_client_id := polled.get("new_client_id"):
                        client_id = str(new_client_id)
                    if polled.get("had_remote_interaction") and not scanned_sent:
                        scanned_sent = True
                        deadline = max(
                            deadline, time.monotonic() + SCANNED_GRACE_SECONDS
                        )
                        yield LoginEvent(LoginStatus.SCANNED)

                    refresh_token = str(polled.get("refresh_token") or "").strip()
                    if refresh_token:
                        account_name = str(polled.get("account_name") or "").strip()
                        credential = json.dumps(
                            {
                                "account_name": account_name,
                                "refresh_token": refresh_token,
                            },
                            ensure_ascii=False,
                        )
                        yield LoginCredential(credential)
                        return

                yield LoginEvent(LoginStatus.EXPIRED)
        except _SteamAuthEResultError as exc:
            if exc.eresult == ERESULT_EXPIRED:
                yield LoginEvent(LoginStatus.EXPIRED)
            else:
                logger.warning(
                    "[wallpaper] Steam QR login ended with EResult=%d", exc.eresult
                )
                yield LoginEvent(LoginStatus.FAILED)
        except ImportError:
            logger.warning("[wallpaper] QR login requires the 'qrcode' package")
            yield LoginEvent(LoginStatus.FAILED)
        except Exception as exc:
            logger.warning("[wallpaper] Steam QR login failed (%s)", type(exc).__name__)
            yield LoginEvent(LoginStatus.FAILED)

    @staticmethod
    async def check(cookies: str) -> bool | None:
        """Verify stored Steam refresh token expiration locally."""
        _, token = parse_steam_credential_blob(cookies)
        if token:
            return is_refresh_token_valid(token)
        web = extract_web_cookies(cookies)
        if web and "steamLoginSecure=" in web:
            return None
        return False if cookies.strip() else None
