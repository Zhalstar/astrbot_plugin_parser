"""Exercise Kuaishou QR login."""

import base64
import time

import httpx
import pytest

from data.plugins.astrbot_plugin_parser.core.login.base import (
    LoginPollState,
    PlatformLoginError,
    PlatformUser,
    PlatformVerificationRequired,
)
from data.plugins.astrbot_plugin_parser.core.parsers.kuaishou import KuaiShouParser
from data.plugins.astrbot_plugin_parser.core.parsers.kuaishou.login import (
    KuaishouLoginProvider,
)

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
SITE_ST = "kuaishou.server.webday7_st"
SITE_PH = "kuaishou.server.webday7_ph"


def _start_response(request: httpx.Request) -> httpx.Response:
    assert request.url == httpx.URL(
        "https://id.kuaishou.com/rest/c/infra/ks/qr/start"
    )
    assert request.content == (
        b"sid=kuaishou.server.webday7&channelType=UNKNOWN&isWebSig4=true"
    )
    return httpx.Response(
        200,
        request=request,
        json={
            "result": 1,
            "qrLoginToken": "one-time-token",
            "qrLoginSignature": "one-time-signature",
            "expireTime": int(time.time() * 1000) + 90_000,
            "imageData": base64.b64encode(PNG_BYTES).decode(),
        },
    )


def _success_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/rest/c/infra/ks/qr/start":
        return _start_response(request)
    if request.url.path == "/rest/c/infra/ks/qr/scanResult":
        assert request.content == (
            b"qrLoginToken=one-time-token&qrLoginSignature=one-time-signature"
            b"&channelType=UNKNOWN&isWebSig4=true"
        )
        return httpx.Response(200, request=request, json={"result": 1})
    if request.url.path == "/rest/c/infra/ks/qr/acceptResult":
        assert request.content == (
            b"qrLoginToken=one-time-token&qrLoginSignature=one-time-signature"
            b"&sid=kuaishou.server.webday7&channelType=UNKNOWN&isWebSig4=true"
        )
        return httpx.Response(
            200, request=request, json={"result": 1, "qrToken": "confirmed-token"}
        )
    if request.url.path == "/pass/kuaishou/login/qr/callback":
        assert request.content == (
            b"qrToken=confirmed-token&sid=kuaishou.server.webday7"
            b"&channelType=UNKNOWN&isWebSig4=true"
        )
        return httpx.Response(
            200,
            request=request,
            headers=[
                (
                    "Set-Cookie",
                    "passToken=pass-secret; Domain=.kuaishou.com; Path=/; HttpOnly",
                )
            ],
            json={
                "result": 1,
                "passToken": "pass-secret",
                "userId": "123",
                "ssecurity": "security-secret",
                "bUserId": "456",
                "kuaishou.server.webday7_st": "callback-st",
                "kuaishou.server.webday7.at": "callback-at",
            },
        )
    if (
        request.url.host == "id.kuaishou.com"
        and request.url.path == "/pass/kuaishou/login/passToken"
    ):
        assert request.url.params["sid"] == "kuaishou.server.webday7"
        callback = request.url.params["callback"]
        assert callback.startswith("https://www.kuaishou.com/rest/infra/sts?")
        assert "setRootDomain=false" in callback
        assert "followUrl=" in callback
        assert "passToken=pass-secret" in request.headers["Cookie"]
        return httpx.Response(
            302,
            request=request,
            headers={
                "Location": (
                    "https://www.kuaishou.com/rest/infra/sts"
                    "?authToken=site-at&sid=kuaishou.server.webday7"
                )
            },
        )
    if (
        request.url.host == "www.kuaishou.com"
        and request.url.path == "/rest/infra/sts"
    ):
        assert "passToken=pass-secret" in request.headers["Cookie"]
        return httpx.Response(
            302,
            request=request,
            headers=[
                (
                    "Location",
                    "https://passport.kuaishou.com/pc/account/passToken/result"
                    "?successful=true",
                ),
                ("Set-Cookie", f"{SITE_ST}=site-st; Domain=.kuaishou.com; Path=/"),
                ("Set-Cookie", f"{SITE_PH}=site-ph; Domain=.kuaishou.com; Path=/"),
                ("Set-Cookie", "userId=123; Domain=.kuaishou.com; Path=/"),
                ("Set-Cookie", "ignored=skip; Domain=.kuaishou.com; Path=/"),
            ],
        )
    if request.url.host == "www.kuaishou.com" and request.url.path == "/new-reco":
        assert f"{SITE_ST}=site-st" in request.headers["Cookie"]
        assert f"{SITE_PH}=site-ph" in request.headers["Cookie"]
        return httpx.Response(
            200,
            request=request,
            headers=[
                ("Set-Cookie", "did=web-did; Domain=.kuaishou.com; Path=/"),
                (
                    "Set-Cookie",
                    "ktrace-context=trace-value; Domain=.kuaishou.com; Path=/",
                ),
                (
                    "Set-Cookie",
                    "kwpsecproductname=kuaishou-vision; Domain=.kuaishou.com; Path=/",
                ),
            ],
            content=b"<html></html>",
        )
    raise AssertionError(f"unexpected request: {request.method} {request.url}")


def test_parser_exposes_qr_login(make_parser):
    parser = make_parser(KuaiShouParser)
    assert parser.login_flow is not None
    assert parser.check_login is not None


@pytest.mark.asyncio
async def test_kuaishou_login_check_rejects_incomplete_cookie(make_parser):
    parser = make_parser(KuaiShouParser)

    assert await parser.check_login("kwfv1=configured") is False


@pytest.mark.asyncio
async def test_kuaishou_qr_login_creates_challenge(make_parser_config):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_success_handler)
    ) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        challenge = await provider.create_qr_challenge()

    assert challenge.session_key == "one-time-token"
    assert challenge.image_bytes == PNG_BYTES
    assert 1 <= challenge.expires_in_seconds <= 90


@pytest.mark.asyncio
async def test_kuaishou_qr_login_completes_callback_sts_and_cookie_exchange(
    make_parser_config,
):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_success_handler)
    ) as client:
        client.cookies.set("foreign", "must-not-save", domain="example.com")
        provider = KuaishouLoginProvider(
            make_parser_config(
                "kuaishou",
                cookies="kwfv1=configured-kwfv1; passToken=old-secret",
            ),
            client=client,
        )
        challenge = await provider.create_qr_challenge()
        scanned = await provider.poll_qr_status(challenge.session_key)
        result = await provider.poll_qr_status(challenge.session_key)

    assert scanned.state == LoginPollState.SCANNED
    assert result.state == LoginPollState.SUCCESS
    assert result.cookie_header == "; ".join(
        (
            "passToken=pass-secret",
            "userId=123",
            f"{SITE_ST}=site-st",
            f"{SITE_PH}=site-ph",
            "ssecurity=security-secret",
            "bUserId=456",
            "did=web-did",
            "ktrace-context=trace-value",
            "kwfv1=configured-kwfv1",
        )
    )
    assert "ignored" not in result.cookie_header
    assert "foreign" not in result.cookie_header
    assert "callback-st" not in result.cookie_header


@pytest.mark.asyncio
@pytest.mark.parametrize("result_code", [707, 711, 712])
async def test_kuaishou_qr_login_maps_expired_and_cancelled_results(
    make_parser_config, result_code
):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/c/infra/ks/qr/start":
            return _start_response(request)
        assert request.url.path == "/rest/c/infra/ks/qr/scanResult"
        return httpx.Response(
            200,
            request=request,
            json={"result": result_code, "error_msg": "登录二维码已失效"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        challenge = await provider.create_qr_challenge()
        result = await provider.poll_qr_status(challenge.session_key)

    assert result.state == LoginPollState.EXPIRED


@pytest.mark.asyncio
async def test_kuaishou_qr_login_requires_verification(
    make_parser_config,
):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/c/infra/ks/qr/start":
            return _start_response(request)
        return httpx.Response(
            200,
            request=request,
            json={"result": 100110013, "error_msg": "请完成验证"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        challenge = await provider.create_qr_challenge()
        with pytest.raises(PlatformVerificationRequired):
            await provider.poll_qr_status(challenge.session_key)


@pytest.mark.asyncio
async def test_kuaishou_qr_login_rejects_unexpected_poll_result(
    make_parser_config,
):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/c/infra/ks/qr/start":
            return _start_response(request)
        return httpx.Response(
            200,
            request=request,
            json={"result": 999, "error_msg": "内部错误"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        challenge = await provider.create_qr_challenge()
        with pytest.raises(PlatformLoginError, match="内部错误"):
            await provider.poll_qr_status(challenge.session_key)


@pytest.mark.asyncio
async def test_kuaishou_qr_login_rejects_untrusted_sts_redirect(
    make_parser_config,
):
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path == "/rest/c/infra/ks/qr/start":
            return _start_response(request)
        if request.url.path == "/rest/c/infra/ks/qr/scanResult":
            return httpx.Response(200, request=request, json={"result": 1})
        if request.url.path == "/rest/c/infra/ks/qr/acceptResult":
            return httpx.Response(
                200,
                request=request,
                json={"result": 1, "qrToken": "confirmed-token"},
            )
        if request.url.path == "/pass/kuaishou/login/qr/callback":
            return httpx.Response(
                200,
                request=request,
                json={"result": 1, "passToken": "pass-secret"},
            )
        assert request.url.path == "/pass/kuaishou/login/passToken"
        return httpx.Response(
            302,
            request=request,
            headers={"Location": "https://evil.example/rest/infra/sts"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        assert provider._is_passport_failure_redirect(
            "https://passport.kuaishou.com/pc/account/passToken/result"
            "?successful=false&id=SSO_1&for=passTokenFail"
        )
        assert not provider._is_passport_failure_redirect(
            "https://passport.kuaishou.com/pc/account/passToken/result"
            "?successful=true&id=SSO_1&for=passTokenSuccess"
        )
        challenge = await provider.create_qr_challenge()
        assert (
            await provider.poll_qr_status(challenge.session_key)
        ).state == LoginPollState.SCANNED
        with pytest.raises(PlatformLoginError, match="不安全的重定向"):
            await provider.poll_qr_status(challenge.session_key)

    assert not any("evil.example" in url for url in requests)


@pytest.mark.asyncio
async def test_kuaishou_qr_login_reports_callback_failure(make_parser_config):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/c/infra/ks/qr/start":
            return _start_response(request)
        if request.url.path == "/rest/c/infra/ks/qr/scanResult":
            return httpx.Response(200, request=request, json={"result": 1})
        if request.url.path == "/rest/c/infra/ks/qr/acceptResult":
            return httpx.Response(
                200,
                request=request,
                json={"result": 1, "qrToken": "confirmed-token"},
            )
        assert request.url.path == "/pass/kuaishou/login/qr/callback"
        return httpx.Response(
            200,
            request=request,
            json={"result": 100110020, "error_msg": "扫码失败，请重新扫描"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        challenge = await provider.create_qr_challenge()
        assert (
            await provider.poll_qr_status(challenge.session_key)
        ).state == LoginPollState.SCANNED
        with pytest.raises(PlatformLoginError, match="扫码失败"):
            await provider.poll_qr_status(challenge.session_key)


@pytest.mark.asyncio
async def test_kuaishou_get_current_user(make_parser_config):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            request=request,
            json={
                "data": {
                    "userInfo": {
                        "id": "99",
                        "name": "测试用户",
                        "eid": "eid-99",
                        "userId": "123",
                    }
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        user = await provider.get_current_user(f"{SITE_ST}=site-st; userId=123")

    assert user == PlatformUser(user_id="123", display_name="测试用户")
    assert len(seen) == 1
    request = seen[0]
    assert request.url == httpx.URL("https://www.kuaishou.com/graphql")
    assert request.headers["Cookie"] == f"{SITE_ST}=site-st; userId=123"
    assert "userInfoQuery" in request.content.decode()


@pytest.mark.asyncio
async def test_kuaishou_get_current_user_returns_none_for_anonymous(
    make_parser_config,
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            request=request,
            json={
                "data": {
                    "userInfo": {
                        "id": None,
                        "name": None,
                        "eid": None,
                        "userId": None,
                    }
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        user = await provider.get_current_user(f"{SITE_ST}=invalid")

    assert user is None