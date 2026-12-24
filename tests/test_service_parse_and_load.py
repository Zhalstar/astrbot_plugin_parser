"""Test routing, duplicate suppression, and media task cleanup."""

import asyncio
import re
from contextlib import aclosing
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from data.plugins.astrbot_plugin_parser.core.config import ParserConfig
from data.plugins.astrbot_plugin_parser.core.exception import (
    ParseException,
    UnsupportedLinkError,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    Comment,
    MediaSource,
    Platform,
    Post,
)
from data.plugins.astrbot_plugin_parser.core.models import media as media_model
from data.plugins.astrbot_plugin_parser.core.parsers import BaseParser
from data.plugins.astrbot_plugin_parser.core.parsers.qzone.parser import QZoneParser
from data.plugins.astrbot_plugin_parser.core.service import ParserService


@pytest.mark.asyncio
async def test_parse_message_deduplicates_links_and_aliases_per_session(
    make_parser_config, monkeypatch
):
    config = make_parser_config("bilibili")
    config.rules.debounce_interval = 60
    config.parser = ParserConfig([{"__template_key": "bilibili", "enable": True}])
    service = ParserService(config)
    platform = Platform("bilibili", "Bilibili")
    short = "https://example.invalid/short"
    canonical = "https://example.invalid/long"
    pattern = re.compile(r"https://example\.invalid/\w+")
    parser = Mock(
        spec=BaseParser,
        platform=platform,
        parse=AsyncMock(side_effect=lambda *args: Post(platform, url=canonical)),
    )
    monkeypatch.setattr(
        BaseParser,
        "get_all_subclass",
        lambda: [
            Mock(
                return_value=parser,
                platform=platform,
                _key_patterns=[("example.invalid/", pattern)],
            )
        ],
    )
    parser.login_flow = None
    await service.initialize()
    try:
        before_parse = AsyncMock(side_effect=[False, True])
        assert (
            await service.parse_message("no link", "room", before_parse=before_parse)
            is None
        )
        before_parse.assert_not_awaited()
        assert (
            await service.parse_message(short, "room", before_parse=before_parse)
            is None
        )
        parser.parse.assert_not_awaited()

        original = await service.parse_message(
            f"See {short}", "room", before_parse=before_parse
        )
        assert original is not None and original.url == canonical
        assert await service.parse_message(short, "room") is None
        parser.parse.assert_awaited_once()

        assert await service.parse_message(canonical, "room") is None
        assert parser.parse.await_count == 2
        other_room = await service.parse_message(canonical, "another-room")
        assert other_room is not None and other_room.url == canonical
        assert parser.parse.await_count == 2

        explicit = await service.parse_url(canonical)
        assert explicit.url == canonical
        match = pattern.search(canonical)
        assert match is not None
        parser.search_url.return_value = ("example.invalid/", match)
        assert (
            await service.parse_url(canonical, platform_name="bilibili")
        ).url == canonical
        parser.search_url.assert_called_once_with(canonical)
        assert parser.parse.await_count == 2
        with pytest.raises(UnsupportedLinkError, match="disabled"):
            await service.parse_url(canonical, platform_name="disabled")
        parser.search_url.side_effect = ParseException("unsupported URL")
        with pytest.raises(UnsupportedLinkError, match="unsupported URL"):
            await service.parse_url(canonical, platform_name="bilibili")
    finally:
        await service.terminate()


@pytest.mark.asyncio
async def test_post_cache_separates_link_variants_and_comment_settings(
    make_parser_config,
):
    config = make_parser_config("example")
    config.collection.max_comments = 3
    service = ParserService(config)
    platform = Platform("example", "Example")

    async def parse(keyword, match):
        return Post(
            platform,
            title=match.string,
            comments=[Comment("Author")] if config.collection.max_comments else [],
        )

    parser = Mock(
        spec=BaseParser,
        platform=platform,
        parse=AsyncMock(side_effect=parse),
    )
    service._key_patterns = [("example", re.compile(r"https://example\.com/post"))]
    service._parser_map["example"] = parser
    first_link = "https://example.com/post?page=1"
    second_link = "https://example.com/post?page=2"

    assert (await service.parse_url(first_link)).title == first_link
    assert (await service.parse_url(second_link)).title == second_link
    assert (await service.parse_url(first_link)).comments
    assert parser.parse.await_count == 2

    config.collection.max_comments = 0
    assert (await service.parse_url(first_link)).comments == []
    assert parser.parse.await_count == 3


@pytest.mark.asyncio
async def test_qzone_reuses_posts_and_refreshes_after_cookie_save(
    make_parser_config, monkeypatch
):
    config = make_parser_config("qzone")
    config.parser = ParserConfig(
        [{"__template_key": "qzone", "enable": True, "cookies": "uin=o123; p_skey=old"}]
    )
    service = ParserService(config)
    url = "https://h5.qzone.qq.com/ugc/share/?cellid=42"
    upstream = AsyncMock(
        side_effect=[
            Post(QZoneParser.platform, title="First result"),
            Post(QZoneParser.platform, title="Fresh result"),
        ]
    )
    monkeypatch.setattr(QZoneParser, "parse", upstream)

    await service.initialize()
    try:
        assert (await service.parse_url(url)).title == "First result"
        assert (await service.parse_url(url)).title == "First result"
        upstream.assert_awaited_once()

        assert service.set_platform_cookies("qzone", "uin=o123; p_skey=new")
        assert (await service.parse_url(url)).title == "Fresh result"
        assert upstream.await_count == 2
    finally:
        await service.terminate()


@pytest.mark.asyncio
async def test_closing_media_updates_cancels_unfinished_loads_and_allows_retry(
    make_parser_config, tmp_path: Path
):
    service = ParserService(make_parser_config("bilibili"))
    started = asyncio.Event()
    cancelled = asyncio.Event()
    fast_path = tmp_path / "fast.png"
    slow_path = tmp_path / "slow.png"
    fast_path.write_bytes(b"fast")
    slow_path.write_bytes(b"slow")

    async def load_slow() -> Path:
        if started.is_set():
            return slow_path
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return slow_path

    async def load_fast() -> Path:
        await started.wait()
        return fast_path

    slow_loader = AsyncMock(side_effect=load_slow)
    slow = MediaSource(slow_loader)
    fast_loader = AsyncMock(side_effect=load_fast)
    fast = MediaSource(fast_loader)
    async with (
        asyncio.timeout(2),
        aclosing(service.load_media(sources=(fast, fast, slow))) as updates,
    ):
        first = await anext(updates)
        assert first.source is fast
        assert first.path == fast_path
        assert first.error is None

    assert cancelled.is_set()
    assert slow.path is None
    assert not service._media_tasks
    fast_loader.assert_awaited_once()

    [retried] = [update async for update in service.load_media(sources=(slow,))]
    assert retried.source is slow
    assert retried.path == slow_path
    assert retried.error is None
    assert slow_loader.await_count == 2


@pytest.mark.asyncio
async def test_shared_media_metadata_is_reused_and_refreshed_after_redownload(
    make_parser_config, tmp_path: Path, monkeypatch
):
    service = ParserService(make_parser_config("bilibili"))
    path = tmp_path / "cached.mp4"
    png = b"\x89PNG\r\n\x1a\n"
    gif = b"GIF89a" + b"\0" * 10

    async def load() -> Path:
        path.write_bytes(png if loader.await_count == 1 else gif)
        return path

    loader = AsyncMock(side_effect=load)
    source = MediaSource(loader, filename="Preview.jpg")
    detect = Mock(wraps=media_model.detect_file_suffix)
    monkeypatch.setattr(media_model, "detect_file_suffix", detect)

    assert source.size_bytes is None and source.format is None
    (update,) = [item async for item in service.load_media(sources=(source, source))]
    assert update.source is source and update.path == path
    assert update.format == source.format == "png"
    assert update.size_bytes == source.size_bytes == len(png)
    assert source.download_filename == "Preview.png"
    assert await asyncio.gather(source.get_path(), source.get_path()) == [path, path]
    loader.assert_awaited_once()
    detect.assert_called_once_with(path)

    path.unlink()
    assert await source.get_path() == path
    assert source.format == "gif"
    assert source.size_bytes == len(gif)
    assert source.download_filename == "Preview.gif"
    assert loader.await_count == detect.call_count == 2
