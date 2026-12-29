"""Implement the Kuaishou website QR login protocol."""

from __future__ import annotations

import base64
import binascii
import json
import re
import time
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx

from ...config import PluginConfig
from ...login.base import (
    LoginPollResult,
    LoginPollState,
    PlatformCredentialsRejected,
    PlatformLoginError,
    PlatformUser,
    PlatformVerificationRequired,
    QRLoginChallenge,
    QRLoginProvider,
    read_login_response_body,
)
from ...utils.cookie import (
    cookie_header_from_jar,
    is_safe_cookie_value,
    parse_cookie_config,
)
from ...utils.url import host_matches, is_trusted_https_url
from .sign import KuaishouLoginSigner


class KuaishouLoginProvider(QRLoginProvider):
    """Sign in to the Kuaishou website through its browser QR flow."""

    name = "kuaishou"
    display_name = "快手"
    required_cookies = (
        "kuaishou.server.webday7_st",
        "kuaishou.server.webday7_ph",
    )
    SID = "kuaishou.server.webday7"
    SITE_SESSION_COOKIE = f"{SID}_st"
    SITE_PHASE_COOKIE = f"{SID}_ph"
    CHANNEL_TYPE = "UNKNOWN"
    QR_START_URL = "https://id.kuaishou.com/rest/c/infra/ks/qr/start"
    QR_SCAN_URL = "https://id.kuaishou.com/rest/c/infra/ks/qr/scanResult"
    QR_ACCEPT_URL = "https://id.kuaishou.com/rest/c/infra/ks/qr/acceptResult"
    QR_CALLBACK_URL = "https://id.kuaishou.com/pass/kuaishou/login/qr/callback"
    SIGNED_FORM_PATHS = frozenset(
        {
            "/rest/c/infra/ks/qr/start",
            "/rest/c/infra/ks/qr/scanResult",
            "/rest/c/infra/ks/qr/acceptResult",
            "/pass/kuaishou/login/qr/callback",
        }
    )
    PASS_TOKEN_URL = "https://id.kuaishou.com/pass/kuaishou/login/passToken"
    SITE_STS_URL = "https://www.kuaishou.com/rest/infra/sts"
    PASSPORT_RESULT_URL = (
        "https://passport.kuaishou.com/pc/account/passToken/result"
    )
    SITE_HOME_URL = "https://www.kuaishou.com/"
    DOCUMENT_URL = "https://www.kuaishou.com/new-reco"
    CURRENT_USER_URL = "https://www.kuaishou.com/graphql"
    CURRENT_USER_QUERY = (
        "query userInfoQuery {\n"
        "  userInfo {\n"
        "    id\n"
        "    name\n"
        "    avatar\n"
        "    eid\n"
        "    userId\n"
        "    __typename\n"
        "  }\n"
        "}\n"
    )
    LOGIN_HOST_SUFFIXES = ("kuaishou.com",)
    QR_EXPIRES_IN_SECONDS = 60
    MAX_RESPONSE_BYTES = 64 * 1024
    MAX_QR_IMAGE_BYTES = 512 * 1024
    MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
    MAX_REDIRECT_URL_LENGTH = 4096
    REQUEST_TIMEOUT = 15.0
    COOKIE_NAMES = (
        "passToken",
        "userId",
        SITE_SESSION_COOKIE,
        SITE_PHASE_COOKIE,
        "ssecurity",
        "bUserId",
        "did",
        "ktrace-context",
        "kwfv1",
    )
    REQUIRED_LOGIN_COOKIES = (
        "passToken",
        SITE_SESSION_COOKIE,
        SITE_PHASE_COOKIE,
    )
    SESSION_JSON_COOKIE_NAMES = (
        "passToken",
        "userId",
        "ssecurity",
        "bUserId",
    )
    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
    RESULT_OK = 1
    RESULT_EXPIRED = 707
    RESULT_CANCELLED = frozenset({711, 712})
    RESULT_CAPTCHA = frozenset({100110013, 101100128})
    _SESSION_KEY_PATTERN = re.compile(r"[A-Za-z0-9._~-]{1,128}")
    _SIGNATURE_PATTERN = re.compile(r"[A-Za-z0-9._~+/=-]{1,256}")
    _QR_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~=-]{1,512}")
    _REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
    _HTML_VERIFICATION_MARKERS = (
        "captcha",
        "geetest",
        "verifycenter",
        "人机验证",
        "安全验证",
        "设备验证",
    )

    def __init__(
        self,
        config: PluginConfig,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            config,
            client=client,
            follow_redirects=False,
            headers={"User-Agent": self.USER_AGENT},
        )
        self._configured_cookies = dict(
            parse_cookie_config(config.get_cookies(self.name))
        )
        self._active_token = ""
        self._active_signature = ""
        self._stage = "scan"
        self._expires_at = 0.0
        self._signer = KuaishouLoginSigner()

    async def create_qr_challenge(self) -> QRLoginChallenge:
        """Create a platform QR challenge.

        Returns:
            The challenge, QR image, and lifetime.
        """
        payload = await self._post_form(
            self.QR_START_URL,
            (
                ("sid", self.SID),
                ("channelType", self.CHANNEL_TYPE),
                ("isWebSig4", "true"),
            ),
        )
        self._ensure_success(payload, action="创建登录二维码")

        token = str(payload.get("qrLoginToken") or "")
        signature = str(payload.get("qrLoginSignature") or "")
        if (
            self._SESSION_KEY_PATTERN.fullmatch(token) is None
            or self._SIGNATURE_PATTERN.fullmatch(signature) is None
        ):
            raise PlatformLoginError("快手返回了无效的二维码登录信息。")

        image_data = payload.get("imageData")
        if not isinstance(image_data, str) or not image_data.strip():
            raise PlatformLoginError("快手返回了无效的登录二维码图片。")
        compact_image = "".join(image_data.split())
        if len(compact_image) > self.MAX_QR_IMAGE_BYTES * 2:
            raise PlatformLoginError("快手返回了无效的登录二维码图片。")
        try:
            image_bytes = base64.b64decode(compact_image, validate=True)
        except (binascii.Error, ValueError):
            raise PlatformLoginError("快手返回了无效的登录二维码图片。") from None
        if (
            not image_bytes
            or len(image_bytes) > self.MAX_QR_IMAGE_BYTES
            or not image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        ):
            raise PlatformLoginError("快手返回了无效的登录二维码图片。")

        self._active_token = token
        self._active_signature = signature
        self._stage = "scan"
        expires_in = self._expires_in_seconds(payload.get("expireTime"))
        self._expires_at = time.monotonic() + expires_in
        return QRLoginChallenge(
            session_key=token,
            image_bytes=image_bytes,
            expires_in_seconds=expires_in,
        )

    async def poll_qr_status(self, session_key: str) -> LoginPollResult:
        """Poll the current QR challenge.

        Args:
            session_key: The challenge identifier.

        Returns:
            The poll state and any confirmed account credentials.
        """
        if (
            self._SESSION_KEY_PATTERN.fullmatch(session_key) is None
            or session_key != self._active_token
        ):
            raise PlatformLoginError("快手登录会话无效，请重新发起登录。")

        remaining = self._expires_at - time.monotonic()
        if remaining <= 0:
            return LoginPollResult(LoginPollState.EXPIRED)

        stage = self._stage
        if stage == "scan":
            url = self.QR_SCAN_URL
            fields = (
                ("qrLoginToken", self._active_token),
                ("qrLoginSignature", self._active_signature),
                ("channelType", self.CHANNEL_TYPE),
                ("isWebSig4", "true"),
            )
        else:
            url = self.QR_ACCEPT_URL
            fields = (
                ("qrLoginToken", self._active_token),
                ("qrLoginSignature", self._active_signature),
                ("sid", self.SID),
                ("channelType", self.CHANNEL_TYPE),
                ("isWebSig4", "true"),
            )
        timeout = max(1.0, remaining)
        try:
            payload = await self._post_form(
                url,
                fields,
                timeout=httpx.Timeout(
                    timeout,
                    connect=min(10.0, timeout),
                    write=timeout,
                    pool=min(10.0, timeout),
                ),
                allow_timeout=True,
            )
        except httpx.ReadTimeout:
            if time.monotonic() >= self._expires_at - 0.2:
                return LoginPollResult(LoginPollState.EXPIRED)
            state = (
                LoginPollState.WAITING
                if stage == "scan"
                else LoginPollState.SCANNED
            )
            return LoginPollResult(state)

        result = self._result_code(payload)
        if result == self.RESULT_OK:
            if stage == "scan":
                self._stage = "accept"
                return LoginPollResult(LoginPollState.SCANNED)
            qr_token = str(payload.get("qrToken") or payload.get("qr_token") or "")
            if self._QR_TOKEN_PATTERN.fullmatch(qr_token) is None:
                raise PlatformLoginError("快手登录确认信息无效，请重新发起登录。")
            cookie_header = await self._complete_login(qr_token)
            return LoginPollResult(LoginPollState.SUCCESS, cookie_header)
        if result == self.RESULT_EXPIRED or result in self.RESULT_CANCELLED:
            return LoginPollResult(LoginPollState.EXPIRED)
        if self._is_verification_result(result, payload):
            raise self._verification_error()
        message = self._error_message(payload)
        raise PlatformLoginError(
            f"快手登录失败：{message}"
            if message
            else "快手登录返回了无法识别的状态，请重新发起登录。"
        )

    async def get_current_user(self, cookie_header: str) -> PlatformUser | None:
        """Return the signed-in Kuaishou account for a cookie header.

        Args:
            cookie_header: Cookie header to validate.

        Returns:
            The current account when the session is valid, otherwise ``None``.

        Raises:
            PlatformCredentialsRejected: The platform explicitly rejected the
                credentials or returned an anonymous account.
        """
        body = json.dumps(
            {
                "operationName": "userInfoQuery",
                "query": self.CURRENT_USER_QUERY,
                "variables": {},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        payload = await self._post_json(
            self.CURRENT_USER_URL,
            body,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Origin": self.SITE_HOME_URL.rstrip("/"),
                "Referer": "https://www.kuaishou.com/myFollow",
                "Cookie": cookie_header,
            },
            timeout=self.REQUEST_TIMEOUT,
        )
        if payload.get("errors"):
            # GraphQL service errors do not prove that the credentials are bad.
            return None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        if "userInfo" not in data:
            return None
        user = data.get("userInfo")
        if user is None:
            raise PlatformCredentialsRejected("快手登录凭据无效。")
        if not isinstance(user, dict):
            return None
        user_id = str(
            user.get("userId") or user.get("id") or user.get("eid") or ""
        ).strip()
        display_name = str(user.get("name") or "").strip()
        if not user_id and not display_name:
            raise PlatformCredentialsRejected("快手登录凭据无效。")
        return PlatformUser(user_id=user_id, display_name=display_name)

    async def _complete_login(self, qr_token: str) -> str:
        payload = await self._post_form(
            self.QR_CALLBACK_URL,
            (
                ("qrToken", qr_token),
                ("sid", self.SID),
                ("channelType", self.CHANNEL_TYPE),
                ("isWebSig4", "true"),
            ),
        )
        self._ensure_success(payload, action="确认登录")
        self._store_session_payload(payload)
        if not self._jar_has_cookie("passToken"):
            raise PlatformLoginError("快手登录成功，但响应中缺少必要的登录凭据。")

        await self._exchange_site_session()
        self._preserve_kwfv1()
        await self._bootstrap_document()
        cookie_header = cookie_header_from_jar(
            self._client.cookies.jar,
            self.COOKIE_NAMES,
            domain_allowed=self._is_trusted_cookie_domain,
            required_names=self.REQUIRED_LOGIN_COOKIES,
        )
        if not cookie_header:
            raise PlatformLoginError("快手登录成功，但响应中缺少必要的登录凭据。")
        return cookie_header

    async def _exchange_site_session(self) -> None:
        sso_id = f"SSO_{time.time_ns() // 1_000_000}"
        success_url = self._passport_result_url(sso_id, successful=True)
        failure_url = self._passport_result_url(sso_id, successful=False)
        sts_url = (
            f"{self.SITE_STS_URL}?"
            + urlencode(
                (
                    ("followUrl", success_url),
                    ("failUrl", failure_url),
                    ("setRootDomain", "false"),
                )
            )
        )
        login_page = (
            f"{self.PASSPORT_RESULT_URL}?"
            + urlencode(
                (
                    ("successful", "false"),
                    ("id", sso_id),
                    ("for", "pullTokenFail"),
                )
            )
        )
        pass_token_url = (
            f"{self.PASS_TOKEN_URL}?callback={quote(sts_url, safe='')}"
            f"&__loginPage={quote(login_page, safe='')}"
            f"&sid={quote(self.SID, safe='')}"
        )
        first_status, first_headers = await self._navigation_get(pass_token_url)
        if first_status not in self._REDIRECT_STATUS_CODES:
            raise PlatformLoginError("快手登录换票失败，请重新发起登录。")
        location = first_headers.get("location", "").strip()
        if not location or len(location) > self.MAX_REDIRECT_URL_LENGTH:
            raise PlatformLoginError("快手登录换票失败，请重新发起登录。")
        if self._is_passport_failure_redirect(location):
            raise PlatformLoginError("快手登录凭据未被接受，请重新发起登录。")
        if not self._is_trusted_sts_url(location):
            raise PlatformLoginError("快手登录换票返回了不安全的重定向。")

        second_status, _ = await self._navigation_get(location)
        if second_status not in self._REDIRECT_STATUS_CODES and not (
            200 <= second_status < 300
        ):
            raise PlatformLoginError("快手登录换票失败，请重新发起登录。")
        if not (
            self._jar_has_cookie(self.SITE_SESSION_COOKIE)
            and self._jar_has_cookie(self.SITE_PHASE_COOKIE)
        ):
            raise PlatformLoginError("快手登录成功，但响应中缺少网页会话凭据。")

    async def _navigation_get(self, url: str) -> tuple[int, dict[str, str]]:
        headers = {
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Referer": self.SITE_HOME_URL,
            "Upgrade-Insecure-Requests": "1",
        }
        try:
            async with self._client.stream(
                "GET",
                url,
                headers=headers,
                follow_redirects=False,
                timeout=self.REQUEST_TIMEOUT,
            ) as response:
                if response.status_code >= 400:
                    raise PlatformLoginError("快手登录换票请求失败，请稍后重试。")
                await read_login_response_body(
                    response,
                    limit=self.MAX_RESPONSE_BYTES,
                    platform=self.display_name,
                )
                return response.status_code, {
                    key.lower(): value for key, value in response.headers.items()
                }
        except PlatformLoginError:
            raise
        except httpx.HTTPError as exc:
            raise PlatformLoginError("快手登录换票请求失败，请稍后重试。") from exc

    async def _bootstrap_document(self) -> None:
        headers = {
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Referer": self.SITE_HOME_URL,
            "Upgrade-Insecure-Requests": "1",
        }
        try:
            async with self._client.stream(
                "GET",
                self.DOCUMENT_URL,
                headers=headers,
                follow_redirects=False,
                timeout=self.REQUEST_TIMEOUT,
            ) as response:
                if response.status_code != 200:
                    return
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > self.MAX_DOCUMENT_BYTES:
                        break
        except httpx.HTTPError:
            return

    async def _post_form(
        self,
        url: str,
        fields: tuple[tuple[str, str], ...],
        *,
        timeout: httpx.Timeout | float | None = None,
        allow_timeout: bool = False,
    ) -> dict:
        headers = {
            "Accept": "*/*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": self.SITE_HOME_URL.rstrip("/"),
            "Referer": self.SITE_HOME_URL,
        }
        request_timeout = self.REQUEST_TIMEOUT if timeout is None else timeout
        request_url = self._signed_form_url(url, fields)
        try:
            async with self._client.stream(
                "POST",
                request_url,
                headers=headers,
                content=urlencode(fields).encode("utf-8"),
                follow_redirects=False,
                timeout=request_timeout,
            ) as response:
                if response.status_code in self._REDIRECT_STATUS_CODES:
                    raise PlatformLoginError("快手登录服务返回了不安全的重定向。")
                if response.status_code in {403, 429}:
                    raise self._verification_error()
                if response.status_code == 401:
                    # A rejected session is an invalid credential, not an outage.
                    return {}
                if response.status_code >= 400:
                    raise PlatformLoginError(
                        f"快手登录服务返回 HTTP {response.status_code}。"
                    )
                content = await read_login_response_body(
                    response,
                    limit=self.MAX_RESPONSE_BYTES,
                    platform=self.display_name,
                )
        except PlatformLoginError:
            raise
        except httpx.ReadTimeout:
            if allow_timeout:
                raise
            raise PlatformLoginError("快手登录请求超时，请稍后重试。") from None
        except httpx.HTTPError as exc:
            raise PlatformLoginError("快手登录服务请求失败，请稍后重试。") from exc

        try:
            payload = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError):
            if self._contains_verification_markers(content):
                raise self._verification_error() from None
            raise PlatformLoginError("快手登录服务返回了无效响应。") from None
        if not isinstance(payload, dict):
            raise PlatformLoginError("快手登录服务返回了无效响应。")
        return payload

    async def _post_json(
        self,
        url: str,
        body: bytes,
        *,
        headers: dict[str, str],
        timeout: float,
    ) -> dict:
        try:
            async with self._client.stream(
                "POST",
                url,
                headers=headers,
                content=body,
                follow_redirects=False,
                timeout=timeout,
            ) as response:
                if response.status_code in self._REDIRECT_STATUS_CODES:
                    raise PlatformLoginError("快手登录服务返回了不安全的重定向。")
                if response.status_code == 401:
                    # Kuaishou explicitly rejected the credentials.
                    raise PlatformCredentialsRejected("快手登录凭据无效。")
                if response.status_code >= 400:
                    raise PlatformLoginError(
                        f"快手登录服务返回 HTTP {response.status_code}。"
                    )
                content = await read_login_response_body(
                    response,
                    limit=self.MAX_RESPONSE_BYTES,
                    platform=self.display_name,
                )
        except PlatformLoginError:
            raise
        except httpx.HTTPError as exc:
            raise PlatformLoginError("快手登录服务请求失败，请稍后重试。") from exc

        try:
            payload = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError):
            if self._contains_verification_markers(content):
                raise self._verification_error() from None
            raise PlatformLoginError("快手登录服务返回了无效响应。") from None
        if not isinstance(payload, dict):
            raise PlatformLoginError("快手登录服务返回了无效响应。")
        return payload

    def _signed_form_url(
        self,
        url: str,
        fields: tuple[tuple[str, str], ...],
    ) -> str:
        path = urlsplit(url).path
        if path not in self.SIGNED_FORM_PATHS:
            return url
        signature = self._signer.sign(path, fields)
        separator = "&" if "?" in url else "?"
        return (
            f"{url}{separator}__NS_hxfalcon={signature}"
            f"&caver={self._signer.VERSION}"
        )

    def _ensure_success(self, payload: dict, *, action: str) -> None:
        result = self._result_code(payload)
        if result == self.RESULT_OK:
            return
        if self._is_verification_result(result, payload):
            raise self._verification_error()
        message = self._error_message(payload)
        raise PlatformLoginError(
            f"快手{action}失败：{message}"
            if message
            else f"快手{action}失败，请稍后重试。"
        )

    def _store_session_payload(self, payload: dict) -> None:
        for name in self.SESSION_JSON_COOKIE_NAMES:
            value = payload.get(name)
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                continue
            text = str(value).strip()
            if is_safe_cookie_value(text):
                self._set_cookie(name, text)

    def _preserve_kwfv1(self) -> None:
        if self._jar_has_cookie("kwfv1"):
            return
        value = self._configured_cookies.get("kwfv1", "").strip()
        if value and is_safe_cookie_value(value):
            self._set_cookie("kwfv1", value)

    def _set_cookie(self, name: str, value: str) -> None:
        self._client.cookies.set(name, value, domain=".kuaishou.com", path="/")

    def _jar_has_cookie(self, name: str) -> bool:
        return any(
            cookie.name == name
            and self._is_trusted_cookie_domain(cookie.domain)
            and not cookie.is_expired()
            and isinstance(cookie.value, str)
            and is_safe_cookie_value(cookie.value)
            for cookie in self._client.cookies.jar
        )

    def _expires_in_seconds(self, value: object) -> int:
        if isinstance(value, bool):
            return self.QR_EXPIRES_IN_SECONDS
        try:
            expire_ms = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return self.QR_EXPIRES_IN_SECONDS
        delta = (expire_ms - time.time() * 1000) / 1000
        if delta <= 0 or delta > 300:
            return self.QR_EXPIRES_IN_SECONDS
        return max(1, min(300, int(delta)))

    @staticmethod
    def _result_code(payload: dict) -> int | None:
        value = payload.get("result")
        if isinstance(value, bool):
            return None
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None

    @classmethod
    def _is_verification_result(cls, result: int | None, payload: dict) -> bool:
        if result in cls.RESULT_CAPTCHA:
            return True
        if result is not None and 400001 <= result <= 410999:
            return True
        for container in (payload, payload.get("data")):
            if not isinstance(container, dict):
                continue
            if any(
                container.get(name)
                for name in (
                    "captcha",
                    "captchaJsSdk",
                    "captchaConfig",
                    "geetest",
                    "verifyTicket",
                )
            ):
                return True
        return False

    @staticmethod
    def _error_message(payload: dict) -> str:
        value = (
            payload.get("error_msg")
            or payload.get("errorMsg")
            or payload.get("message")
            or payload.get("msg")
            or ""
        )
        return str(value).strip()[:200]

    @classmethod
    def _contains_verification_markers(cls, content: bytes) -> bool:
        text = content.decode("utf-8", errors="ignore").lower()
        return any(marker in text for marker in cls._HTML_VERIFICATION_MARKERS)

    @classmethod
    def _verification_error(cls) -> PlatformVerificationRequired:
        return PlatformVerificationRequired(
            "快手登录触发了平台人机或设备验证，"
            "当前流程无法继续，请稍后重试或手工配置 Cookies。"
        )

    @staticmethod
    def _passport_result_url(sso_id: str, *, successful: bool) -> str:
        return (
            "https://passport.kuaishou.com/pc/account/passToken/result?"
            + urlencode(
                (
                    ("successful", "true" if successful else "false"),
                    ("id", sso_id),
                    ("for", "passTokenSuccess"),
                )
            )
        )

    @classmethod
    def _is_trusted_cookie_domain(cls, domain: str) -> bool:
        return host_matches(domain, cls.LOGIN_HOST_SUFFIXES)

    @classmethod
    def _is_passport_failure_redirect(cls, url: str) -> bool:
        if not is_trusted_https_url(
            url,
            ("passport.kuaishou.com",),
            allow_fragment=False,
        ):
            return False
        parsed = urlsplit(url)
        if (
            (parsed.hostname or "").lower() != "passport.kuaishou.com"
            or parsed.path != "/pc/account/passToken/result"
        ):
            return False
        params = dict(parse_qsl(parsed.query))
        return params.get("successful") == "false"

    @classmethod
    def _is_trusted_sts_url(cls, url: str) -> bool:
        if not is_trusted_https_url(
            url,
            ("www.kuaishou.com",),
            allow_fragment=False,
        ):
            return False
        parsed = urlsplit(url)
        return (
            (parsed.hostname or "").lower() == "www.kuaishou.com"
            and parsed.path == "/rest/infra/sts"
        )