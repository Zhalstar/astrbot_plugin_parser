"""Parse Telegram channel posts (web preview + Telethon MTProto fallback)."""

from __future__ import annotations

import asyncio
import mimetypes
import os
import re
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs
from uuid import uuid4

from aiohttp import ClientError
from bs4 import BeautifulSoup
from bs4.element import Tag

from astrbot.api import logger

from ...config import PluginConfig
from ...downloaders import AiohttpDownloader
from ...exception import (
    ContentUnavailableError,
    DurationLimitException,
    ParseException,
    SizeLimitException,
)
from ...models import (
    AudioContent,
    Author,
    Content,
    GalleryContent,
    ImageContent,
    MediaSource,
    Platform,
    Post,
    TextContent,
    VideoContent,
)
from ...utils.counts import parse_count
from ...utils.url import is_trusted_https_url
from ..base import BaseParser, handle
from .client import TelegramClientPool, TelegramQRLogin, read_telethon_credentials

# MTProto GetFile allows at most 512 KiB per request; latency dominates serial
# downloads, so large documents are fetched as concurrent 512 KiB parts.
_PART_SIZE = 512 * 1024
_PARALLEL_WORKERS = 8
# Anything needing more than one request benefits from concurrent parts.
_PARALLEL_MIN_SIZE = _PART_SIZE + 1
_PART_RETRIES = 3

_MEDIA_HOSTS = (
    "telesco.pe",
    "cdn-telegram.org",
    "telegram.org",
    "t.me",
    "telegram.me",
    "telegram.dog",
)

_RESERVED_CHANNELS = frozenset(
    {
        "c",
        "s",
        "addstickers",
        "addemoji",
        "addtheme",
        "addlist",
        "joinchat",
        "proxy",
        "socks",
        "share",
        "iv",
        "bg",
        "setlanguage",
        "confirmphone",
        "login",
        "giftcode",
        "boost",
        "nft",
        "invoice",
        "m",
    }
)

_PUBLIC_POST_RE = (
    r"(?<![\w.@/%=-])(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/"
    r"(?:s/)?(?P<channel>[A-Za-z][A-Za-z0-9_]{3,31})/"
    r"(?P<msg_id>[1-9][0-9]{0,12})"
    r"(?:/?(?:\?(?P<query>[^\s<>\"'\]).,!?:;，。！？；、#]*))?)"
    r"(?=$|[\s<>\"'\]).,!?:;，。！？；、#])"
)

_PRIVATE_POST_RE = (
    r"(?<![\w.@/%=-])(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/"
    r"c/(?P<chat_id>[1-9][0-9]{0,18})/"
    r"(?P<msg_id>[1-9][0-9]{0,12})"
    r"(?:/?(?:\?(?P<query>[^\s<>\"'\]).,!?:;，。！？；、#]*))?)"
    r"(?=$|[\s<>\"'\]).,!?:;，。！？；、#])"
)

_BG_URL_RE = re.compile(r"url\(\s*['\"]?(https?://[^'\")\s]+)['\"]?\s*\)", re.IGNORECASE)

_WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def _extract_bg_url(tag: Tag | None) -> str | None:
    if tag is None:
        return None
    style = str(tag.get("style") or "")
    match = _BG_URL_RE.search(style)
    if not match:
        return None
    url = match.group(1).strip()
    return url if is_trusted_https_url(url, _MEDIA_HOSTS) else None


def _parse_duration(raw: str | None) -> float:
    if not raw:
        return 0.0
    parts = [p.strip() for p in raw.strip().split(":")]
    if not all(p.isdigit() for p in parts):
        return 0.0
    if len(parts) == 2:
        return float(int(parts[0]) * 60 + int(parts[1]))
    if len(parts) == 3:
        return float(int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
    return 0.0


def _extract_message_text(text_el: Tag | None) -> str:
    if text_el is None:
        return ""
    clone = BeautifulSoup(str(text_el), "html.parser")
    for br in clone.find_all("br"):
        br.replace_with("\n")
    text = clone.get_text()
    lines = [line.rstrip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def _parse_tg_views(raw: str | None) -> int | None:
    if not raw:
        return None
    text = raw.strip().replace(",", "")
    if not text:
        return None
    multipliers = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}
    last = text[-1].lower()
    if last in multipliers:
        try:
            return int(round(float(text[:-1]) * multipliers[last]))
        except ValueError:
            return None
    return parse_count(text)


def _has_single_flag(query: str | None) -> bool:
    if not query:
        return False
    params = parse_qs(query, keep_blank_values=True)
    return "single" in params


def _group_media_items(items: list[Content]) -> list[Content]:
    """Preserve item order while grouping adjacent ImageContent runs into GalleryContent."""
    grouped: list[Content] = []
    image_run: list[ImageContent] = []

    def flush_images() -> None:
        if not image_run:
            return
        if len(image_run) == 1:
            grouped.append(image_run[0])
        else:
            grouped.append(GalleryContent(tuple(image_run)))
        image_run.clear()

    for item in items:
        if isinstance(item, ImageContent):
            image_run.append(item)
        else:
            flush_images()
            grouped.append(item)
    flush_images()
    return grouped


def _guess_doc_suffix(doc: Any, default: str) -> str:
    for attr in getattr(doc, "attributes", None) or ():
        name = getattr(attr, "file_name", None)
        if isinstance(name, str) and "." in name:
            ext = Path(name).suffix.lower()
            if ext and len(ext) <= 8:
                return ext
    mime = getattr(doc, "mime_type", None) or ""
    if mime == "video/mp4":
        return ".mp4"
    if mime == "image/jpeg":
        return ".jpg"
    if mime == "image/png":
        return ".png"
    if mime == "image/webp":
        return ".webp"
    if mime == "audio/ogg":
        return ".ogg"
    guessed = mimetypes.guess_extension(mime) if mime else None
    return guessed or default


class TelegramParser(BaseParser):
    """Parse public and Telethon-accessible Telegram channel posts."""

    platform: ClassVar[Platform] = Platform("telegram", "Telegram")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.mycfg = config.parser.telegram
        self.downloader = AiohttpDownloader(
            config,
            headers=_WEB_HEADERS,
            proxy=self.proxy,
        )
        self._resources.push_async_callback(self.downloader.close)
        self.tg_pool = TelegramClientPool(config, proxy=self.proxy)
        self._resources.push_async_callback(self.tg_pool.close)
        self._prewarm_task: asyncio.Task[None] | None = None
        if read_telethon_credentials(config) is not None:
            with suppress(RuntimeError):
                self._prewarm_task = asyncio.get_running_loop().create_task(
                    self.tg_pool.prewarm()
                )
                self._resources.push_async_callback(self._cancel_prewarm)
        qr_login = TelegramQRLogin(config, proxy=self.proxy)
        self.login_flow = qr_login.run
        self.check_login = qr_login.check

    @handle("t.me/c/", _PRIVATE_POST_RE)
    @handle("telegram.me/c/", _PRIVATE_POST_RE)
    @handle("telegram.dog/c/", _PRIVATE_POST_RE)
    async def _parse_private_post(self, searched: re.Match[str]) -> Post:
        chat_id = int(searched.group("chat_id"))
        msg_id = int(searched.group("msg_id"))
        single = _has_single_flag(searched.group("query"))
        url = f"https://t.me/c/{chat_id}/{msg_id}"
        return await self.parse_private_post(chat_id, msg_id, url=url, single=single)

    @handle("t.me/", _PUBLIC_POST_RE)
    @handle("telegram.me/", _PUBLIC_POST_RE)
    @handle("telegram.dog/", _PUBLIC_POST_RE)
    async def _parse_public_post(self, searched: re.Match[str]) -> Post:
        channel = searched.group("channel")
        if channel.lower() in _RESERVED_CHANNELS:
            raise ParseException(f"不支持的 Telegram 路径: {channel}")
        msg_id = int(searched.group("msg_id"))
        single = _has_single_flag(searched.group("query"))
        url = f"https://t.me/{channel}/{msg_id}"
        return await self.parse_public_post(channel, msg_id, url=url, single=single)

    async def _fetch_embed_html(self, channel: str, msg_id: int, *, single: bool) -> str:
        embed_url = f"https://t.me/{channel}/{msg_id}?embed=1&mode=tme"
        if single:
            embed_url += "&single=1"
        async with self.session.get(
            embed_url,
            headers=_WEB_HEADERS,
            allow_redirects=True,
        ) as resp:
            if resp.status >= 400:
                raise ParseException(f"Telegram 网页预览请求失败: HTTP {resp.status}")
            return await resp.text()

    def _parse_embed_html(
        self,
        html: str,
        *,
        channel: str,
        msg_id: int,
        url: str,
    ) -> tuple[Post | None, bool, str | None, str | None]:
        """Parse Telegram embed HTML.

        Returns:
            (post, needs_telethon, web_avatar_url, web_video_thumb_url)
        """
        soup = BeautifulSoup(html, "html.parser")
        error_el = soup.select_one(".tgme_widget_message_error")
        if error_el is not None:
            return None, True, None, None

        owner_el = soup.select_one(
            ".tgme_widget_message_owner_name, .tgme_widget_message_author_name"
        )
        author_name = owner_el.get_text(" ", strip=True) if owner_el else channel

        avatar_el = soup.select_one(".tgme_widget_message_user_photo img")
        raw_avatar = str(avatar_el.get("src") or "").strip() if avatar_el else ""
        avatar_url = (
            raw_avatar if is_trusted_https_url(raw_avatar, _MEDIA_HOSTS) else None
        )

        timestamp = None
        time_el = soup.select_one("time[datetime]")
        if time_el and time_el.get("datetime"):
            with suppress(ValueError):
                timestamp = int(
                    datetime.fromisoformat(str(time_el["datetime"])).timestamp()
                )

        views_el = soup.select_one(".tgme_widget_message_views")
        view_count = (
            _parse_tg_views(views_el.get_text(strip=True))
            if views_el is not None
            else None
        )

        body_text = _extract_message_text(soup.select_one(".tgme_widget_message_text"))

        not_supported_el = soup.select_one(".message_media_not_supported_label")
        not_supported_text = (
            not_supported_el.get_text(" ", strip=True) if not_supported_el else ""
        )

        # Extract videos and photos
        contents: list[Content] = []
        if body_text:
            contents.append(TextContent(body_text))

        ordered_media: list[Content] = []
        has_videos = False
        video_thumb_url: str | None = None
        video_duration = 0.0
        needs_telethon = False

        for el in soup.select(
            ".tgme_widget_message_video_player, "
            ".tgme_widget_message_roundvideo_player, "
            "a.tgme_widget_message_photo_wrap"
        ):
            classes = set(el.get("class") or [])
            if "tgme_widget_message_photo_wrap" in classes:
                img_url = _extract_bg_url(el)
                if img_url:
                    ordered_media.append(
                        ImageContent(
                            self.downloader.download(
                                img_url, default_suffix=".jpg", headers=_WEB_HEADERS
                            )
                        )
                    )
                continue

            thumb = _extract_bg_url(el.select_one(".tgme_widget_message_video_thumb"))
            if thumb and video_thumb_url is None:
                video_thumb_url = thumb
            dur_el = el.select_one(
                ".message_video_duration, .tgme_widget_message_roundvideo_duration"
            )
            dur = _parse_duration(dur_el.get_text(strip=True) if dur_el else None)
            if dur > 0 and video_duration == 0.0:
                video_duration = dur

            video_tag = el.select_one("video[src]")
            src = str(video_tag.get("src") or "").strip() if video_tag else ""
            if src and is_trusted_https_url(src, _MEDIA_HOSTS):
                has_videos = True
                is_gif = "js-message_gif" in classes or (
                    video_tag is not None
                    and video_tag.has_attr("loop")
                    and dur == 0.0
                )
                raw_source = self.downloader.download(
                    src, default_suffix=".mp4", headers=_WEB_HEADERS
                )
                ordered_media.append(
                    VideoContent(
                        self._bounded_duration_source(raw_source, duration=dur),
                        cover=self.downloader.download(
                            thumb, default_suffix=".jpg", headers=_WEB_HEADERS
                        )
                        if thumb
                        else None,
                        duration=dur,
                        animated=is_gif,
                    )
                )
            else:
                needs_telethon = True

        # Check orphan video_thumb outside standard player wrappers
        if not has_videos and video_thumb_url is None:
            orphan_thumb = _extract_bg_url(
                soup.select_one(".tgme_widget_message_video_thumb")
            )
            if orphan_thumb:
                video_thumb_url = orphan_thumb
                dur_el = soup.select_one(".message_video_duration")
                video_duration = _parse_duration(
                    dur_el.get_text(strip=True) if dur_el else None
                )
                needs_telethon = True

        if not_supported_text:
            needs_telethon = True

        if ordered_media:
            contents.extend(_group_media_items(ordered_media))
        elif video_thumb_url:
            # Fallback preview when video is too big for web embed
            contents.append(
                ImageContent(
                    self.downloader.download(
                        video_thumb_url, default_suffix=".jpg", headers=_WEB_HEADERS
                    )
                )
            )

        author = Author(
            author_name,
            avatar=self.downloader.download(
                avatar_url, default_suffix=".jpg", headers=_WEB_HEADERS
            )
            if avatar_url
            else None,
            source_id=channel,
            profile_url=f"https://t.me/{channel}",
        )

        # If we have neither text nor media nor video thumb, let Telethon try.
        if not contents:
            needs_telethon = True
            return None, True, avatar_url, video_thumb_url

        post = Post(
            platform=self.platform,
            source_id=f"{channel}/{msg_id}",
            url=url,
            title="",
            author=author,
            contents=contents,
            timestamp=timestamp,
            duration=int(video_duration) if video_duration > 0 else None,
            view_count=view_count,
        )
        return post, needs_telethon, avatar_url, video_thumb_url

    async def parse_public_post(
        self, channel: str, msg_id: int, *, url: str, single: bool = False
    ) -> Post:
        web_post: Post | None = None
        needs_telethon = False
        web_avatar_url: str | None = None
        web_video_thumb_url: str | None = None

        try:
            html = await self._fetch_embed_html(channel, msg_id, single=single)
            web_post, needs_telethon, web_avatar_url, web_video_thumb_url = (
                self._parse_embed_html(html, channel=channel, msg_id=msg_id, url=url)
            )
        except (ClientError, TimeoutError, ParseException) as exc:
            logger.warning(
                "[telegram] Web preview failed for %s/%s (%s), trying Telethon",
                channel,
                msg_id,
                exc,
            )
            needs_telethon = True

        if not needs_telethon and web_post is not None:
            return web_post

        # Attempt Telethon MTProto fallback (e.g. >10MB videos or restricted preview)
        try:
            tg_post = await self._parse_via_telethon(
                entity_ref=channel,
                scope=f"pub_{channel}",
                msg_id=msg_id,
                url=url,
                single=single,
                web_avatar_url=web_avatar_url,
                web_video_thumb_url=web_video_thumb_url,
            )
            if tg_post is not None:
                return tg_post
        except (ContentUnavailableError, DurationLimitException, SizeLimitException):
            raise
        except Exception as exc:
            logger.warning(
                "[telegram] Telethon fallback failed for %s/%s: %s",
                channel,
                msg_id,
                exc,
            )

        if web_post is not None:
            hint = TextContent(
                "（该视频/媒体超过 Telegram 网页预览上限，请配置或扫码登录 Telegram 后下载原文件）"
            )
            return Post(
                platform=web_post.platform,
                source_id=web_post.source_id,
                url=web_post.url,
                title=web_post.title,
                author=web_post.author,
                contents=[*web_post.contents, hint],
                timestamp=web_post.timestamp,
                duration=web_post.duration,
                view_count=web_post.view_count,
            )

        raise ParseException(
            "无法解析该 Telegram 帖子（可能需要配置或扫码登录 Telegram）"
        )

    async def parse_private_post(
        self, chat_id: int, msg_id: int, *, url: str, single: bool = False
    ) -> Post:
        peer_id = int(f"-100{chat_id}")
        tg_post = await self._parse_via_telethon(
            entity_ref=peer_id,
            scope=f"c_{chat_id}",
            msg_id=msg_id,
            url=url,
            single=single,
        )
        if tg_post is None:
            raise ParseException(
                "私密频道/群组链接需要配置并扫码登录 Telegram 账号后才可解析"
            )
        return tg_post

    async def _cancel_prewarm(self) -> None:
        task = self._prewarm_task
        self._prewarm_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task

    async def _parallel_download(
        self, client: Any, msg: Any, partial: Path, size: int
    ) -> None:
        """Fetch a document as concurrent 512 KiB parts written at their offsets."""
        from telethon.errors import FloodWaitError

        parts = -(-size // _PART_SIZE)
        indices = iter(range(parts))
        slots = self.tg_pool.part_slots
        media = msg.media

        async def fetch(offset: int) -> bytes:
            for attempt in range(_PART_RETRIES):
                try:
                    async with slots:
                        async for chunk in client.iter_download(
                            media, offset=offset, limit=1, request_size=_PART_SIZE
                        ):
                            return bytes(chunk)
                    return b""
                except FloodWaitError as exc:
                    if exc.seconds > 30 or attempt == _PART_RETRIES - 1:
                        raise
                    await asyncio.sleep(exc.seconds + 1)
                except (ConnectionError, TimeoutError):
                    if attempt == _PART_RETRIES - 1:
                        raise
                    await asyncio.sleep(0.5 * (attempt + 1))
            return b""

        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        fd = os.open(partial, flags, 0o644)
        try:
            os.ftruncate(fd, size)

            async def worker() -> None:
                for idx in indices:
                    offset = idx * _PART_SIZE
                    data = await fetch(offset)
                    if len(data) != min(_PART_SIZE, size - offset):
                        raise ParseException("Telegram 分片长度异常")
                    if hasattr(os, "pwrite"):
                        os.pwrite(fd, data, offset)
                    else:
                        os.lseek(fd, offset, os.SEEK_SET)
                        os.write(fd, data)

            async with asyncio.TaskGroup() as group:
                for _ in range(min(_PARALLEL_WORKERS, parts)):
                    group.create_task(worker())
        finally:
            os.close(fd)

    def _bounded_duration_source(
        self, source: MediaSource, *, duration: float
    ) -> MediaSource:
        if duration <= 0:
            return source

        async def load() -> Path:
            if duration > self.cfg.max_duration:
                raise DurationLimitException
            return await source.get_path()

        return MediaSource(
            load,
            url=source.url,
            filename=source.download_filename or "",
        )

    async def _resolve_entity(self, client: Any, entity_ref: str | int) -> Any:
        """Resolve channel/chat entity; refresh dialogs if private channel hash is missing."""
        try:
            return await client.get_entity(entity_ref)
        except ValueError:
            if not isinstance(entity_ref, int):
                raise
            get_dialogs = getattr(client, "get_dialogs", None)
            if get_dialogs is None:
                raise
            await get_dialogs()
            return await client.get_entity(entity_ref)

    def _telethon_download_source(
        self,
        *,
        client: Any,
        msg: Any,
        cache_name: str,
        max_size: int | None = None,
        duration: float = 0.0,
        thumb: int | None = None,
    ) -> MediaSource:
        target = self.cfg.temp_dir / cache_name

        async def load() -> Path:
            if duration > 0 and duration > self.cfg.max_duration:
                raise DurationLimitException
            if max_size is not None and max_size > self.cfg.max_size:
                raise SizeLimitException
            if target.is_file():
                cached_size = target.stat().st_size
                if cached_size > self.cfg.max_size:
                    raise SizeLimitException
                if cached_size > 0:
                    return target

            active_client = client
            is_connected = getattr(active_client, "is_connected", None)
            if callable(is_connected) and not is_connected():
                refreshed = await self.tg_pool.get_client()
                if refreshed is not None:
                    active_client = refreshed

            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(f".{uuid4().hex}.part{target.suffix}")
            try:
                kwargs: dict[str, Any] = {"file": str(partial)}
                if thumb is not None:
                    kwargs["thumb"] = thumb
                downloaded: Any = None
                if (
                    thumb is None
                    and max_size is not None
                    and max_size >= _PARALLEL_MIN_SIZE
                    and getattr(msg, "document", None) is not None
                ):
                    try:
                        await self._parallel_download(
                            active_client, msg, partial, max_size
                        )
                        downloaded = str(partial)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "[telegram] Parallel download failed (%s), using serial download",
                            type(exc).__name__,
                        )
                        with suppress(OSError):
                            partial.unlink(missing_ok=True)
                if downloaded is None:
                    downloaded = await active_client.download_media(msg, **kwargs)
                if not downloaded or not partial.is_file() or partial.stat().st_size == 0:
                    raise ParseException("Telegram 媒体下载为空")
                if partial.stat().st_size > self.cfg.max_size:
                    raise SizeLimitException
                partial.replace(target)
                return target
            finally:
                with suppress(OSError):
                    partial.unlink(missing_ok=True)

        return MediaSource(load, filename=cache_name)

    async def _parse_via_telethon(
        self,
        *,
        entity_ref: str | int,
        scope: str,
        msg_id: int,
        url: str,
        single: bool = False,
        web_avatar_url: str | None = None,
        web_video_thumb_url: str | None = None,
    ) -> Post | None:
        client = await self.tg_pool.get_client()
        if client is None:
            return None

        entity = await self._resolve_entity(client, entity_ref)
        target_msg = await client.get_messages(entity, ids=msg_id)
        if target_msg is None:
            raise ContentUnavailableError("未找到该 Telegram 消息或无权限访问")

        messages = [target_msg]
        grouped_id = getattr(target_msg, "grouped_id", None)
        if grouped_id and not single:
            neighbor_ids = list(range(max(1, msg_id - 9), msg_id + 10))
            neighbors = await client.get_messages(entity, ids=neighbor_ids)
            grouped = [
                m
                for m in (neighbors or ())
                if m is not None and getattr(m, "grouped_id", None) == grouped_id
            ]
            if grouped:
                messages = sorted(grouped, key=lambda m: m.id)

        author_name = (
            getattr(entity, "title", None)
            or getattr(entity, "username", None)
            or str(entity_ref)
        )
        username = getattr(entity, "username", None)
        avatar_source: MediaSource | None = (
            self.downloader.download(
                web_avatar_url, default_suffix=".jpg", headers=_WEB_HEADERS
            )
            if web_avatar_url
            else None
        )
        author = Author(
            str(author_name),
            avatar=avatar_source,
            source_id=str(username or getattr(entity, "id", scope)),
            profile_url=f"https://t.me/{username}" if username else None,
        )

        # Combine caption text from the group (Telegram attaches album caption to one item)
        texts: list[str] = []
        for m in messages:
            caption = (getattr(m, "message", None) or "").strip()
            if caption and caption not in texts:
                texts.append(caption)
        body_text = "\n\n".join(texts)

        contents: list[Content] = []
        if body_text:
            contents.append(TextContent(body_text))

        ordered_media: list[Content] = []
        first_duration: float = 0.0

        for m in messages:
            photo_obj = getattr(m, "photo", None)
            if photo_obj is not None:
                media_tag = f"_{photo_obj.id}" if getattr(photo_obj, "id", None) else ""
                ordered_media.append(
                    ImageContent(
                        self._telethon_download_source(
                            client=client,
                            msg=m,
                            cache_name=f"tg_{scope}_{m.id}{media_tag}.jpg",
                        )
                    )
                )
                continue

            doc = getattr(m, "document", None)
            if doc is None:
                continue
            mime = str(getattr(doc, "mime_type", None) or "").lower()
            attrs = getattr(doc, "attributes", None) or ()
            doc_size = getattr(doc, "size", None)
            doc_id = getattr(doc, "id", None)
            media_tag = f"_{doc_id}" if doc_id else ""

            video_attr = next(
                (a for a in attrs if type(a).__name__ == "DocumentAttributeVideo"),
                None,
            )
            animated_attr = next(
                (a for a in attrs if type(a).__name__ == "DocumentAttributeAnimated"),
                None,
            )
            audio_attr = next(
                (a for a in attrs if type(a).__name__ == "DocumentAttributeAudio"),
                None,
            )

            if mime.startswith("video/") or video_attr is not None:
                dur = float(getattr(video_attr, "duration", 0) or 0)
                if dur > 0 and first_duration == 0.0:
                    first_duration = dur
                w = int(getattr(video_attr, "w", 0) or 0)
                h = int(getattr(video_attr, "h", 0) or 0)
                dims = (w, h) if w > 0 and h > 0 else None
                is_gif = animated_attr is not None or mime == "image/gif"
                ext = _guess_doc_suffix(doc, ".mp4")

                cover: MediaSource | None = None
                if m.id == msg_id and web_video_thumb_url:
                    cover = self.downloader.download(
                        web_video_thumb_url,
                        default_suffix=".jpg",
                        headers=_WEB_HEADERS,
                    )
                elif getattr(doc, "thumbs", None):
                    cover = self._telethon_download_source(
                        client=client,
                        msg=m,
                        cache_name=f"tg_{scope}_{m.id}{media_tag}_thumb.jpg",
                        thumb=-1,
                    )

                ordered_media.append(
                    VideoContent(
                        self._telethon_download_source(
                            client=client,
                            msg=m,
                            cache_name=f"tg_{scope}_{m.id}{media_tag}{ext}",
                            max_size=int(doc_size) if isinstance(doc_size, int) else None,
                            duration=dur,
                        ),
                        cover=cover,
                        duration=dur,
                        dimensions=dims,
                        animated=is_gif,
                    )
                )
            elif mime.startswith("image/"):
                ext = _guess_doc_suffix(doc, ".jpg")
                ordered_media.append(
                    ImageContent(
                        self._telethon_download_source(
                            client=client,
                            msg=m,
                            cache_name=f"tg_{scope}_{m.id}{media_tag}{ext}",
                            max_size=int(doc_size) if isinstance(doc_size, int) else None,
                        )
                    )
                )
            elif mime.startswith("audio/") or audio_attr is not None:
                dur = float(getattr(audio_attr, "duration", 0) or 0)
                ext = _guess_doc_suffix(doc, ".mp3")
                ordered_media.append(
                    AudioContent(
                        self._telethon_download_source(
                            client=client,
                            msg=m,
                            cache_name=f"tg_{scope}_{m.id}{media_tag}{ext}",
                            max_size=int(doc_size) if isinstance(doc_size, int) else None,
                            duration=dur,
                        ),
                        duration=dur,
                        title=str(getattr(audio_attr, "title", None) or ""),
                    )
                )

        contents.extend(_group_media_items(ordered_media))

        if not contents:
            raise ParseException("该 Telegram 消息不包含可解析的文本或媒体内容")

        msg_date = getattr(target_msg, "date", None)
        timestamp = int(msg_date.timestamp()) if isinstance(msg_date, datetime) else None
        views = getattr(target_msg, "views", None)

        return Post(
            platform=self.platform,
            source_id=f"{scope}/{msg_id}",
            url=url,
            title="",
            author=author,
            contents=contents,
            timestamp=timestamp,
            duration=int(first_duration) if first_duration > 0 else None,
            view_count=int(views) if isinstance(views, int) and views >= 0 else None,
        )
