"""Wallpaper Engine (Steam Workshop AppID 431960) parser, search, and downloader."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from collections import OrderedDict
from contextlib import suppress
from functools import partial
from pathlib import Path
from re import Match
from time import monotonic
from typing import Any, ClassVar
from urllib.parse import urlencode
from uuid import uuid4

from aiohttp import ClientError
from astrbot.api import logger
from bs4 import BeautifulSoup

from ...cache import Page, PagePosition
from ...config import PluginConfig
from ...constants import COMMON_HEADER
from ...downloaders import AiohttpDownloader
from ...exception import ContentUnavailableError, DownloadException, ParseException
from ...models import (
    AudioContent,
    Author,
    Comment,
    CommentThread,
    Content,
    GalleryContent,
    ImageContent,
    MediaSource,
    Platform,
    Post,
    TextContent,
    VideoContent,
)
from ...utils.comments import parse_comment_count, parse_comment_id
from ...utils.url import is_trusted_https_url
from ...utils.webpage import fetch_public_page
from ..base import BaseParser, handle
from .login import SteamQRLogin, extract_web_cookies, resolve_steam_credentials
from .steam_cdn import (
    WALLPAPER_ENGINE_APP_ID,
    SteamDownloadError,
    SteamWorkshopCMClient,
    download_direct_file,
)
from .unpack import collect_wallpaper_assets

AGE_RATING_EVERYONE = "Everyone"
AGE_RATING_QUESTIONABLE = "Questionable"
AGE_RATING_MATURE = "Mature"
ALL_AGE_RATINGS = (AGE_RATING_EVERYONE, AGE_RATING_QUESTIONABLE, AGE_RATING_MATURE)
DEFAULT_AGE_RATINGS = (AGE_RATING_EVERYONE,)
_AGE_RATING_CANONICAL = {
    "everyone": AGE_RATING_EVERYONE,
    "questionable": AGE_RATING_QUESTIONABLE,
}
MATURE_TAGS = frozenset({"mature", "adult only", "adult", "hentai", "nsfw"})
MATURE_DESCRIPTORS = frozenset({3, 4})  # AdultOnlySexualContent / FrequentViolence
PRIMARY_TYPE_TAGS = ("Scene", "Video", "Web", "Application")
RESOLUTION_RE = re.compile(r"^\d{3,5}\s*x\s*\d{3,5}$", re.I)
CACHE_COMPLETE_MARKER = ".complete"
CACHE_MAX_ENTRIES = 12
CACHE_MAX_TOTAL_BYTES = 500 * 1024 * 1024
STALE_TMP_AGE_SECONDS = 3600

_COMPACT_RES_MAP = {
    "3840x2160": "4K",
    "2560x1440": "2K",
    "1920x1080": "1080p",
    "1280x720": "720p",
}
_BBCODE_URL_RE = re.compile(r"\[url=([^\]]+)\](.*?)\[/url\]", re.I | re.S)
_BBCODE_IMG_RE = re.compile(r"\[img\].*?\[/img\]", re.I | re.S)
_BBCODE_LIST_ITEM_RE = re.compile(r"\[\*\]\s*")
_BBCODE_HR_RE = re.compile(r"\[hr\]\s*(?:\[/hr\])?", re.I)
_BBCODE_TAG_RE = re.compile(
    r"\[/?(?:b|i|u|strike|h[1-6]|spoiler|quote|code|list|olist|table|tr|th|td|noparse|url)(?:=[^\]]*)?\]",
    re.I,
)


def _format_size(size_bytes: int, *, compact: bool = False) -> str:
    if size_bytes <= 0:
        return ""
    sep = "" if compact else " "
    if size_bytes >= 1024 * 1024 * 1024:
        val = size_bytes / (1024**3)
        return f"{val:.1f}{sep}GB" if compact else f"{val:.2f}{sep}GB"
    if size_bytes >= 1024 * 1024:
        val = size_bytes / (1024**2)
        if compact and val >= 100:
            return f"{val:.0f}{sep}MB"
        return f"{val:.1f}{sep}MB"
    if size_bytes >= 1024:
        val = size_bytes / 1024
        return f"{val:.0f}{sep}KB" if compact else f"{val:.1f}{sep}KB"
    return f"{size_bytes}{sep}B"


def _clean_steam_bbcode(text: str) -> str:
    """Convert Steam Workshop BBCode description into clean readable plain text."""
    if not text or "[" not in text:
        return text.strip()

    def _replace_url(match: Match[str]) -> str:
        href = match.group(1).strip().strip("\"'")
        label = match.group(2).strip()
        if not label or label == href:
            return href
        return f"{label} ({href})"

    cleaned = _BBCODE_URL_RE.sub(_replace_url, text)
    cleaned = _BBCODE_IMG_RE.sub("", cleaned)
    cleaned = _BBCODE_HR_RE.sub("\n", cleaned)
    cleaned = _BBCODE_LIST_ITEM_RE.sub("• ", cleaned)
    cleaned = _BBCODE_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"\r\n?", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for child in path.rglob("*"):
        if child.is_file():
            with suppress(OSError):
                total += child.stat().st_size
    return total


def _prune_wallpaper_cache(
    cache_root: Path,
    *,
    max_entries: int = CACHE_MAX_ENTRIES,
    max_total_bytes: int = CACHE_MAX_TOTAL_BYTES,
    keep: Path | None = None,
) -> None:
    """Evict stale temp dirs and oldest cached wallpaper folders by LRU mtime."""
    if not cache_root.is_dir():
        return
    now = time.time()
    entries: list[tuple[float, int, Path]] = []
    for child in cache_root.iterdir():
        if not child.is_dir():
            continue
        if child.name.startswith(".tmp-"):
            with suppress(OSError):
                if now - child.stat().st_mtime > STALE_TMP_AGE_SECONDS:
                    shutil.rmtree(child, ignore_errors=True)
            continue
        marker = child / CACHE_COMPLETE_MARKER
        with suppress(OSError):
            mtime = marker.stat().st_mtime if marker.is_file() else child.stat().st_mtime
            entries.append((mtime, _dir_size_bytes(child), child))

    entries.sort(key=lambda item: item[0])
    total_bytes = sum(item[1] for item in entries)
    count = len(entries)
    keep_resolved = keep.resolve() if keep is not None else None
    for _, size, folder in entries:
        if count <= max_entries and total_bytes <= max_total_bytes:
            break
        if keep_resolved is not None and folder.resolve() == keep_resolved:
            continue
        shutil.rmtree(folder, ignore_errors=True)
        count -= 1
        total_bytes -= size


def _parse_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _extract_tags(raw_tags: object) -> tuple[str, ...]:
    if not isinstance(raw_tags, list):
        return ()
    seen: list[str] = []
    for entry in raw_tags:
        if isinstance(entry, dict):
            name = str(entry.get("display_name") or entry.get("tag") or "").strip()
        elif isinstance(entry, str):
            name = entry.strip()
        else:
            continue
        if name and name not in seen:
            seen.append(name)
    return tuple(seen)


def _is_mature(raw_tags: tuple[str, ...], raw_descriptors: object) -> bool:
    if any(tag.lower() in MATURE_TAGS for tag in raw_tags):
        return True
    if isinstance(raw_descriptors, list):
        for desc in raw_descriptors:
            if isinstance(desc, dict) and _parse_int(desc.get("id")) in MATURE_DESCRIPTORS:
                return True
            if _parse_int(desc) in MATURE_DESCRIPTORS:
                return True
    return False


def _classify_age_rating(
    raw_tags: tuple[str, ...], raw_descriptors: object
) -> str | None:
    """Classify a Workshop item into Everyone / Questionable / Mature (or None)."""
    if _is_mature(raw_tags, raw_descriptors):
        return AGE_RATING_MATURE
    if any(tag.lower() == "questionable" for tag in raw_tags):
        return AGE_RATING_QUESTIONABLE
    if any(tag.lower() == "everyone" for tag in raw_tags):
        return AGE_RATING_EVERYONE
    return None


def _is_age_rating_allowed(
    raw_tags: tuple[str, ...],
    raw_descriptors: object,
    allowed_ratings: tuple[str, ...],
) -> bool:
    rating = _classify_age_rating(raw_tags, raw_descriptors)
    if rating == AGE_RATING_MATURE:
        return False
    if rating is None:
        return AGE_RATING_EVERYONE in allowed_ratings
    return rating in allowed_ratings


def _age_rating_query_filters(
    allowed_ratings: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Build Steam Workshop (requiredtags, excludedtags) for selected age ratings."""
    excluded = tuple(r for r in ALL_AGE_RATINGS if r not in allowed_ratings)
    required = allowed_ratings if len(allowed_ratings) == 1 else ()
    return required, excluded


def _parse_ssr_browse(html: str) -> list[dict[str, Any]]:
    """Extract workshop_browse results from Steam React SSR data."""
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="valve-ssr-data")
    if script is None or not script.string:
        return []
    try:
        outer = json.loads(script.string)
        query_raw = (outer.get("renderContext") or {}).get("queryData")
        if not isinstance(query_raw, str):
            return []
        query_data = json.loads(query_raw)
    except (json.JSONDecodeError, AttributeError, TypeError):
        return []

    for entry in query_data.get("queries") or []:
        if not isinstance(entry, dict):
            continue
        qhash = str(entry.get("queryHash") or "")
        data = (entry.get("state") or {}).get("data")
        if (
            qhash.startswith('["workshop_browse"')
            and isinstance(data, dict)
            and isinstance(data.get("results"), list)
        ):
            return [row for row in data["results"] if isinstance(row, dict)]
    return []


def _build_summary(
    tags: tuple[str, ...], file_size: int, *, compact: bool = False
) -> str:
    size_label = _format_size(file_size, compact=compact)
    wp_type = next((t for t in tags if t in PRIMARY_TYPE_TAGS), "")
    res = ""
    for t in tags:
        if RESOLUTION_RE.match(t):
            normalized = t.replace(" ", "").lower()
            res = _COMPACT_RES_MAP.get(normalized, normalized) if compact else normalized
            break
    if compact:
        return " · ".join(filter(None, (size_label, wp_type, res)))
    return " · ".join(filter(None, (wp_type, res, size_label)))


class WallpaperParser(BaseParser):
    """Search, preview, and optionally download Wallpaper Engine Workshop items."""

    platform: ClassVar[Platform] = Platform("wallpaper", "Wallpaper")
    APP_ID = WALLPAPER_ENGINE_APP_ID
    COMMUNITY_HOST = "steamcommunity.com"
    API_HOST = "api.steampowered.com"
    CDN_DOMAINS = (
        "steamstatic.com",
        "steamcdn-a.akamaihd.net",
        "steamusercontent.com",
        "akamaihd.net",
        "steamuserimages-a.akamaihd.net",
    )
    SEARCH_CACHE_TTL = 60
    SEARCH_CACHE_SIZE = 32
    MAX_API_PAGE_SIZE = 50

    def __init__(self, config: PluginConfig) -> None:
        super().__init__(config)
        self.headers = COMMON_HEADER.copy()
        self.headers["Accept-Language"] = "zh-CN,zh;q=0.9,en;q=0.8"
        self.downloader = AiohttpDownloader(
            config, headers=self.headers, proxy=self.proxy
        )
        self._resources.push_async_callback(self.downloader.close)
        self._search_cache: OrderedDict[
            tuple[str, int, int, tuple[str, ...]], tuple[float, tuple[Post, ...]]
        ] = OrderedDict()
        self._download_sem = asyncio.Semaphore(2)
        self._item_locks: dict[str, asyncio.Lock] = {}
        self._depot_keys: dict[tuple[int, int], bytes] = {}
        self._qr_login = SteamQRLogin(
            proxy=self.proxy, timeout=max(10.0, float(config.network.common_timeout))
        )
        self.login_flow = self._qr_login.run
        self.check_login = SteamQRLogin.check

    def _item_cfg(self) -> Any:
        return getattr(self.cfg.parser, "wallpaper", None)

    def _allowed_age_ratings(self) -> tuple[str, ...]:
        raw = getattr(self._item_cfg(), "age_ratings", None)
        if isinstance(raw, (list, tuple, set)):
            selected = {
                _AGE_RATING_CANONICAL[item.strip().lower()]
                for item in raw
                if isinstance(item, str)
                and item.strip().lower() in _AGE_RATING_CANONICAL
            }
            ordered = tuple(r for r in ALL_AGE_RATINGS if r in selected)
            if ordered:
                return ordered
        return DEFAULT_AGE_RATINGS

    def _community_headers(self) -> dict[str, str]:
        headers = self.headers.copy()
        if cookie := extract_web_cookies(self.cfg.get_cookies("wallpaper")):
            headers["Cookie"] = cookie
        return headers

    def _cache_get(
        self, key: tuple[str, int, int, tuple[str, ...]]
    ) -> list[Post] | None:
        cached = self._search_cache.get(key)
        if cached is not None and cached[0] > monotonic():
            return list(cached[1])
        return None

    def _cache_put(
        self, key: tuple[str, int, int, tuple[str, ...]], rows: list[Post]
    ) -> None:
        self._search_cache[key] = (monotonic() + self.SEARCH_CACHE_TTL, tuple(rows))
        self._search_cache.move_to_end(key)
        if len(self._search_cache) > self.SEARCH_CACHE_SIZE:
            self._search_cache.popitem(last=False)

    def _make_cover(self, url: str) -> ImageContent | None:
        if url and is_trusted_https_url(url, self.CDN_DOMAINS):
            return ImageContent(self.downloader.download(url, default_suffix=".jpg"))
        return None

    def _item_to_candidate(
        self, row: dict[str, Any], allowed_ratings: tuple[str, ...]
    ) -> Post | None:
        pubfile_id = str(row.get("publishedfileid") or "").strip()
        if not pubfile_id.isdigit():
            return None
        title = str(row.get("title") or "").strip()
        if not title:
            return None
        tags = _extract_tags(row.get("tags"))
        if not _is_age_rating_allowed(
            tags, row.get("content_descriptorids"), allowed_ratings
        ):
            return None

        file_size = _parse_int(row.get("file_size"))
        preview_url = str(row.get("preview_url") or "").strip()
        created = _parse_int(row.get("time_created")) or None
        updated = _parse_int(row.get("time_updated")) or None
        views = _parse_int(row.get("views")) or None
        favorites = _parse_int(row.get("favorited")) or None
        comments = _parse_int(row.get("num_comments_public"))
        return Post(
            platform=self.platform,
            source_id=pubfile_id,
            url=f"https://{self.COMMUNITY_HOST}/sharedfiles/filedetails/?id={pubfile_id}",
            title=title,
            summary=_build_summary(tags, file_size, compact=True),
            cover=self._make_cover(preview_url),
            author=None,
            timestamp=created,
            updated_at=updated,
            tags=tags,
            contents=None,
            view_count=views,
            favorite_count=favorites,
            comment_count=comments if row.get("num_comments_public") is not None else None,
        )

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search public Wallpaper Engine Workshop items by relevance."""
        keyword = keyword.strip()
        if not keyword or count < 1:
            return []
        page = max(1, page)
        allowed_ratings = self._allowed_age_ratings()
        key = (keyword, page, count, allowed_ratings)
        if (cached := self._cache_get(key)) is not None:
            return cached

        api_key = str(getattr(self._item_cfg(), "steam_api_key", None) or "").strip()
        if api_key:
            results = await self._search_via_api(
                keyword, page, count, api_key, allowed_ratings
            )
        else:
            results = await self._search_via_browse(keyword, page, allowed_ratings)

        if results:
            self._cache_put(key, results)
        return results

    async def _search_via_api(
        self,
        keyword: str,
        page: int,
        count: int,
        api_key: str,
        allowed_ratings: tuple[str, ...],
    ) -> list[Post]:
        required_tags, excluded_tags = _age_rating_query_filters(allowed_ratings)
        params: dict[str, Any] = {
            "key": api_key,
            "appid": self.APP_ID,
            "query_type": 12,  # k_PublishedFileQueryType_RankedByTextSearch
            "search_text": keyword,
            "page": page,
            "numperpage": min(count, self.MAX_API_PAGE_SIZE),
            "return_tags": "true",
            "return_short_description": "true",
            "return_vote_data": "true",
            "return_metadata": "true",
            "language": 6,  # schinese
        }
        for idx, tag in enumerate(required_tags):
            params[f"requiredtags[{idx}]"] = tag
        for idx, tag in enumerate(excluded_tags):
            params[f"excludedtags[{idx}]"] = tag
        for idx, desc_id in enumerate(sorted(MATURE_DESCRIPTORS)):
            params[f"excluded_content_descriptors[{idx}]"] = desc_id
        url = f"https://{self.API_HOST}/IPublishedFileService/QueryFiles/v1/"
        try:
            async with self.session.get(url, params=params, headers=self.headers) as resp:
                if resp.status != 200:
                    raise ParseException(f"Steam Workshop 搜索 API 返回 HTTP {resp.status}")
                payload = await resp.json(content_type=None)
        except (ClientError, TimeoutError, ValueError) as exc:
            raise ParseException(f"Steam Workshop 搜索请求失败: {exc}") from exc
        details = ((payload or {}).get("response") or {}).get("publishedfiledetails")
        if not isinstance(details, list):
            return []
        posts: list[Post] = []
        for row in details:
            if isinstance(row, dict) and (
                post := self._item_to_candidate(row, allowed_ratings)
            ):
                posts.append(post)
        return posts

    async def _search_via_browse(
        self, keyword: str, page: int, allowed_ratings: tuple[str, ...]
    ) -> list[Post]:
        required_tags, excluded_tags = _age_rating_query_filters(allowed_ratings)
        query_params: dict[str, Any] = {
            "appid": self.APP_ID,
            "searchtext": keyword,
            "browsesort": "textsearch",
            "section": "readytouseitems",
            "actualsort": "textsearch",
            "p": page,
            "l": "schinese",
        }
        for idx, tag in enumerate(required_tags):
            query_params[f"requiredtags[{idx}]"] = tag
        for idx, tag in enumerate(excluded_tags):
            query_params[f"excludedtags[{idx}]"] = tag
        query = urlencode(query_params)
        url = f"https://{self.COMMUNITY_HOST}/workshop/browse/?{query}"
        html, _ = await fetch_public_page(
            self.session,
            url,
            (self.COMMUNITY_HOST,),
            headers=self._community_headers(),
        )
        rows = _parse_ssr_browse(html)
        if not rows:
            return self._fallback_parse_browse_html(html)
        posts: list[Post] = []
        for row in rows:
            if post := self._item_to_candidate(row, allowed_ratings):
                posts.append(post)
        return posts

    def _fallback_parse_browse_html(self, html: str) -> list[Post]:
        soup = BeautifulSoup(html, "html.parser")
        results: dict[str, Post] = {}
        for item in soup.select(".workshopItem"):
            link = item.select_one("a.ugc")
            title_el = item.select_one(".workshopItemTitle")
            if link is None or title_el is None:
                continue
            pubfile_id = str(link.get("data-publishedfileid") or "").strip()
            title = title_el.get_text(strip=True)
            if not pubfile_id.isdigit() or not title or pubfile_id in results:
                continue
            img_el = item.select_one("img.workshopItemPreviewImage")
            thumb = str(img_el.get("src") or "") if img_el else ""
            results[pubfile_id] = Post(
                platform=self.platform,
                source_id=pubfile_id,
                url=f"https://{self.COMMUNITY_HOST}/sharedfiles/filedetails/?id={pubfile_id}",
                title=title,
                cover=self._make_cover(thumb),
                contents=None,
            )
        return list(results.values())

    @handle(
        "steamcommunity.com/sharedfiles/filedetails",
        r"(?<![\w.@/-])https?://steamcommunity\.com/sharedfiles/filedetails/"
        r"(?:\?[^\s#<>\]），。！？]*?\bid=([1-9]\d{0,15}))(?![0-9])",
    )
    @handle(
        "steamcommunity.com/workshop/filedetails",
        r"(?<![\w.@/-])https?://steamcommunity\.com/workshop/filedetails/"
        r"(?:\?[^\s#<>\]），。！？]*?\bid=([1-9]\d{0,15}))(?![0-9])",
    )
    async def _parse_workshop_item(self, searched: Match[str]) -> Post:
        """Fetch Wallpaper Engine Workshop item details, comments, and optional media."""
        pubfile_id = searched[1]
        page_url = f"https://{self.COMMUNITY_HOST}/sharedfiles/filedetails/?id={pubfile_id}"
        details = await self._fetch_published_file_details(pubfile_id)

        if _parse_int(details.get("result")) != 1:
            raise ContentUnavailableError("未找到该 Steam 创意工坊作品或作品未公开")
        consumer_app = _parse_int(details.get("consumer_app_id"))
        if consumer_app and consumer_app != self.APP_ID:
            raise ContentUnavailableError(
                f"该工坊作品属于 AppID {consumer_app}，不是 Wallpaper Engine ({self.APP_ID})"
            )

        title = str(details.get("title") or "").strip() or f"Wallpaper {pubfile_id}"
        tags = _extract_tags(details.get("tags"))
        allowed_ratings = self._allowed_age_ratings()
        rating = _classify_age_rating(tags, details.get("content_descriptors"))
        if rating == AGE_RATING_MATURE:
            raise ContentUnavailableError("限制级壁纸已被插件过滤")
        if not _is_age_rating_allowed(
            tags, details.get("content_descriptors"), allowed_ratings
        ):
            raise ContentUnavailableError(
                f"当前年龄分级设置未允许解析 {rating or AGE_RATING_EVERYONE} 分级壁纸"
            )

        file_size = _parse_int(details.get("file_size"))
        preview_url = str(details.get("preview_url") or "").strip()
        cover = self._make_cover(preview_url)
        description = _clean_steam_bbcode(str(details.get("description") or ""))
        hcontent_file = str(details.get("hcontent_file") or "").strip()
        direct_file_url = str(details.get("file_url") or "").strip()
        filename = str(details.get("filename") or "").strip()
        subscriptions = _parse_int(details.get("subscriptions"))
        favorites = _parse_int(details.get("favorited")) or None
        views = _parse_int(details.get("views")) or None
        created = _parse_int(details.get("time_created")) or None
        updated = _parse_int(details.get("time_updated")) or None

        author: Author | None = None
        comments: list[Comment] = []
        comment_count: int | None = None
        comment_thread: CommentThread | None = None
        raw_comment_rows = 0
        extra_images: list[str] = []
        creator_id = str(details.get("creator") or "").strip()
        with suppress(ClientError, TimeoutError, ParseException):
            html, _ = await fetch_public_page(
                self.session,
                f"{page_url}&l=schinese",
                (self.COMMUNITY_HOST,),
                headers=self._community_headers(),
            )
            author, html_desc, extra_images, comments, comment_count, raw_comment_rows = (
                self._parse_detail_html(html)
            )
            if html_desc:
                description = html_desc

        limit = self.cfg.collection.max_comments
        if limit > 0 and creator_id.isdigit():
            thread_id = f"{creator_id}:{pubfile_id}"
            need_ajax = not comments or (
                len(comments) < limit
                and (comment_count is None or raw_comment_rows < comment_count)
            )
            if need_ajax:
                ajax_comments, ajax_total, ajax_thread = await self._initial_comments(
                    "publishedfile", thread_id
                )
                if ajax_comments or ajax_total is not None:
                    comments = ajax_comments
                    comment_count = ajax_total
                    comment_thread = ajax_thread
                elif comments:
                    comment_thread = (
                        CommentThread(
                            "publishedfile",
                            thread_id,
                            state="more",
                            next_position=raw_comment_rows,
                        )
                        if comment_count is not None and raw_comment_rows < comment_count
                        else CommentThread("publishedfile", thread_id, state="end")
                    )
            else:
                comment_thread = (
                    CommentThread(
                        "publishedfile",
                        thread_id,
                        state="more",
                        next_position=raw_comment_rows,
                    )
                    if comment_count is not None and raw_comment_rows < comment_count
                    else CommentThread("publishedfile", thread_id, state="end")
                )

        contents: list[Content] = []
        meta_parts = [
            _build_summary(tags, file_size),
            f"订阅 {subscriptions:,}" if subscriptions > 0 else "",
        ]
        meta_line = " · ".join(filter(None, meta_parts))
        text_blocks = [block for block in (meta_line, description) if block]
        if text_blocks:
            contents.append(TextContent("\n\n".join(text_blocks)))

        dl_contents, dl_note = await self._maybe_download_source(
            pubfile_id=pubfile_id,
            title=title,
            tags=tags,
            file_size=file_size,
            hcontent_file=hcontent_file,
            direct_file_url=direct_file_url,
            filename=filename,
            cover_source=cover.source if cover is not None else None,
        )
        has_video_with_cover = cover is not None and any(
            isinstance(item, VideoContent) and item.cover is cover.source
            for item in dl_contents
        )

        seen_imgs: set[str] = set()
        if cover is not None and preview_url:
            seen_imgs.add(preview_url)
            if not has_video_with_cover:
                contents.append(cover)
        for img_url in extra_images:
            if img_url not in seen_imgs and is_trusted_https_url(img_url, self.CDN_DOMAINS):
                seen_imgs.add(img_url)
                contents.append(
                    ImageContent(self.downloader.download(img_url, default_suffix=".jpg"))
                )

        contents.extend(dl_contents)
        if dl_note:
            contents.append(TextContent(dl_note))

        return Post(
            platform=self.platform,
            source_id=pubfile_id,
            url=page_url,
            title=title,
            summary=_build_summary(tags, file_size),
            cover=cover,
            author=author,
            timestamp=created,
            updated_at=updated,
            tags=tags,
            contents=contents,
            view_count=views,
            favorite_count=favorites,
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
            extra={
                "platform_metrics": {
                    "subscriptions": subscriptions,
                    "file_size": file_size,
                    "appid": self.APP_ID,
                }
            },
        )

    async def _fetch_published_file_details(self, pubfile_id: str) -> dict[str, Any]:
        url = f"https://{self.API_HOST}/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
        form = {"itemcount": "1", "publishedfileids[0]": pubfile_id}
        try:
            async with self.session.post(url, data=form, headers=self.headers) as resp:
                if resp.status != 200:
                    raise ParseException(
                        f"Steam GetPublishedFileDetails 返回 HTTP {resp.status}"
                    )
                payload = await resp.json(content_type=None)
        except (ClientError, TimeoutError, ValueError) as exc:
            raise ParseException(f"无法获取创意工坊作品详情: {exc}") from exc
        items = ((payload or {}).get("response") or {}).get("publishedfiledetails") or []
        if not items or not isinstance(items[0], dict):
            raise ContentUnavailableError("Steam 未返回该创意工坊作品的详情")
        return items[0]

    def _extract_comments_from_soup(
        self, soup: BeautifulSoup, *, limit: int | None = None
    ) -> tuple[list[Comment], int]:
        rows = soup.select(".commentthread_comment")
        selected = rows[:limit] if limit is not None else rows
        comments: list[Comment] = []
        for row in selected:
            text_el = row.select_one(".commentthread_comment_text")
            text = text_el.get_text(" ", strip=True) if text_el else ""
            if not text:
                continue
            author_el = row.select_one(".commentthread_author_link")
            c_author = author_el.get_text(strip=True) if author_el else "Steam 用户"
            avatar_el = row.select_one(".commentthread_comment_avatar img[src]")
            c_avatar_url = str(avatar_el["src"]) if avatar_el else ""
            c_avatar = (
                self.downloader.download(c_avatar_url, default_suffix=".jpg")
                if c_avatar_url and is_trusted_https_url(c_avatar_url, self.CDN_DOMAINS)
                else None
            )
            ts_el = row.select_one(".commentthread_comment_timestamp[data-timestamp]")
            ts = parse_comment_count(ts_el.get("data-timestamp")) if ts_el else None
            raw_id = str(row.get("id") or "").removeprefix("comment_")
            comments.append(
                Comment(
                    source_id=parse_comment_id(raw_id),
                    author=c_author,
                    avatar=c_avatar,
                    contents=(TextContent(text),),
                    timestamp=ts,
                )
            )
        return comments, len(selected)

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Load one page of Steam Workshop public comments by offset."""
        if thread.kind != "publishedfile" or ":" not in thread.source_id:
            raise ParseException("Invalid Steam Workshop comment thread")
        owner, pubfile_id = thread.source_id.split(":", 1)
        if not owner.isdigit() or not pubfile_id.isdigit():
            raise ParseException("Invalid Steam Workshop comment resource ID")
        offset = 0 if position is None else position
        if type(offset) is not int or offset < 0:
            raise ParseException("Invalid Steam Workshop comment offset")

        page_size = min(max(1, self.cfg.collection.max_comments), 50)
        url = (
            f"https://{self.COMMUNITY_HOST}/comment/PublishedFile_Public/render/"
            f"{owner}/{pubfile_id}/"
        )
        form = {"start": str(offset), "count": str(page_size), "feature2": "-1"}
        try:
            async with self.session.post(
                url, data=form, headers=self._community_headers()
            ) as resp:
                if resp.status != 200:
                    raise ParseException(f"Steam 评论接口返回 HTTP {resp.status}")
                payload = await resp.json(content_type=None)
        except (ClientError, TimeoutError, ValueError) as exc:
            raise ParseException(f"Steam 评论请求失败: {exc}") from exc

        if not isinstance(payload, dict) or not payload.get("success"):
            raise ParseException("Steam 评论接口返回无效数据")
        total = parse_comment_count(payload.get("total_count"))
        soup = BeautifulSoup(str(payload.get("comments_html") or ""), "html.parser")
        comments, raw_count = self._extract_comments_from_soup(soup)
        next_offset = offset + raw_count
        next_position = (
            next_offset
            if raw_count > 0 and total is not None and next_offset < total
            else None
        )
        return Page(tuple(comments), next_position=next_position, total=total)

    def _parse_detail_html(
        self, html: str
    ) -> tuple[Author | None, str, list[str], list[Comment], int | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        author: Author | None = None
        creator = soup.select_one(".creatorsBlock .friendBlock")
        if creator is not None:
            content_el = creator.select_one(".friendBlockContent")
            name = ""
            if content_el is not None:
                for node in content_el.children:
                    if isinstance(node, str) and node.strip():
                        name = node.strip()
                        break
            link = creator.select_one("a.friendBlockLinkOverlay[href]")
            profile_url = str(link["href"]) if link else None
            avatar_el = creator.select_one(".playerAvatar img[src]")
            avatar_url = str(avatar_el["src"]) if avatar_el else ""
            avatar = (
                self.downloader.download(avatar_url, default_suffix=".jpg")
                if avatar_url and is_trusted_https_url(avatar_url, self.CDN_DOMAINS)
                else None
            )
            if name:
                author = Author(name, avatar=avatar, profile_url=profile_url)

        desc_el = soup.select_one("#highlightContent")
        description = desc_el.get_text("\n", strip=True) if desc_el is not None else ""

        extra_images: list[str] = []
        for img in soup.select(".highlight_strip_screenshot img[src]"):
            src = str(img.get("src") or "").strip()
            if src:
                base = src.split("?", 1)[0]
                if base and base not in extra_images:
                    extra_images.append(base)

        comments: list[Comment] = []
        comment_count: int | None = None
        raw_rows = 0
        if self.cfg.collection.max_comments > 0:
            total_el = soup.select_one('span[id$="_totalcount"]')
            if total_el is not None:
                comment_count = parse_comment_count(total_el.get_text(strip=True))
            comments, raw_rows = self._extract_comments_from_soup(soup)
            if comment_count is None and comments:
                comment_count = len(comments)
        return author, description, extra_images, comments, comment_count, raw_rows

    async def _ensure_item_downloaded(
        self,
        *,
        pubfile_id: str,
        hcontent_file: str,
        direct_file_url: str,
        filename: str,
        max_bytes: int,
        can_use_direct: bool,
        account_name: str,
        refresh_token: str,
    ) -> Path:
        cache_root = self.cfg.temp_dir / "wallpaper"
        cache_key = (
            f"{pubfile_id}_{hcontent_file}"
            if hcontent_file.isdigit() and int(hcontent_file) > 0
            else pubfile_id
        )
        out_dir = cache_root / cache_key
        marker = out_dir / CACHE_COMPLETE_MARKER
        if len(self._item_locks) > 128:
            for k in [k for k, lk in self._item_locks.items() if not lk.locked()][:64]:
                self._item_locks.pop(k, None)
        item_lock = self._item_locks.setdefault(cache_key, asyncio.Lock())
        async with item_lock:
            if marker.is_file():
                with suppress(OSError):
                    marker.touch()
                return out_dir
            async with self._download_sem:
                cache_root.mkdir(parents=True, exist_ok=True)
                staging_dir = cache_root / f".tmp-{cache_key}-{uuid4().hex[:8]}"
                try:
                    if can_use_direct:
                        await download_direct_file(
                            self.session,
                            url=direct_file_url,
                            out_dir=staging_dir,
                            filename=filename or f"{pubfile_id}.bin",
                            max_bytes=max_bytes,
                            proxy=self.proxy,
                        )
                    else:
                        async with SteamWorkshopCMClient(
                            account_name=account_name,
                            refresh_token=refresh_token,
                            proxy=self.proxy,
                            timeout=float(self.cfg.network.download_timeout),
                            depot_key_cache=self._depot_keys,
                        ) as cm:
                            await cm.download_workshop_manifest(
                                app_id=self.APP_ID,
                                depot_id=self.APP_ID,
                                manifest_id=int(hcontent_file),
                                out_dir=staging_dir,
                                max_bytes=max_bytes,
                            )
                    (staging_dir / CACHE_COMPLETE_MARKER).write_text(
                        "ok", encoding="utf-8"
                    )
                    if out_dir.exists():
                        shutil.rmtree(out_dir, ignore_errors=True)
                    staging_dir.rename(out_dir)
                except Exception:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    raise
            await asyncio.to_thread(_prune_wallpaper_cache, cache_root, keep=out_dir)
            return out_dir

    async def _load_video_path(
        self,
        *,
        pubfile_id: str,
        hcontent_file: str,
        direct_file_url: str,
        filename: str,
        max_bytes: int,
        can_use_direct: bool,
        account_name: str,
        refresh_token: str,
    ) -> Path:
        try:
            out_dir = await self._ensure_item_downloaded(
                pubfile_id=pubfile_id,
                hcontent_file=hcontent_file,
                direct_file_url=direct_file_url,
                filename=filename,
                max_bytes=max_bytes,
                can_use_direct=can_use_direct,
                account_name=account_name,
                refresh_token=refresh_token,
            )
            assets = await asyncio.to_thread(
                collect_wallpaper_assets, out_dir, unpack_scene=False
            )
        except SteamDownloadError as exc:
            logger.warning("[wallpaper] Lazy video download failed for %s: %s", pubfile_id, exc)
            raise DownloadException(str(exc)) from exc
        except Exception as exc:
            logger.warning(
                "[wallpaper] Unexpected lazy video error for %s (%s)",
                pubfile_id,
                type(exc).__name__,
            )
            raise DownloadException("壁纸视频下载失败") from exc
        if not assets.videos:
            raise DownloadException("下载目录中未找到可播放的视频文件")
        return assets.videos[0]

    async def _maybe_download_source(
        self,
        *,
        pubfile_id: str,
        title: str,
        tags: tuple[str, ...],
        file_size: int,
        hcontent_file: str,
        direct_file_url: str,
        filename: str,
        cover_source: MediaSource | None,
    ) -> tuple[list[Content], str]:
        item_cfg = self._item_cfg()
        if item_cfg is None or not bool(getattr(item_cfg, "download_source", False)):
            return [], ""
        account_name, refresh_token = resolve_steam_credentials(self.cfg)
        can_use_direct = bool(
            direct_file_url and is_trusted_https_url(direct_file_url, self.CDN_DOMAINS)
        )
        if not can_use_direct and not refresh_token:
            return [], ""

        max_bytes = int(self.cfg.max_size)
        if file_size > max_bytes > 0:
            return [], (
                f"壁纸体积 {_format_size(file_size)} 超过当前上限 "
                f"{_format_size(max_bytes)}，已跳过本体下载并仅展示预览。"
            )
        if not can_use_direct and (
            not hcontent_file.isdigit() or int(hcontent_file) <= 0
        ):
            return [], "该工坊作品未提供可下载的清单 ID，仅展示预览。"

        is_video_tagged = any(t.lower() == "video" for t in tags) or Path(
            filename
        ).suffix.lower() in {".mp4", ".webm", ".mov", ".mkv"}
        if is_video_tagged:
            loader = partial(
                self._load_video_path,
                pubfile_id=pubfile_id,
                hcontent_file=hcontent_file,
                direct_file_url=direct_file_url,
                filename=filename,
                max_bytes=max_bytes,
                can_use_direct=can_use_direct,
                account_name=account_name,
                refresh_token=refresh_token,
            )
            suggested = Path(filename).name if filename else f"{title or pubfile_id}.mp4"
            return [
                VideoContent(
                    MediaSource(loader, filename=suggested),
                    cover=cover_source,
                    title=title,
                )
            ], ""

        unpack_scene = bool(getattr(item_cfg, "unpack_scene", True))
        try:
            out_dir = await self._ensure_item_downloaded(
                pubfile_id=pubfile_id,
                hcontent_file=hcontent_file,
                direct_file_url=direct_file_url,
                filename=filename,
                max_bytes=max_bytes,
                can_use_direct=can_use_direct,
                account_name=account_name,
                refresh_token=refresh_token,
            )
            assets = await asyncio.to_thread(
                collect_wallpaper_assets, out_dir, unpack_scene=unpack_scene
            )
        except SteamDownloadError as exc:
            logger.warning("[wallpaper] Source download failed for %s: %s", pubfile_id, exc)
            return [], f"本体下载失败：{exc}，已保留预览。"
        except Exception as exc:
            logger.warning(
                "[wallpaper] Unexpected download error for %s (%s)",
                pubfile_id,
                type(exc).__name__,
            )
            return [], "本体下载失败，已保留预览。"

        contents: list[Content] = []
        for video_path in assets.videos:
            contents.append(
                VideoContent(
                    MediaSource.from_path(video_path, filename=video_path.name),
                    cover=cover_source,
                    title=assets.title or title,
                )
            )
        if assets.images:
            gallery_items = tuple(
                ImageContent(MediaSource.from_path(img_path, filename=img_path.name))
                for img_path in assets.images
            )
            contents.append(GalleryContent(gallery_items))
        for audio_path in assets.audios:
            contents.append(
                AudioContent(
                    MediaSource.from_path(audio_path, filename=audio_path.name),
                    title=audio_path.stem,
                )
            )

        note_parts: list[str] = []
        if assets.skipped_images > 0:
            note_parts.append(
                f"已提取主纹理 {len(assets.images)} 张（另有 {assets.skipped_images} 张已省略）"
            )
        if not contents and assets.wallpaper_type == "scene" and not unpack_scene:
            note_parts.append("已下载场景源文件，未开启自动解包")
        return contents, " · ".join(note_parts)
