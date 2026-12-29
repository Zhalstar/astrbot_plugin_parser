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
from data.plugins.astrbot_plugin_parser.core.login.base import (
    LoginPollState,
    PlatformCredentialsRejected,
    PlatformLoginError,
    PlatformUser,
    PlatformVerificationRequired,
)
from data.plugins.astrbot_plugin_parser.core.login.qr import QRLogin
from data.plugins.astrbot_plugin_parser.core.parsers.kuaishou import (
    KuaiShouParser,
    sign as kuaishou_sign,
)
from data.plugins.astrbot_plugin_parser.core.parsers.kuaishou.login import (
    KuaishouLoginProvider,
    KuaishouLoginSigner,
)

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
SITE_ST = "kuaishou.server.webday7_st"
SITE_PH = "kuaishou.server.webday7_ph"


def _assert_signed_form_url(request: httpx.Request) -> None:
    assert set(request.url.params.keys()) == {"__NS_hxfalcon", "caver"}
    assert request.url.params["caver"] == "2"
    signature = request.url.params["__NS_hxfalcon"]
    assert signature.startswith("HUDR_")
    assert "$HE_" in signature


def _start_response(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/rest/c/infra/ks/qr/start"
    _assert_signed_form_url(request)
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
        _assert_signed_form_url(request)
        assert request.content == (
            b"qrLoginToken=one-time-token&qrLoginSignature=one-time-signature"
            b"&channelType=UNKNOWN&isWebSig4=true"
        )
        return httpx.Response(200, request=request, json={"result": 1})
    if request.url.path == "/rest/c/infra/ks/qr/acceptResult":
        _assert_signed_form_url(request)
        assert request.content == (
            b"qrLoginToken=one-time-token&qrLoginSignature=one-time-signature"
            b"&sid=kuaishou.server.webday7&channelType=UNKNOWN&isWebSig4=true"
        )
        return httpx.Response(
            200, request=request, json={"result": 1, "qrToken": "confirmed-token"}
        )
    if request.url.path == "/pass/kuaishou/login/qr/callback":
        _assert_signed_form_url(request)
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


def test_kuaishou_login_signer_matches_protocol_vectors(monkeypatch):
    fixed_now_ms = 1767000000123
    monkeypatch.setattr(
        kuaishou_sign, "time_ns", lambda: fixed_now_ms * 1_000_000
    )
    monkeypatch.setattr(kuaishou_sign, "randbits", lambda bits: 123456789)
    signer = KuaishouLoginSigner()
    cases = (
        (
            "/rest/c/infra/ks/qr/start",
            (
                ("sid", "kuaishou.server.webday7"),
                ("channelType", "UNKNOWN"),
                ("isWebSig4", "true"),
            ),
            "HUDR_sFnX-DtsGUFXsbDPT3TMP-sk0is6A6ZH7E4jlryNsQCuNZZRdSj1s8iIQL_"
            "CzYl1qEaCKXZ1Qul4A0B9srS50qlqmo1ekhckPk6DAhrslMP3hB67Z7lgc3p-"
            "2cIjWWAFDvwSRQLu6-_7QxYIzhKdDXvJ7k1ZiNdT-bUlhQif$HE_"
            "859a026765b588a6a755cfdb0395c9cececfcecececf11566274d81cb87fed5fe"
            "c6f55cf5598f014b598f026ce",
        ),
        (
            "/rest/c/infra/ks/qr/scanResult",
            (
                ("qrLoginToken", "tok_123-abc"),
                ("qrLoginSignature", "sig+/=abc"),
                ("channelType", "UNKNOWN"),
                ("isWebSig4", "true"),
            ),
            "HUDR_sFnX-DtsGUFXsbDPTnTMP-sk0is6A6ZH7E4jlryNsQCuNZZRdSj1s8iIQL_"
            "CzYl1qEaCKXZ1Qul4A0B9srS50qlqmo1ekhckPk6DAhrslMP3hB67Z7lgc3p-"
            "2cIjWWAFDvwSRQLu6-_7QxYIzhKdDXvJ7k1ZiNdT-bUkhQif$HE_"
            "223da5c0c2122f0100f2687ca4326e69696869696968b7f1c5d37ae04adf4af"
            "84bc8f268f23f57b3123f578169",
        ),
        (
            "/rest/c/infra/ks/qr/acceptResult",
            (
                ("qrLoginToken", "tok_123-abc"),
                ("qrLoginSignature", "sig+/=abc"),
                ("sid", "kuaishou.server.webday7"),
                ("channelType", "UNKNOWN"),
                ("isWebSig4", "true"),
            ),
            "HUDR_sFnX-DtsGUFXsbDPTXTMP-sk0is6A6ZH7E4jlryNsQCuNZZRdSj1s8iIQL_"
            "CzYl1qEaCKXZ1Qul4A0B9srS50qlqmo1ekhckPk6DAhrslMP3hB67Z7lgc3p-"
            "2cIjWWAFDvwSRQLu6-_7QxYIzhKdDXvJ7k1ZiNdT-bUnhQif$HE_"
            "98871f7a78a895bbba48d2c61e88d4d3d3d2d3d3d3d20e4b7f69c700a160f042"
            "f17248d24885ed09a885ed3bd3",
        ),
        (
            "/pass/kuaishou/login/qr/callback",
            (
                ("qrToken", "qrtoken.abc-DEF_1"),
                ("sid", "kuaishou.server.webday7"),
                ("channelType", "UNKNOWN"),
                ("isWebSig4", "true"),
            ),
            "HUDR_sFnX-DtsGUFXsbDPTHTMP-sk0is6A6ZH7E4jlryNsQCuNZZRdSj1s8iIQL_"
            "CzYl1qEaCKXZ1Qul4A0B9srS50qlqmo1ekhckPk6DAhrslMP3hB67Z7lgc3p-"
            "2cIjWWAFDvwSRQLu6-_7QxYIzhKdDXvJ7k1ZiNdT-bUmhQif$HE_"
            "d0cf573230e0ddf3f2009a8e56c09c9b9b9a9b9b9b9a470337218d46eb79b80ab"
            "93a009a00cda541e0cda5739b",
        ),
    )
    for path, fields, expected in cases:
        assert signer.sign(path, fields) == expected


def test_parser_exposes_qr_login(make_parser):
    parser = make_parser(KuaiShouParser)
    assert parser.login_flow.__func__ is QRLogin.run
    assert parser.check_login.__func__ is QRLogin.check


@pytest.mark.asyncio
async def test_kuaishou_login_check_rejects_incomplete_cookie(make_parser):
    parser = make_parser(KuaiShouParser)

    assert await parser.check_login("kwfv1=configured") is False


@pytest.mark.asyncio
async def test_kuaishou_login_check_accepts_netscape_cookies(
    make_parser, monkeypatch
):
    seen = []

    async def fake_get_current_user(self, cookie_header):
        seen.append(cookie_header)
        return PlatformUser(user_id="123", display_name="测试用户")

    monkeypatch.setattr(
        KuaishouLoginProvider, "get_current_user", fake_get_current_user
    )
    parser = make_parser(KuaiShouParser)
    raw = "\n".join(
        (
            "# Netscape HTTP Cookie File",
            f".kuaishou.com\tTRUE\t/\tFALSE\t0\t{SITE_ST}\tsite-st",
            f".kuaishou.com\tTRUE\t/\tFALSE\t0\t{SITE_PH}\tsite-ph",
            ".kuaishou.com\tTRUE\t/\tFALSE\t0\tpassToken\tpass-secret",
            ".kuaishou.com\tTRUE\t/\tFALSE\t0\tkwfv1\tconfigured-kwfv1",
        )
    )

    assert await parser.check_login(raw) is True
    assert seen == [
        f"{SITE_ST}=site-st; {SITE_PH}=site-ph; "
        "passToken=pass-secret; kwfv1=configured-kwfv1"
    ]


@pytest.mark.asyncio
async def test_kuaishou_login_check_rejects_anonymous_response(
    make_parser, monkeypatch
):
    async def fake_post_json(self, *args, **kwargs):
        return {
            "data": {
                "userInfo": {
                    "id": None,
                    "name": None,
                    "eid": None,
                    "userId": None,
                }
            }
        }

    monkeypatch.setattr(KuaishouLoginProvider, "_post_json", fake_post_json)
    parser = make_parser(KuaiShouParser)
    cookie = (
        f"{SITE_ST}=site-st; {SITE_PH}=site-ph; passToken=pass-secret"
    )

    assert await parser.check_login(cookie) is False


@pytest.mark.asyncio
async def test_kuaishou_login_check_rejects_unauthorized(
    make_parser, monkeypatch
):
    async def fake_post_json(self, *args, **kwargs):
        raise PlatformCredentialsRejected("rejected")

    monkeypatch.setattr(KuaishouLoginProvider, "_post_json", fake_post_json)
    parser = make_parser(KuaiShouParser)
    cookie = (
        f"{SITE_ST}=site-st; {SITE_PH}=site-ph; passToken=pass-secret"
    )

    assert await parser.check_login(cookie) is False


@pytest.mark.asyncio
async def test_kuaishou_login_check_returns_none_for_graphql_error(
    make_parser, monkeypatch
):
    async def fake_post_json(self, *args, **kwargs):
        return {
            "errors": [{"message": "Internal server error"}],
            "data": None,
        }

    monkeypatch.setattr(KuaishouLoginProvider, "_post_json", fake_post_json)
    parser = make_parser(KuaiShouParser)
    cookie = (
        f"{SITE_ST}=site-st; {SITE_PH}=site-ph; passToken=pass-secret"
    )

    assert await parser.check_login(cookie) is None


@pytest.mark.asyncio
async def test_kuaishou_login_check_returns_none_for_inconclusive_result(
    make_parser, monkeypatch
):
    async def fake_get_current_user(self, cookie_header):
        return None

    monkeypatch.setattr(
        KuaishouLoginProvider, "get_current_user", fake_get_current_user
    )
    parser = make_parser(KuaiShouParser)
    cookie = (
        f"{SITE_ST}=site-st; {SITE_PH}=site-ph; passToken=pass-secret"
    )

    assert await parser.check_login(cookie) is None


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
                cookies="\n".join(
                    (
                        "# Netscape HTTP Cookie File",
                        ".kuaishou.com\tTRUE\t/\tFALSE\t0\tkwfv1\tconfigured-kwfv1",
                    )
                ),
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
async def test_kuaishou_get_current_user_rejects_unauthorized(
    make_parser_config,
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        with pytest.raises(PlatformCredentialsRejected):
            await provider.get_current_user(f"{SITE_ST}=invalid")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_info",
    [
        None,
        {},
        {"id": None, "name": None, "eid": None, "userId": None},
        {"id": "", "name": "", "eid": "", "userId": ""},
    ],
)
async def test_kuaishou_get_current_user_rejects_anonymous(
    make_parser_config, user_info
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            request=request,
            json={"data": {"userInfo": user_info}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        with pytest.raises(PlatformCredentialsRejected):
            await provider.get_current_user(f"{SITE_ST}=invalid")


@pytest.mark.asyncio
async def test_kuaishou_get_current_user_returns_none_for_graphql_error(
    make_parser_config,
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            request=request,
            json={
                "errors": [{"message": "Internal server error"}],
                "data": None,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = KuaishouLoginProvider(
            make_parser_config("kuaishou"), client=client
        )
        user = await provider.get_current_user(f"{SITE_ST}=valid")

    assert user is None