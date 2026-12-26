"""Offline regression tests for the dual-engine Telegram parser."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from data.plugins.astrbot_plugin_parser.core.exception import (
    DurationLimitException,
    SizeLimitException,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    GalleryContent,
    ImageContent,
    TextContent,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers.telegram import TelegramParser


@pytest.fixture(autouse=True)
def _isolate_telethon(monkeypatch):
    """Keep offline tests independent of the optional Telethon install."""
    try:
        import telethon.errors  # noqa: F401
    except ImportError:
        errors = ModuleType("telethon.errors")

        class FloodWaitError(Exception):
            def __init__(self, request=None, capture=0):
                super().__init__(f"A wait of {capture} seconds is required")
                self.seconds = int(capture)

        errors.FloodWaitError = FloodWaitError
        package = ModuleType("telethon")
        package.__path__ = []
        package.errors = errors
        monkeypatch.setitem(sys.modules, "telethon", package)
        monkeypatch.setitem(sys.modules, "telethon.errors", errors)


SINGLE_PHOTO_HTML = """
<html><body>
<div class="tgme_widget_message">
  <i class="tgme_widget_message_user_photo"><img src="https://cdn5.telesco.pe/file/avatar.jpg"></i>
  <a class="tgme_widget_message_owner_name">Demo Channel</a>
  <div class="tgme_widget_message_text">单图测试<br/>第二行正文</div>
  <a class="tgme_widget_message_photo_wrap" href="https://t.me/demo_channel/103"
     style="background-image:url('https://cdn1.telesco.pe/file/photo1.jpg')"></a>
  <span class="tgme_widget_message_views">4.34K</span>
  <time datetime="2026-12-25T13:00:10+00:00"></time>
</div>
</body></html>
"""

MULTI_PHOTO_HTML = """
<html><body>
<div class="tgme_widget_message">
  <a class="tgme_widget_message_owner_name">Demo Channel</a>
  <div class="tgme_widget_message_grouped_layer">
    <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn5.telesco.pe/file/p1.jpg')"></a>
    <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn5.telesco.pe/file/p2.jpg')"></a>
    <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn5.telesco.pe/file/p3.jpg')"></a>
  </div>
  <span class="tgme_widget_message_views">6.59K</span>
  <time datetime="2026-12-25T11:39:53+00:00"></time>
</div>
</body></html>
"""

SMALL_VIDEO_HTML = """
<html><body>
<div class="tgme_widget_message">
  <a class="tgme_widget_message_owner_name">Demo Channel</a>
  <div class="tgme_widget_message_text">小视频</div>
  <a class="tgme_widget_message_video_player">
    <i class="tgme_widget_message_video_thumb" style="background-image:url('https://cdn1.telesco.pe/file/thumb.jpg')"></i>
    <video src="https://cdn4.cdn-telegram.org/file/clip.mp4"></video>
    <time class="message_video_duration">0:12</time>
  </a>
</div>
</body></html>
"""

TOO_BIG_VIDEO_HTML = """
<html><body>
<div class="tgme_widget_message">
  <i class="tgme_widget_message_user_photo"><img src="https://cdn5.telesco.pe/file/avatar.jpg"></i>
  <a class="tgme_widget_message_owner_name">Demo Channel</a>
  <div class="tgme_widget_message_text">大视频测试正文</div>
  <a class="tgme_widget_message_video_player">
    <i class="tgme_widget_message_video_thumb" style="background-image:url('https://cdn1.telesco.pe/file/big_thumb.jpg')"></i>
    <div class="message_media_not_supported_label">Media is too big</div>
    <time class="message_video_duration">0:17</time>
  </a>
  <span class="tgme_widget_message_views">4.37K</span>
  <time datetime="2026-12-25T13:00:10+00:00"></time>
</div>
</body></html>
"""


class DocumentAttributeVideo:
    def __init__(self, duration: float, w: int = 1280, h: int = 720):
        self.duration = duration
        self.w = w
        self.h = h


def _make_tg_parser(make_parser_config, **opts) -> TelegramParser:
    cfg = make_parser_config("telegram", api_id="", api_hash="", **opts)
    return TelegramParser(cfg)


@pytest.mark.asyncio
async def test_telegram_url_matching_and_web_single_multi_video(make_parser_config):
    parser = _make_tg_parser(make_parser_config)
    try:
        # Public & /s/ & private URL matching
        kw, m = parser.search_url("https://t.me/demo_channel/104")
        assert kw == "t.me/" and m.group("channel") == "demo_channel" and m.group("msg_id") == "104"

        kw2, m2 = parser.search_url("https://t.me/s/demo_channel/105?single")
        assert kw2 == "t.me/" and m2.group("msg_id") == "105" and m2.group("query") == "single"

        kw3, m3 = parser.search_url("https://t.me/c/1234567890/99")
        assert kw3 == "t.me/c/" and m3.group("chat_id") == "1234567890" and m3.group("msg_id") == "99"

        # Single photo via web
        parser._fetch_embed_html = AsyncMock(return_value=SINGLE_PHOTO_HTML)
        post = await parser.parse_public_post("demo_channel", 103, url="https://t.me/demo_channel/103")
        assert post.author and post.author.name == "Demo Channel"
        assert post.view_count == 4340
        assert isinstance(post.contents[0], TextContent) and "单图测试\n第二行正文" in post.contents[0].text
        assert isinstance(post.contents[1], ImageContent)
        assert post.contents[1].source.url == "https://cdn1.telesco.pe/file/photo1.jpg"

        # Multi-photo album via web -> GalleryContent
        parser._fetch_embed_html = AsyncMock(return_value=MULTI_PHOTO_HTML)
        album = await parser.parse_public_post("demo_channel", 105, url="https://t.me/demo_channel/105")
        assert len(album.contents) == 1 and isinstance(album.contents[0], GalleryContent)
        assert len(album.contents[0].items) == 3

        # Small <=10MB video via web -> VideoContent without Telethon
        parser._fetch_embed_html = AsyncMock(return_value=SMALL_VIDEO_HTML)
        parser.tg_pool.get_client = AsyncMock(return_value=None)
        vid = await parser.parse_public_post("demo_channel", 100, url="https://t.me/demo_channel/100")
        assert isinstance(vid.contents[1], VideoContent)
        assert vid.contents[1].source.url == "https://cdn4.cdn-telegram.org/file/clip.mp4"
        assert vid.contents[1].duration == 12.0
        parser.tg_pool.get_client.assert_not_awaited()
    finally:
        await parser._resources.aclose()


@pytest.mark.asyncio
async def test_telegram_too_big_video_falls_back_to_telethon_and_degrades_without_creds(
    make_parser_config,
):
    parser = _make_tg_parser(make_parser_config)
    try:
        parser._fetch_embed_html = AsyncMock(return_value=TOO_BIG_VIDEO_HTML)

        # 1. Without Telethon credentials -> degrades cleanly to cover image + hint
        parser.tg_pool.get_client = AsyncMock(return_value=None)
        degraded = await parser.parse_public_post(
            "demo_channel", 104, url="https://t.me/demo_channel/104"
        )
        img_contents = [c for c in degraded.contents if isinstance(c, ImageContent)]
        assert len(img_contents) == 1
        assert img_contents[0].source.url == "https://cdn1.telesco.pe/file/big_thumb.jpg"
        assert any(isinstance(c, TextContent) and "网页预览上限" in c.text for c in degraded.contents)

        # 2. With Telethon client -> downloads full MP4 and preserves cover/metadata
        fake_msg = SimpleNamespace(
            id=104,
            grouped_id=None,
            message="大视频测试正文",
            photo=None,
            document=SimpleNamespace(
                mime_type="video/mp4",
                size=22_000_000,
                attributes=[DocumentAttributeVideo(duration=17.7, w=1920, h=1080)],
                thumbs=[],
            ),
            date=datetime(2026, 12, 25, 13, 0, 10, tzinfo=UTC),
            views=4370,
        )

        async def fake_download(msg, *, file: str, **kwargs):
            Path(file).write_bytes(b"mp4-video-payload")
            return file

        fake_client = SimpleNamespace(
            get_entity=AsyncMock(
                return_value=SimpleNamespace(id=1, title="Demo Channel", username="demo_channel")
            ),
            get_messages=AsyncMock(return_value=fake_msg),
            download_media=AsyncMock(side_effect=fake_download),
        )
        parser.cfg.max_size = 50 * 1024 * 1024
        parser.tg_pool.get_client = AsyncMock(return_value=fake_client)

        post = await parser.parse_public_post(
            "demo_channel", 104, url="https://t.me/demo_channel/104"
        )
        assert post.author and post.author.name == "Demo Channel"
        assert isinstance(post.contents[0], TextContent) and post.contents[0].text == "大视频测试正文"
        video = post.contents[1]
        assert isinstance(video, VideoContent)
        assert video.dimensions == (1920, 1080)
        assert video.cover and video.cover.url == "https://cdn1.telesco.pe/file/big_thumb.jpg"

        downloaded = await video.source.get_path()
        assert downloaded.read_bytes() == b"mp4-video-payload"

        # 3. Size & duration limits enforced before downloading
        calls_before = fake_client.download_media.await_count
        parser.cfg.max_size = 1024
        post_oversize = await parser.parse_public_post(
            "demo_channel", 104, url="https://t.me/demo_channel/104"
        )
        with pytest.raises(SizeLimitException):
            await post_oversize.contents[1].source.get_path()
        assert fake_client.download_media.await_count == calls_before

        parser.cfg.max_size = 50 * 1024 * 1024
        parser.cfg.max_duration = 5
        post_overdur = await parser.parse_public_post(
            "demo_channel", 104, url="https://t.me/demo_channel/104"
        )
        with pytest.raises(DurationLimitException):
            await post_overdur.contents[1].source.get_path()
        assert fake_client.download_media.await_count == calls_before
    finally:
        await parser._resources.aclose()


@pytest.mark.asyncio
async def test_telegram_telethon_album_and_single_flag(make_parser_config):
    parser = _make_tg_parser(make_parser_config)
    try:
        m1 = SimpleNamespace(id=10, grouped_id=777, message="图集说明", photo=object(), document=None, date=datetime(2026, 12, 25, tzinfo=UTC), views=10)
        m2 = SimpleNamespace(id=11, grouped_id=777, message="", photo=object(), document=None, date=datetime(2026, 12, 25, tzinfo=UTC), views=10)
        m_other = SimpleNamespace(id=12, grouped_id=999, message="other", photo=object(), document=None, date=datetime(2026, 12, 25, tzinfo=UTC), views=10)

        async def get_msgs(entity, *, ids):
            if isinstance(ids, int):
                return m1
            return [m1, m2, m_other]

        fake_client = SimpleNamespace(
            get_entity=AsyncMock(return_value=SimpleNamespace(id=1, title="Priv", username=None)),
            get_messages=AsyncMock(side_effect=get_msgs),
            download_media=AsyncMock(),
        )
        parser.tg_pool.get_client = AsyncMock(return_value=fake_client)

        post = await parser.parse_private_post(12345, 10, url="https://t.me/c/12345/10", single=False)
        assert isinstance(post.contents[0], TextContent) and post.contents[0].text == "图集说明"
        assert isinstance(post.contents[1], GalleryContent) and len(post.contents[1].items) == 2

        single_post = await parser.parse_private_post(12345, 10, url="https://t.me/c/12345/10", single=True)
        assert isinstance(single_post.contents[1], ImageContent)
    finally:
        await parser._resources.aclose()


def test_ensure_telethon_cryptg_attaches_module(monkeypatch):
    pytest.importorskip("telethon.crypto")
    pytest.importorskip("cryptg")
    from telethon.crypto import aes as telethon_aes
    from data.plugins.astrbot_plugin_parser.core.parsers.telegram import client as tg_client

    monkeypatch.setattr(telethon_aes, "cryptg", None)
    assert tg_client._ensure_telethon_cryptg() is True
    assert telethon_aes.cryptg is not None



@pytest.mark.asyncio
async def test_telegram_parallel_download_writes_parts_in_order(
    make_parser_config, tmp_path
):
    import asyncio as _asyncio

    from data.plugins.astrbot_plugin_parser.core.parsers.telegram import parser as tg_mod

    parser = _make_tg_parser(make_parser_config)
    try:
        blob = bytes(range(256)) * ((5 * tg_mod._PART_SIZE + 12345) // 256 + 1)
        blob = blob[: 5 * tg_mod._PART_SIZE + 12345]
        active = 0
        peak = 0

        async def iter_download(media, *, offset, limit, request_size):
            nonlocal active, peak
            assert media == "MEDIA" and limit == 1 and request_size == tg_mod._PART_SIZE
            assert offset % tg_mod._PART_SIZE == 0
            active += 1
            peak = max(peak, active)
            await _asyncio.sleep(0.01)
            active -= 1
            yield blob[offset : offset + request_size]

        fake_msg = SimpleNamespace(id=1, media="MEDIA", document=SimpleNamespace(size=len(blob)))
        fake_client = SimpleNamespace(
            iter_download=iter_download, download_media=AsyncMock()
        )
        parser.cfg.max_size = 50 * 1024 * 1024
        parser.cfg.max_duration = 3600
        source = parser._telethon_download_source(
            client=fake_client, msg=fake_msg, cache_name="tg_par.mp4", max_size=len(blob)
        )
        path = await source.get_path()
        assert path.read_bytes() == blob
        assert 1 < peak <= 8
        fake_client.download_media.assert_not_awaited()
        assert not list(path.parent.glob(".*.part*"))
    finally:
        await parser._resources.aclose()


@pytest.mark.asyncio
async def test_telegram_parallel_download_falls_back_to_serial(make_parser_config):
    from data.plugins.astrbot_plugin_parser.core.parsers.telegram import parser as tg_mod

    parser = _make_tg_parser(make_parser_config)
    try:
        size = 3 * tg_mod._PART_SIZE

        parallel_calls = 0

        async def iter_download(media, *, offset, limit, request_size):
            nonlocal parallel_calls
            parallel_calls += 1
            yield b"short"

        async def fake_download(msg, *, file: str, **kwargs):
            Path(file).write_bytes(b"serial-payload")
            return file

        fake_msg = SimpleNamespace(id=2, media="MEDIA", document=SimpleNamespace(size=size))
        fake_client = SimpleNamespace(
            iter_download=iter_download,
            download_media=AsyncMock(side_effect=fake_download),
        )
        parser.cfg.max_size = 50 * 1024 * 1024
        source = parser._telethon_download_source(
            client=fake_client, msg=fake_msg, cache_name="tg_fallback.mp4", max_size=size
        )
        path = await source.get_path()
        assert parallel_calls >= 1
        assert path.read_bytes() == b"serial-payload"
        fake_client.download_media.assert_awaited_once()
    finally:
        await parser._resources.aclose()



@pytest.mark.asyncio
async def test_telegram_prewarm_exports_foreign_dcs(make_parser_config):
    parser = _make_tg_parser(make_parser_config)
    try:
        borrowed: list[int] = []
        returned: list[int] = []

        async def borrow(dc_id):
            if dc_id == 3:
                raise ConnectionError("dc unreachable")
            borrowed.append(dc_id)
            return SimpleNamespace(dc_id=dc_id)

        async def give_back(sender):
            returned.append(sender.dc_id)

        fake_client = SimpleNamespace(
            session=SimpleNamespace(dc_id=4),
            _borrow_exported_sender=borrow,
            _return_exported_sender=give_back,
        )
        parser.tg_pool.get_client = AsyncMock(return_value=fake_client)
        await parser.tg_pool.prewarm()
        assert borrowed == [1, 2, 5] and returned == [1, 2, 5]

        parser.tg_pool.get_client = AsyncMock(side_effect=RuntimeError("offline"))
        await parser.tg_pool.prewarm()  # must not raise
    finally:
        await parser._resources.aclose()



@pytest.mark.asyncio
async def test_telegram_edge_cases_and_mixed_album(make_parser_config):
    from data.plugins.astrbot_plugin_parser.core.parsers.telegram.client import (
        parse_telethon_proxy,
    )

    parser = _make_tg_parser(make_parser_config)
    try:
        # 1. Trailing ASCII sentence punctuation on URLs
        kw, m = parser.search_url("看看这个 https://t.me/demo_chan/123.")
        assert kw == "t.me/" and m.group("channel") == "demo_chan" and m.group("msg_id") == "123"
        kw2, m2 = parser.search_url("(https://t.me/c/987654/456),")
        assert kw2 == "t.me/c/" and m2.group("chat_id") == "987654" and m2.group("msg_id") == "456"

        # 2. Web preview video enforces max_duration before downloading
        parser.cfg.max_duration = 5
        parser._fetch_embed_html = AsyncMock(return_value=SMALL_VIDEO_HTML)
        web_vid_post = await parser.parse_public_post(
            "demo_chan", 10, url="https://t.me/demo_chan/10"
        )
        vid_item = next(c for c in web_vid_post.contents if isinstance(c, VideoContent))
        with pytest.raises(DurationLimitException):
            await vid_item.source.get_path()

        # 3. Private channel entity resolution falls back to get_dialogs() on ValueError
        ent_obj = SimpleNamespace(id=987654, title="Private", username=None)
        resolved_once = {"done": False}

        async def get_entity(ref):
            if not resolved_once["done"]:
                raise ValueError("Could not find input entity")
            return ent_obj

        async def get_dialogs():
            resolved_once["done"] = True
            return []

        m1 = SimpleNamespace(id=1, grouped_id=77, message="mixed", photo=SimpleNamespace(id=101), document=None, date=datetime(2026, 12, 25, tzinfo=UTC), views=1)
        m2 = SimpleNamespace(id=2, grouped_id=77, message="", photo=None, document=SimpleNamespace(id=202, mime_type="video/mp4", size=100, attributes=[DocumentAttributeVideo(duration=2)], thumbs=[]), date=datetime(2026, 12, 25, tzinfo=UTC), views=1)
        m3 = SimpleNamespace(id=3, grouped_id=77, message="", photo=SimpleNamespace(id=303), document=None, date=datetime(2026, 12, 25, tzinfo=UTC), views=1)
        fake_client = SimpleNamespace(
            get_entity=AsyncMock(side_effect=get_entity),
            get_dialogs=AsyncMock(side_effect=get_dialogs),
            get_messages=AsyncMock(side_effect=[m1, [m1, m2, m3]]),
            is_connected=lambda: True,
        )
        parser.tg_pool.get_client = AsyncMock(return_value=fake_client)
        mixed_post = await parser.parse_private_post(
            987654, 1, url="https://t.me/c/987654/1"
        )
        fake_client.get_dialogs.assert_awaited_once()
        # 4. Mixed album preserves original order: Text -> Image -> Video -> Image
        assert [type(c) for c in mixed_post.contents] == [
            TextContent,
            ImageContent,
            VideoContent,
            ImageContent,
        ]

        # 5. Cache hit still enforces updated max_size
        cached = parser.cfg.temp_dir / "tg_cached_check.mp4"
        cached.write_bytes(b"x" * 2048)
        parser.cfg.max_size = 512
        src = parser._telethon_download_source(
            client=fake_client, msg=m2, cache_name="tg_cached_check.mp4"
        )
        with pytest.raises(SizeLimitException):
            await src.get_path()

        # 6. Malformed proxy URL fails closed instead of silently returning None
        assert parse_telethon_proxy("") is None
        with pytest.raises(ValueError):
            parse_telethon_proxy("http://127.0.0.1:notaport")
        with pytest.raises(ValueError):
            parse_telethon_proxy("ftp://127.0.0.1:1080")
    finally:
        await parser._resources.aclose()


@pytest.mark.asyncio
async def test_telegram_parallel_download_retries_flood_wait_byte_exact(
    make_parser_config,
):
    from telethon.errors import FloodWaitError

    from data.plugins.astrbot_plugin_parser.core.parsers.telegram import parser as tg_mod

    parser = _make_tg_parser(make_parser_config)
    try:
        size = 2 * tg_mod._PART_SIZE + 10
        blob = (b"ab\ncd\r\n" * (size // 7 + 1))[:size]
        flooded: set[int] = set()

        async def iter_download(media, *, offset, limit, request_size):
            if offset == tg_mod._PART_SIZE and offset not in flooded:
                flooded.add(offset)
                raise FloodWaitError(request=None, capture=0)
            yield blob[offset : offset + request_size]

        fake_msg = SimpleNamespace(id=3, media="MEDIA", document=SimpleNamespace(size=size))
        fake_client = SimpleNamespace(
            iter_download=iter_download, download_media=AsyncMock()
        )
        parser.cfg.max_size = 50 * 1024 * 1024
        source = parser._telethon_download_source(
            client=fake_client, msg=fake_msg, cache_name="tg_flood.bin", max_size=size
        )
        path = await source.get_path()
        assert flooded == {tg_mod._PART_SIZE}
        assert path.read_bytes() == blob
        fake_client.download_media.assert_not_awaited()
    finally:
        await parser._resources.aclose()
