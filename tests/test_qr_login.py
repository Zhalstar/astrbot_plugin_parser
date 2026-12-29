"""Exercise the shared QR login flow."""

from contextlib import aclosing
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from data.plugins.astrbot_plugin_parser.core.login.base import (
    LoginPollResult,
    LoginPollState,
    PlatformBrowserCookieRequired,
    PlatformVerificationRequired,
    QRLoginChallenge,
    QRLoginProvider,
)
from data.plugins.astrbot_plugin_parser.core.login.qr import QRLogin
from data.plugins.astrbot_plugin_parser.core.models import LoginStatus, Platform
from data.plugins.astrbot_plugin_parser.core.service import ParserService


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["success", "verification", "browser-cookie", "cancel"]
)
async def test_qr_login_converts_images_and_closes_provider(
    make_parser_config, outcome
):
    close = AsyncMock()
    image = BytesIO()
    Image.new("RGB", (8, 8)).save(image, format="JPEG")

    class TestProvider(QRLoginProvider):
        name = "zhihu"
        display_name = "Zhihu"

        async def create_qr_challenge(self):
            return QRLoginChallenge("challenge", image.getvalue(), 60)

        async def poll_qr_status(self, session_key):
            assert session_key == "challenge"
            if outcome == "verification":
                raise PlatformVerificationRequired("verification")
            if outcome == "browser-cookie":
                raise PlatformBrowserCookieRequired("browser cookie required")
            return LoginPollResult(LoginPollState.SUCCESS, "z_c0=new")

        async def get_current_user(self, cookie_header):
            raise AssertionError("Unexpected account lookup")

        async def aclose(self):
            await close()
            await super().aclose()

    config = make_parser_config("zhihu", cookies="z_c0=previous")
    parser_service = ParserService(config)
    flow = QRLogin(config, TestProvider)
    parser_service._login_flows["zhihu"] = (Platform("zhihu", "Zhihu"), flow.run)
    async with aclosing(parser_service.login("zhihu")) as events:
        qr = await anext(events)
        assert qr.status is LoginStatus.QR_READY
        qr_code = qr.qr_code
        assert qr_code is not None
        assert qr_code.startswith(b"\x89PNG\r\n\x1a\n")
        if outcome != "cancel":
            result = await anext(events)
            expected = {
                "success": LoginStatus.SUCCESS,
                "verification": LoginStatus.VERIFICATION_REQUIRED,
                "browser-cookie": LoginStatus.BROWSER_COOKIE_REQUIRED,
            }[outcome]
            assert result.status is expected
    close.assert_awaited_once()
    assert config.get_cookies("zhihu") == (
        "z_c0=new" if outcome == "success" else "z_c0=previous"
    )


@pytest.mark.asyncio
async def test_qr_login_check_preserves_inconclusive_result(make_parser_config):
    class TestProvider(QRLoginProvider):
        name = "zhihu"
        display_name = "Zhihu"

        async def create_qr_challenge(self):
            raise AssertionError("Unexpected QR challenge")

        async def poll_qr_status(self, session_key):
            raise AssertionError("Unexpected QR poll")

        async def get_current_user(self, cookie_header):
            return None

    config = make_parser_config("zhihu", cookies="z_c0=configured")
    flow = QRLogin(config, TestProvider)

    assert await flow.check("z_c0=configured") is None
