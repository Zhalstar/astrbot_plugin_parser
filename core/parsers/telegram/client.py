"""Telethon client pool and official QR login flow for Telegram."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncGenerator
from io import BytesIO
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import qrcode
from PIL import Image

from astrbot.api import logger

from ...models import LoginEvent, LoginStatus
from ...models.login import LoginCredential

if TYPE_CHECKING:
    from ...config import PluginConfig


def _ensure_telethon_cryptg() -> bool:
    """Attach cryptg to telethon.crypto.aes if installed after process start."""
    try:
        import cryptg
        from telethon.crypto import aes as telethon_aes
    except ImportError:
        return False
    if getattr(telethon_aes, "cryptg", None) is None:
        telethon_aes.cryptg = cryptg
        logger.info("[telegram] Enabled cryptg acceleration for Telethon")
    return True


_ensure_telethon_cryptg()


def parse_telethon_proxy(proxy_url: str | None) -> Any:
    """Convert an HTTP/SOCKS proxy URL into a Telethon-compatible proxy spec.

    Fails closed (raises ValueError) when a non-empty proxy URL is configured
    but invalid, unsupported, or missing proxy libraries so traffic never
    silently bypasses the proxy.
    """
    if not proxy_url or not proxy_url.strip():
        return None
    parsed = urlparse(proxy_url.strip())
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Telegram 代理端口无效: {exc}") from exc
    scheme = (parsed.scheme or "").lower()
    if not parsed.hostname or not port or scheme not in {
        "socks5",
        "socks5h",
        "socks4",
        "http",
        "https",
    }:
        raise ValueError(f"Telegram 代理地址格式无效或协议不受支持: {scheme or 'unknown'}")

    try:
        import python_socks  # type: ignore[import-not-found]

        proto_map = {
            "socks5": python_socks.ProxyType.SOCKS5,
            "socks5h": python_socks.ProxyType.SOCKS5,
            "socks4": python_socks.ProxyType.SOCKS4,
            "http": python_socks.ProxyType.HTTP,
            "https": python_socks.ProxyType.HTTP,
        }
        return {
            "proxy_type": proto_map[scheme],
            "addr": parsed.hostname,
            "port": port,
            "username": parsed.username,
            "password": parsed.password,
            "rdns": True,
        }
    except ImportError:
        pass
    try:
        import socks  # type: ignore[import-not-found]

        proto_map = {
            "socks5": socks.SOCKS5,
            "socks5h": socks.SOCKS5,
            "socks4": socks.SOCKS4,
            "http": socks.HTTP,
            "https": socks.HTTP,
        }
        return (
            proto_map[scheme],
            parsed.hostname,
            port,
            True,
            parsed.username,
            parsed.password,
        )
    except ImportError as exc:
        raise ValueError(
            "已启用 Telegram 代理，但未安装 python-socks 或 PySocks"
        ) from exc


def read_telethon_app_credentials(config: PluginConfig) -> tuple[int, str] | None:
    """Read api_id and api_hash from parser.telegram config."""
    item = getattr(config.parser, "telegram", None)
    if item is None:
        return None
    raw_id = getattr(item, "api_id", None)
    raw_hash = getattr(item, "api_hash", None)
    if raw_id is None or not raw_hash:
        return None
    try:
        api_id = int(str(raw_id).strip())
    except ValueError:
        return None
    api_hash = str(raw_hash).strip()
    if api_id <= 0 or not api_hash:
        return None
    return api_id, api_hash


def read_telethon_credentials(config: PluginConfig) -> tuple[int, str, str] | None:
    """Read (api_id, api_hash, string_session) when all three are configured."""
    app = read_telethon_app_credentials(config)
    if app is None:
        return None
    session_str = (config.get_cookies("telegram") or "").strip()
    if not session_str:
        return None
    return app[0], app[1], session_str


def _render_qr_png(url: str) -> bytes:
    qr = qrcode.QRCode(border=2, box_size=10)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = BytesIO()
    if isinstance(img, Image.Image):
        img.save(buf, format="PNG")
    else:
        img.get_image().save(buf, format="PNG")
    return buf.getvalue()


class TelegramClientPool:
    """Manage a lazily connected reusable Telethon client using StringSession."""

    def __init__(self, config: PluginConfig, *, proxy: str | None = None) -> None:
        self._config = config
        self._proxy = proxy
        self._lock = asyncio.Lock()
        self._client: Any = None
        self._fingerprint: str = ""
        # Bound concurrent MTProto GetFile requests across all parallel downloads.
        self.part_slots = asyncio.Semaphore(8)

    async def prewarm(self) -> None:
        """Connect and authorize ahead of the first parse; never raises.

        Media often lives on a DC other than the account's home DC. Exporting
        an authorization to each DC costs several seconds on first use, so it
        is done here once; later downloads only need to reconnect.
        """
        try:
            client = await self.get_client()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[telegram] Telethon prewarm failed (%s)", type(exc).__name__)
            return
        if client is None:
            return
        borrow = getattr(client, "_borrow_exported_sender", None)
        give_back = getattr(client, "_return_exported_sender", None)
        if borrow is None or give_back is None:
            return
        home_dc = getattr(getattr(client, "session", None), "dc_id", None)
        warmed: list[int] = []
        for dc_id in (1, 2, 3, 4, 5):
            if dc_id == home_dc:
                continue
            try:
                sender = await asyncio.wait_for(borrow(dc_id), timeout=30)
                await give_back(sender)
                warmed.append(dc_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("[telegram] Prewarm DC %s skipped (%s)", dc_id, type(exc).__name__)
        logger.info("[telegram] Telethon ready (home DC %s, prewarmed DCs %s)", home_dc, warmed)

    @staticmethod
    def _calc_fingerprint(api_id: int, api_hash: str, session_str: str) -> str:
        raw = f"{api_id}:{api_hash}:{session_str}".encode("utf-8", "surrogatepass")
        return hashlib.sha256(raw).hexdigest()

    async def get_client(self) -> Any:
        """Return an authorized Telethon client, or None if unconfigured."""
        creds = read_telethon_credentials(self._config)
        if creds is None:
            return None
        api_id, api_hash, session_str = creds
        fingerprint = self._calc_fingerprint(api_id, api_hash, session_str)

        async with self._lock:
            if self._client is not None and self._fingerprint != fingerprint:
                await self._disconnect_locked()

            _ensure_telethon_cryptg()
            if self._client is None:
                try:
                    from telethon import TelegramClient
                    from telethon.sessions import StringSession
                except ImportError:
                    logger.warning(
                        "[telegram] telethon 未安装，无法使用 MTProto 下载大视频或私密频道"
                    )
                    return None

                self._client = TelegramClient(
                    StringSession(session_str),
                    api_id,
                    api_hash,
                    proxy=parse_telethon_proxy(self._proxy),
                    timeout=max(15, int(self._config.network.common_timeout or 15)),
                )
                self._fingerprint = fingerprint

            if not self._client.is_connected():
                await self._client.connect()

            if not await self._client.is_user_authorized():
                logger.warning(
                    "[telegram] Telethon session is not authorized; run 扫码登录 Telegram"
                )
                await self._disconnect_locked()
                return None

            return self._client

    async def _disconnect_locked(self) -> None:
        client = self._client
        self._client = None
        self._fingerprint = ""
        if client is not None:
            try:
                await client.disconnect()
            except Exception as exc:
                logger.debug("[telegram] Ignoring disconnect error: %s", exc)

    async def close(self) -> None:
        async with self._lock:
            await self._disconnect_locked()


class TelegramQRLogin:
    """Official Telegram QR sign-in and session verification for ParserService."""

    def __init__(self, config: PluginConfig, *, proxy: str | None = None) -> None:
        self._config = config
        self._proxy = proxy

    async def run(self) -> AsyncGenerator[LoginEvent | LoginCredential, None]:
        """Yield QR image and StringSession credential upon user confirmation."""
        app = read_telethon_app_credentials(self._config)
        if app is None:
            logger.warning(
                "[telegram] QR login requires api_id and api_hash in telegram parser config"
            )
            yield LoginEvent(LoginStatus.FAILED)
            return

        api_id, api_hash = app
        try:
            from telethon import TelegramClient
            from telethon.errors import SessionPasswordNeededError
            from telethon.sessions import StringSession
        except ImportError:
            logger.warning("[telegram] telethon is not installed")
            yield LoginEvent(LoginStatus.FAILED)
            return

        client: Any = None
        try:
            client = TelegramClient(
                StringSession(),
                api_id,
                api_hash,
                proxy=parse_telethon_proxy(self._proxy),
                timeout=20,
            )
            await client.connect()
            qr_login = await client.qr_login()
            yield LoginEvent(LoginStatus.QR_READY, qr_code=_render_qr_png(qr_login.url))
            try:
                await qr_login.wait(timeout=90)
            except SessionPasswordNeededError:
                logger.warning(
                    "[telegram] Account has 2FA password enabled; QR login requires password"
                )
                yield LoginEvent(LoginStatus.VERIFICATION_REQUIRED)
                return
            except TimeoutError:
                yield LoginEvent(LoginStatus.EXPIRED)
                return

            session_str = StringSession.save(client.session)
            if session_str:
                yield LoginCredential(session_str)
            else:
                yield LoginEvent(LoginStatus.CREDENTIALS_REJECTED)
        except Exception as exc:
            logger.warning("[telegram] QR login failed (%s)", type(exc).__name__)
            yield LoginEvent(LoginStatus.FAILED)
        finally:
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass

    async def check(self, session_str: str) -> bool | None:
        """Verify whether the stored StringSession is still authorized."""
        app = read_telethon_app_credentials(self._config)
        if app is None or not session_str.strip():
            return None
        api_id, api_hash = app
        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
        except ImportError:
            return None

        client: Any = None
        try:
            client = TelegramClient(
                StringSession(session_str.strip()),
                api_id,
                api_hash,
                proxy=parse_telethon_proxy(self._proxy),
                timeout=12,
            )
            await client.connect()
            return bool(await client.is_user_authorized())
        except Exception as exc:
            logger.debug("[telegram] Session check unavailable: %s", type(exc).__name__)
            return None
        finally:
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
