"""Test that cookie updates do not expose credentials in debug logs."""

import logging
from email.message import Message
from types import SimpleNamespace
from urllib.request import Request

import pytest
import yt_dlp

from data.plugins.astrbot_plugin_parser.core.downloaders import YtDlpDownloader
from data.plugins.astrbot_plugin_parser.core.utils.cookie import CookieJar


def test_debug_logs_omit_cookie_values(make_parser_config, caplog):
    config = make_parser_config("douyin")
    jar = CookieJar(config, config.parser.douyin, domain="douyin.com")
    with caplog.at_level(logging.DEBUG, logger="astrbot"):
        jar.update_from_response(["test_cookie=secret-before; Path=/"])
        jar.update_from_response(["test_cookie=secret-after; Path=/"])

    assert jar.cookies_str == "test_cookie=secret-after"
    assert caplog.records
    assert "secret-before" not in caplog.text
    assert "secret-after" not in caplog.text


def test_cookie_file_follows_configuration(make_parser_config):
    raw = ".youtube.com\tTRUE\t/watch\tTRUE\t\tSID\tfirst"
    config = make_parser_config("youtube", cookies=raw)
    jar = CookieJar(config, config.parser.youtube, domain="youtube.com")
    path = jar.cookie_file
    assert path is not None
    assert ".youtube.com\tTRUE\t/watch\tTRUE" in path.read_text(encoding="utf-8")
    assert (
        jar.get_cookie_header_for_url("https://www.youtube.com/watch?v=1")
        == "SID=first"
    )
    assert not jar.get_cookie_header_for_url("https://www.youtube.com/shorts/1")

    config.set_cookies("youtube", path.read_text(encoding="utf-8"))
    assert jar.get_cookie_header_for_url("https://www.youtube.com/watch") == "SID=first"

    config.set_cookies("youtube", "SID=second")
    assert jar.cookie_file == path
    original = path.read_text(encoding="utf-8")
    assert "second" in original and "first" not in original
    with YtDlpDownloader.client({"cookiefile": str(path), "quiet": True}) as client:
        assert (
            client.cookiejar.get_cookie_header("https://www.youtube.com/")
            == "SID=second"
        )
    assert path.read_text(encoding="utf-8") == original

    config.set_cookies("youtube", "")
    assert jar.cookie_file is None
    assert not path.exists()


@pytest.mark.asyncio
async def test_yt_dlp_cookie_update_survives_a_new_parser_instance(
    make_parser_config, monkeypatch
):
    config = make_parser_config("youtube", cookies="SID=original")
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    sent = []

    def extract_info(client, url, *, download):
        sent.append(client.cookiejar.get_cookie_header(url))
        headers = Message()
        headers.add_header(
            "Set-Cookie", "SID=renewed; Domain=.youtube.com; Path=/; Secure"
        )
        client.cookiejar.extract_cookies(
            SimpleNamespace(info=lambda: headers), Request(url)
        )
        return {"id": "abcdefghijk"}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", extract_info)
    for _ in range(2):
        jar = CookieJar(config, config.parser.youtube, domain="youtube.com")
        downloader = YtDlpDownloader(config, cookie_session=jar.persistent_session)
        await downloader.extract_raw(url)

    assert sent == ["SID=original", "SID=renewed"]
    assert config.get_cookies("youtube") == "SID=original"


def test_overlapping_cookie_updates_keep_newer_changes_and_deletions(
    make_parser_config,
):
    config = make_parser_config(
        "youtube", cookies="SID=original; expired=old; visitor=old"
    )
    jar = CookieJar(config, config.parser.youtube, domain="youtube.com")

    with jar.persistent_session() as earlier, jar.persistent_session() as later:
        assert earlier is not None and later is not None
        early_text = earlier.read_text(encoding="utf-8")
        earlier.write_text(
            early_text.replace("\tSID\toriginal", "\tSID\tstale")
            .replace("\texpired\told", "\texpired\tstale")
            .replace("\tvisitor\told", "\tvisitor\tupdated"),
            encoding="utf-8",
        )
        late_lines = later.read_text(encoding="utf-8").splitlines(keepends=True)
        later.write_text(
            "".join(line for line in late_lines if "\texpired\t" not in line).replace(
                "\tSID\toriginal", "\tSID\tnewer"
            ),
            encoding="utf-8",
        )

    with jar.persistent_session() as path:
        assert path is not None
        with YtDlpDownloader.client({"cookiefile": str(path), "quiet": True}) as client:
            header = client.cookiejar.get_cookie_header("https://www.youtube.com/")
    assert set(header.split("; ")) == {"SID=newer", "visitor=updated"}


def test_manual_cookie_replacement_discards_outstanding_session(make_parser_config):
    config = make_parser_config("youtube", cookies="SID=original")
    jar = CookieJar(config, config.parser.youtube, domain="youtube.com")

    with jar.persistent_session() as stale:
        assert stale is not None
        stale.write_text(
            stale.read_text(encoding="utf-8").replace("original", "stale"),
            encoding="utf-8",
        )
        config.set_cookies("youtube", "SID=manual")
        with jar.persistent_session() as current:
            assert current is not None
            current.write_text(
                current.read_text(encoding="utf-8").replace("manual", "renewed"),
                encoding="utf-8",
            )

    with jar.persistent_session() as path:
        assert path is not None
        with YtDlpDownloader.client({"cookiefile": str(path), "quiet": True}) as client:
            assert (
                client.cookiejar.get_cookie_header("https://www.youtube.com/")
                == "SID=renewed"
            )
    assert config.get_cookies("youtube") == "SID=manual"
    seed_file = jar.cookie_file
    assert seed_file is not None and seed_file.is_file()
    session_file = seed_file.with_suffix(".session.txt")
    assert session_file.is_file()

    config.set_cookies("youtube", "")
    assert not seed_file.exists()
    assert not session_file.exists()
    with jar.persistent_session() as path:
        assert path is None
