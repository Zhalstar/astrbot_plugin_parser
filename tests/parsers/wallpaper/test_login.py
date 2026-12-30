"""Offline tests for Steam QR login and credential helpers."""

from __future__ import annotations

import base64
import json
import sys
import time
from unittest.mock import AsyncMock

import pytest

from data.plugins.astrbot_plugin_parser.core.models import LoginStatus
from data.plugins.astrbot_plugin_parser.core.models.login import LoginCredential
from data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login import (
    SteamQRLogin,
    extract_steamid_from_token,
    extract_web_cookies,
    is_refresh_token_valid,
    resolve_steam_credentials,
)


def _make_jwt(payload: dict) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"EdDSA"}').rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{hdr}.{body}.sig"


def test_credential_resolution_helpers(make_parser_config):
    tok = _make_jwt({"sub": "76561198012345678", "exp": int(time.time()) + 3600})
    assert is_refresh_token_valid(tok) is True
    assert extract_steamid_from_token(tok) == 76561198012345678

    expired = _make_jwt({"sub": "1", "exp": int(time.time()) - 10})
    assert is_refresh_token_valid(expired) is False

    # Saved JSON blob inside cookies
    blob = json.dumps({"account_name": "bob", "refresh_token": tok})
    cfg = make_parser_config("wallpaper", cookies=blob)
    assert resolve_steam_credentials(cfg) == ("bob", tok)
    assert extract_web_cookies(blob) == ""

    # Bare JWT inside cookies
    cfg_jwt = make_parser_config("wallpaper", cookies=tok)
    assert resolve_steam_credentials(cfg_jwt) == ("", tok)
    assert extract_web_cookies(tok) == ""

    # Plain web cookie header is not treated as a Steam refresh token
    cfg_web = make_parser_config("wallpaper", cookies="steamLoginSecure=xyz")
    assert resolve_steam_credentials(cfg_web) == ("", "")
    assert extract_web_cookies("steamLoginSecure=xyz") == "steamLoginSecure=xyz"

    # Optional web_cookies field inside JSON blob
    blob_with_web = json.dumps(
        {"account_name": "bob", "refresh_token": tok, "web_cookies": "sessionid=abc"}
    )
    assert extract_web_cookies(blob_with_web) == "sessionid=abc"


@pytest.mark.asyncio
async def test_steam_qr_login_flow_does_not_spam_qr_on_rotation(monkeypatch):
    pytest.importorskip("qrcode")
    login = SteamQRLogin()
    tok = _make_jwt({"sub": "76561198000000009", "exp": int(time.time()) + 3600})
    expired = _make_jwt({"sub": "76561198000000009", "exp": int(time.time()) - 100})
    seen_polls: list[dict] = []
    responses = iter(
        [
            {
                "client_id": "100",
                "request_id": "req1==",
                "challenge_url": "https://s.team/q/1/100",
                "interval": 2.0,
            },
            {
                "new_client_id": "200",
                "new_challenge_url": "https://s.team/q/1/200",
            },
            {"had_remote_interaction": True},
            {"account_name": "gamer", "refresh_token": tok},
        ]
    )

    async def fake_post(session, method, payload):
        if method == "PollAuthSessionStatus":
            seen_polls.append(dict(payload))
        return next(responses)

    monkeypatch.setattr(login, "_post_auth", fake_post)
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.asyncio.sleep",
        AsyncMock(return_value=None),
    )

    events = [event async for event in login.run()]
    assert len(events) == 3
    assert events[0].status == LoginStatus.QR_READY
    assert events[0].qr_code and events[0].qr_code.startswith(b"\x89PNG")
    assert events[1].status == LoginStatus.SCANNED
    assert isinstance(events[2], LoginCredential)
    assert [p["client_id"] for p in seen_polls] == ["100", "200", "200"]
    saved = json.loads(events[2].cookies)
    assert saved == {"account_name": "gamer", "refresh_token": tok}
    assert await SteamQRLogin.check(events[2].cookies) is True
    assert await SteamQRLogin.check(expired) is False
    assert await SteamQRLogin.check("steamLoginSecure=abc") is None
    assert await SteamQRLogin.check("not-a-valid-token") is False
    assert await SteamQRLogin.check("") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("eresult_header", "expected"),
    [("27", LoginStatus.EXPIRED), ("9", LoginStatus.FAILED)],
)
async def test_steam_qr_login_handles_eresult_headers(
    monkeypatch, eresult_header, expected
):
    from unittest.mock import MagicMock

    pytest.importorskip("qrcode")
    login = SteamQRLogin()

    call_idx = 0

    def fake_session_post(self, url, **kwargs):
        nonlocal call_idx
        call_idx += 1
        resp = MagicMock()
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=None)
        resp.status = 200
        if call_idx == 1:
            resp.headers = {"x-eresult": "1"}
            resp.json = AsyncMock(
                return_value={
                    "response": {
                        "client_id": "100",
                        "request_id": "req1==",
                        "challenge_url": "https://s.team/q/1/100",
                        "interval": 2.0,
                    }
                }
            )
        else:
            resp.headers = {"x-eresult": eresult_header}
            resp.json = AsyncMock(return_value={"response": {}})
        return resp

    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.aiohttp.ClientSession.post",
        fake_session_post,
    )
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.asyncio.sleep",
        AsyncMock(return_value=None),
    )

    events = [event async for event in login.run()]
    assert [e.status for e in events] == [LoginStatus.QR_READY, expected]


@pytest.mark.asyncio
async def test_steam_qr_login_retries_transient_eresult_then_succeeds(monkeypatch):
    from unittest.mock import MagicMock

    pytest.importorskip("qrcode")
    login = SteamQRLogin()
    tok = _make_jwt({"sub": "76561198000000009", "exp": int(time.time()) + 3600})
    step = 0

    def fake_session_post(self, url, **kwargs):
        nonlocal step
        step += 1
        resp = MagicMock()
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=None)
        resp.status = 200
        if step == 1:
            resp.headers = {"x-eresult": "1"}
            resp.json = AsyncMock(
                return_value={
                    "response": {
                        "client_id": "100",
                        "request_id": "req1==",
                        "challenge_url": "https://s.team/q/1/100",
                        "interval": 2.0,
                    }
                }
            )
        elif step in (2, 3):
            # Busy (10) and ServiceUnavailable (20) are transient and retried
            resp.headers = {"x-eresult": "10" if step == 2 else "20"}
            resp.json = AsyncMock(return_value={"response": {}})
        else:
            resp.headers = {"x-eresult": "1"}
            resp.json = AsyncMock(
                return_value={"response": {"account_name": "gamer", "refresh_token": tok}}
            )
        return resp

    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.aiohttp.ClientSession.post",
        fake_session_post,
    )
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.asyncio.sleep",
        AsyncMock(return_value=None),
    )

    events = [event async for event in login.run()]
    assert len(events) == 2
    assert events[0].status == LoginStatus.QR_READY
    assert isinstance(events[1], LoginCredential)


@pytest.mark.asyncio
async def test_steam_qr_login_does_not_poll_after_deadline_elapsed(monkeypatch):
    pytest.importorskip("qrcode")
    login = SteamQRLogin()
    now = [100.0]
    poll_calls = 0

    async def fake_sleep(delay: float):
        now[0] += delay

    async def fake_post(session, method, payload):
        nonlocal poll_calls
        if method == "BeginAuthSessionViaQR":
            return {
                "client_id": "100",
                "request_id": "req1==",
                "challenge_url": "https://s.team/q/1/100",
                "interval": 5.0,
            }
        poll_calls += 1
        return {}

    monkeypatch.setattr(login, "_post_auth", fake_post)
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.POLL_TIMEOUT_SECONDS",
        10,
    )
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.time.monotonic",
        lambda: now[0],
    )
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.asyncio.sleep",
        fake_sleep,
    )

    events = [event async for event in login.run()]
    assert [e.status for e in events] == [LoginStatus.QR_READY, LoginStatus.EXPIRED]
    # At t=100, deadline=110: sleeps 5s (t=105, poll #1), sleeps 5s (t=110 == deadline -> breaks without extra poll)
    assert poll_calls == 1


@pytest.mark.asyncio
async def test_steam_qr_login_fails_after_exceeding_transient_error_limit(monkeypatch):
    from unittest.mock import MagicMock

    pytest.importorskip("qrcode")
    login = SteamQRLogin()
    step = 0

    def fake_session_post(self, url, **kwargs):
        nonlocal step
        step += 1
        resp = MagicMock()
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=None)
        resp.status = 200
        if step == 1:
            resp.headers = {"x-eresult": "1"}
            resp.json = AsyncMock(
                return_value={
                    "response": {
                        "client_id": "100",
                        "request_id": "req1==",
                        "challenge_url": "https://s.team/q/1/100",
                        "interval": 2.0,
                    }
                }
            )
        else:
            resp.headers = {"x-eresult": "10"}  # Busy
            resp.json = AsyncMock(return_value={"response": {}})
        return resp

    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.aiohttp.ClientSession.post",
        fake_session_post,
    )
    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.login.asyncio.sleep",
        AsyncMock(return_value=None),
    )

    events = [event async for event in login.run()]
    assert [e.status for e in events] == [LoginStatus.QR_READY, LoginStatus.FAILED]
    # 1 BeginAuthSessionViaQR + 4 consecutive Busy polls (3 retries + 4th terminates)
    assert step == 5


@pytest.mark.asyncio
async def test_steam_qr_login_missing_qrcode_fails_gracefully(monkeypatch):
    login = SteamQRLogin()
    monkeypatch.setitem(sys.modules, "qrcode", None)

    async def fake_post(session, method, payload):
        return {
            "client_id": "100",
            "request_id": "req1==",
            "challenge_url": "https://s.team/q/1/100",
            "interval": 2.0,
        }

    monkeypatch.setattr(login, "_post_auth", fake_post)
    events = [event async for event in login.run()]
    assert len(events) == 1
    assert events[0].status == LoginStatus.FAILED
