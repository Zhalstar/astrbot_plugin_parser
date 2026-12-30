"""Parse public V2EX topics and their replies."""

import json
from datetime import UTC, datetime
from html import unescape
from re import Match, compile, fullmatch
from typing import ClassVar
from urllib.parse import urlencode

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import (
    Author,
    Comment,
    CommentThread,
    MediaSource,
    Platform,
    Post,
    TextContent,
)
from ..utils.article import article_contents
from ..utils.comments import comment_media_url, parse_comment_id
from ..utils.counts import parse_count
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle

_MEDIA_DOMAINS = ("v2ex.co", "v2ex.com", "imgur.com")
_FLOOR_REFERENCE = compile(
    r"^\s*@(?P<name>[a-zA-Z0-9_-]+)\s+#(?P<floor>[1-9][0-9]{0,8})(?a:\b)"
)


def _clean_text(value: object) -> str:
    """清理 SoV2EX 返回的标题和正文文本。

    Args:
        value: 接口返回的原始字段。

    Returns:
        去除 HTML 实体并折叠空白后的文本。
    """
    if not isinstance(value, str):
        return ""
    return " ".join(unescape(value).split())


def _parse_timestamp(value: object) -> int | None:
    """把 SoV2EX 的 ISO 时间转换为 Unix 时间戳。

    Args:
        value: 接口返回的创建时间。

    Returns:
        以秒为单位的时间戳；无法解析时返回 None。
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return parse_count(value)
    if not isinstance(value, str) or not (text := value.strip()):
        return None
    try:
        created = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        return int(created.timestamp())
    except (ValueError, OverflowError, OSError):
        return parse_count(text)


class V2EXParser(BaseParser):
    """Read publicly visible topics and replies through the legacy V2EX API."""

    platform: ClassVar[Platform] = Platform("v2ex", "V2EX")
    SEARCH_URL = "https://www.sov2ex.com/api/search"
    MAX_PAGE_SIZE = 50
    MAX_SUMMARY_LENGTH = 200

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    @property
    def session(self) -> ClientSession:
        """复用解析会话，不保存响应 Cookie。"""
        if self._session is None or self._session.closed:
            self._session = ClientSession(
                proxy=self.proxy,
                timeout=ClientTimeout(total=self.cfg.network.common_timeout),
                cookie_jar=DummyCookieJar(),
            )
        return self._session

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """搜索 V2EX 公开主题。

        Args:
            keyword: 搜索关键词。
            page: 从 1 开始的页码。
            count: 期望返回的条数；接口每页最多返回 50 条。

        Returns:
            按 SoV2EX 返回顺序排列的公开主题候选。

        Raises:
            ContentUnavailableError: 搜索请求失败或响应无效。
        """
        keyword = keyword.strip()
        if not keyword or count <= 0:
            return []
        page = max(page, 1)
        size = min(count, self.MAX_PAGE_SIZE)
        query = urlencode(
            {
                "q": keyword,
                "from": (page - 1) * size,
                "size": size,
            }
        )
        try:
            raw, _ = await fetch_public_page(
                self.session,
                f"{self.SEARCH_URL}?{query}",
                ("sov2ex.com",),
                headers={"Accept": "application/json"},
            )
        except (ClientError, TimeoutError, ParseException) as exc:
            raise ContentUnavailableError("V2EX 搜索暂不可用") from exc
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ContentUnavailableError("V2EX 搜索数据无效") from exc
        if not isinstance(payload, dict) or not isinstance(
            hits := payload.get("hits"), list
        ):
            raise ContentUnavailableError("V2EX 搜索数据无效")

        results: dict[str, Post] = {}
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            source = hit.get("_source")
            if not isinstance(source, dict):
                continue
            thread_id = source.get("id")
            if thread_id in (None, ""):
                thread_id = hit.get("_id")
            if isinstance(thread_id, bool) or not isinstance(thread_id, (int, str)):
                continue
            thread_id = str(thread_id).strip()
            if thread_id in results or not fullmatch(r"[1-9]\d{0,18}", thread_id):
                continue
            title = _clean_text(source.get("title"))
            if not title:
                continue
            summary = _clean_text(source.get("content"))
            if summary == title:
                summary = ""
            elif len(summary) > self.MAX_SUMMARY_LENGTH:
                summary = summary[: self.MAX_SUMMARY_LENGTH].rstrip() + "…"
            author = source.get("member")
            results[thread_id] = Post(
                platform=self.platform,
                contents=None,
                source_id=thread_id,
                title=title,
                url=f"https://www.v2ex.com/t/{thread_id}",
                author=Author(author.strip())
                if isinstance(author, str) and author.strip()
                else None,
                summary=summary,
                timestamp=_parse_timestamp(source.get("created")),
                comment_count=parse_count(source.get("replies")),
            )
        return list(results.values())

    @handle(
        "v2ex.com/t/",
        r"(?<![\w.@/-])https?://(?:www\.)?v2ex\.com/t/([1-9]\d{0,18})/?"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_topic(self, searched: Match[str]) -> Post:
        """Fetch the topic and preserve the order of its text and images.

        Args:
            searched: The matched V2EX topic URL.

        Returns:
            The topic post, its metadata, and available replies.
        """
        topic_id = searched[1]
        url = f"https://www.v2ex.com/t/{topic_id}"
        raw, _ = await fetch_public_page(
            self.session,
            f"https://www.v2ex.com/api/topics/show.json?id={topic_id}",
            ("v2ex.com",),
        )
        payload = json.loads(raw)
        topic = payload[0] if isinstance(payload, list) and payload else {}
        if str(topic.get("id")) != topic_id or not (title := topic.get("title")):
            raise ContentUnavailableError("V2EX 主题不存在或无法公开访问")
        contents = []
        if isinstance(body := topic.get("content_rendered"), str) and body.strip():
            contents = article_contents(
                body,
                url,
                _MEDIA_DOMAINS,
                self.downloader,
                markdown=True,
                preserve_links=True,
            )
        if (
            not contents
            and isinstance(text := topic.get("content"), str)
            and text.strip()
        ):
            contents = [TextContent(text)]
        author = None
        match topic.get("member"):
            case {"username": str(username)} as member if username.strip():
                profile_url = member.get("url")
                author = Author(
                    username.strip(),
                    avatar=self._member_avatar(member),
                    description=_clean_text(member.get("tagline"))
                    or _clean_text(member.get("bio")),
                    source_id=parse_comment_id(member.get("id")),
                    profile_url=profile_url
                    if isinstance(profile_url, str)
                    and is_trusted_https_url(profile_url, ("v2ex.com",))
                    else None,
                )
        comment_count = parse_count(topic.get("replies"))
        comments, comment_thread = [], None
        if comment_count != 0:
            comments, _, comment_thread = await self._initial_comments(
                "topic", topic_id
            )
        return Post(
            platform=self.platform,
            source_id=topic_id,
            url=url,
            title=title,
            author=author,
            timestamp=parse_count(topic.get("created")),
            updated_at=parse_count(topic.get("last_modified")),
            contents=contents,
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Fetch the reply list returned by the public V1 endpoint.

        Args:
            thread: A V2EX topic comment thread.
            position: None for the single response supported by V1.

        Returns:
            Replies in source order.

        Raises:
            ParseException: The resource, request, or response is invalid.
        """
        topic_id = thread.source_id
        if (
            thread.kind != "topic"
            or position is not None
            or not fullmatch(r"[1-9]\d{0,18}", topic_id)
        ):
            raise ParseException("Invalid V2EX comment resource")

        try:
            raw, _ = await fetch_public_page(
                self.session,
                f"https://www.v2ex.com/api/replies/show.json?topic_id={topic_id}",
                ("v2ex.com",),
                headers={"Accept": "application/json"},
            )
            rows = json.loads(raw)
        except (
            ClientError,
            TimeoutError,
            ParseException,
            ValueError,
            RecursionError,
        ) as exc:
            raise ParseException("V2EX 评论暂不可用") from exc
        if not isinstance(rows, list):
            raise ParseException("V2EX 评论数据无效")

        url = f"https://www.v2ex.com/t/{topic_id}"
        comments = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            contents = []
            if isinstance(html := row.get("content_rendered"), str) and html.strip():
                contents = article_contents(html, url, _MEDIA_DOMAINS, self.downloader)
            if (
                not contents
                and isinstance(body := row.get("content"), str)
                and body.strip()
            ):
                contents = [TextContent(body)]
            if not contents:
                continue
            member = row.get("member")
            if not isinstance(member, dict):
                member = {}
            username = member.get("username")
            reply_id, reply_name = self._reply_target(contents[0], rows, index)
            comments.append(
                Comment(
                    author=username.strip() if isinstance(username, str) else "",
                    avatar=self._member_avatar(member),
                    source_id=parse_comment_id(row.get("id")),
                    reply_id=reply_id,
                    reply_name=reply_name,
                    timestamp=parse_count(row.get("created")),
                    contents=tuple(contents),
                )
            )
        return Page(tuple(comments))

    def _member_avatar(self, member: dict) -> MediaSource | None:
        for key in ("avatar_normal", "avatar_large", "avatar_mini"):
            if url := comment_media_url(member.get(key), ("v2ex.com", "v2ex.co")):
                return self.downloader.download(url, default_suffix=".png")
        return None

    @staticmethod
    def _reply_target(
        first_part: object, rows: list, index: int
    ) -> tuple[str | None, str]:
        if not isinstance(first_part, TextContent) or not (
            reference := _FLOOR_REFERENCE.match(first_part.text)
        ):
            return None, ""
        floor = int(reference["floor"])
        if floor > index:
            return None, ""
        # Use the original API order so a skipped row does not shift later floors.
        match rows[floor - 1]:
            case {"id": reply_id, "member": {"username": str(name)}} if (
                name.casefold() == reference["name"].casefold()
                and (source_id := parse_comment_id(reply_id)) is not None
            ):
                return source_id, name
        return None, ""
