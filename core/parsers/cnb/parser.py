"""Expose CNB QR login and parse public Issues and Pull Requests."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html import unescape
from itertools import zip_longest
from pathlib import Path
from re import Match
from typing import Any, ClassVar
from urllib.parse import quote, urljoin

from aiohttp import ClientError
from markdown_it import MarkdownIt

from ...cache import Page, PagePosition
from ...config import PluginConfig
from ...downloaders import AiohttpDownloader
from ...exception import ContentUnavailableError, ParseException
from ...models import (
    Author,
    Comment,
    CommentThread,
    Content,
    MarkdownContent,
    MediaSource,
    Platform,
    Post,
    TextContent,
)
from ...utils.article import article_contents
from ...utils.comments import parse_comment_id
from ...utils.cookie import CookieJar
from ...utils.counts import parse_count
from ...utils.url import is_trusted_https_url
from ...utils.webpage import read_page_body
from ..base import BaseParser, handle
from .login import CNBLogin, CNBLoginProvider

_ORIGIN = "https://cnb.cool"
_API_ACCEPT = "application/vnd.cnb.web+json"
_HTML_ACCEPT = "text/html,application/xhtml+xml"
_API_HEADERS = {
    "Accept": _API_ACCEPT,
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/143.0.0.0 Safari/537.36"
    ),
}
_MEDIA_HOSTS = ("cnb.cool", "cnb.cdn-go.cn")
_ACTIVITY_PAGE_SIZE = 100
_SEARCH_URL = f"{_ORIGIN}/search"
_SEARCH_ACCEPT = "application/json"
_SEARCH_PAGE_SIZE_CAP = 50
_SEARCH_SUMMARY_LENGTH = 200
_SEARCH_TAG = re.compile(r"<[^>]*>")
_REVIEW_STATES_WITHOUT_BODY = frozenset({"approved", "changes_requested"})
_MARKDOWN = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
_NPC_AVATAR_PATH = Path(__file__).with_name("npc_avatar.png")


def _clean_search_text(value: object) -> str:
    """Clean titles and highlighted snippets returned by CNB search."""
    if not isinstance(value, str):
        return ""
    if "<" in value:
        value = _SEARCH_TAG.sub("", value)
    return " ".join(unescape(value).split())


class CNBParser(BaseParser):
    """Provide CNB website QR login and parse Issues and Pull Requests."""

    platform: ClassVar[Platform] = Platform("cnb", "CNB")
    _REPO_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
    _REPO_PATTERN = rf"(?:{_REPO_SEGMENT}/){{1,19}}{_REPO_SEGMENT}"
    REPOSITORY_PATTERN = (
        r"\A\s*(?<![\w.@/-])https?://cnb\.cool/"
        rf"(?P<repo>{_REPO_PATTERN})"
        r"/?(?:[?#][^\s<>]*)?\s*\Z"
    )
    ITEM_PATTERN = (
        r"\A\s*(?<![\w.@/-])https?://cnb\.cool/"
        rf"(?P<repo>{_REPO_PATTERN})/-/(?P<kind>issues|pulls)/"
        r"(?P<number>[1-9][0-9]{0,18})"
        r"(?:/(?:files|commits|changes|checks))?/?(?:[?#][^\s<>]*)?\s*\Z"
    )

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        login = CNBLogin(config, CNBLoginProvider)
        self.login_flow = login.run
        self.check_login = login.check
        self.cookies = CookieJar(config, config.parser.cnb, "cnb.cool")
        self.downloader = AiohttpDownloader(
            config, proxy=self.proxy, trusted_hosts=_MEDIA_HOSTS
        )
        self._resources.push_async_callback(self.downloader.close)
        self._assistant_name = ""
        self._assistant_nickname = ""

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search public CNB repositories, Issues and Pull Requests.

        Args:
            keyword: Search terms.
            page: One-based result page.
            count: Requested batch size, split across result types.

        Returns:
            Public repository, Issue and Pull Request candidates in alternating
            order.

        Raises:
            ContentUnavailableError: CNB rejects the search request as unavailable.
            ParseException: CNB returns invalid data or the request fails.
        """
        keyword = keyword.strip()
        if not keyword or count < 1:
            return []
        page = max(1, page)
        size = min((count + 2) // 3, _SEARCH_PAGE_SIZE_CAP)
        batches: list[list[Post]] = []
        failures: list[Exception] = []
        for resource, type_value in (
            ("repo", "repo"),
            ("issues", "issue"),
            ("pulls", "pull_request"),
        ):
            params = {
                "key": keyword,
                "type": type_value,
                "page": page,
                "page_size": size,
                "order_by": "",
                "scope": "public",
                "desc": "true",
            }
            try:
                posts = await self._search_resource(resource, params)
            except (ContentUnavailableError, ParseException) as exc:
                failures.append(exc)
                batches.append([])
                continue
            batches.append(posts)
        if len(failures) == len(batches):
            raise failures[0]
        return [
            post
            for pair in zip_longest(*batches)
            for post in pair
            if post is not None
        ]

    async def _search_resource(
        self, resource: str, params: dict[str, Any]
    ) -> list[Post]:
        raw = await self._request_bytes(
            _SEARCH_URL,
            label="搜索",
            accept=_SEARCH_ACCEPT,
            params=params,
            include_cookie=False,
        )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ParseException("CNB 搜索返回了无效结果") from exc
        if not isinstance(payload, dict):
            raise ParseException("CNB 搜索返回了无效结果")
        if "results" not in payload:
            raise ParseException("CNB 搜索返回了无效结果")
        rows = payload["results"]
        if rows is None:
            return []
        if not isinstance(rows, list):
            raise ParseException("CNB 搜索返回了无效结果")
        kind = {
            "repo": "repo",
            "issues": "issue",
            "pulls": "pull",
        }[resource]
        results: list[Post] = []
        seen: set[str] = set()
        for row in rows:
            post = (
                self._search_repo(row)
                if kind == "repo"
                else self._search_post(row, resource, kind)
            )
            if post is None or post.source_id is None or post.source_id in seen:
                continue
            seen.add(post.source_id)
            results.append(post)
        return results

    def _search_repo(self, row: object) -> Post | None:
        if not isinstance(row, dict):
            return None
        visibility = row.get("visibility_level")
        if (
            not isinstance(visibility, str)
            or visibility.strip().casefold() != "public"
        ):
            return None
        path = row.get("path")
        if not isinstance(path, str) or re.fullmatch(self._REPO_PATTERN, path) is None:
            return None
        url = f"{_ORIGIN}/{path}"
        if not is_trusted_https_url(url, ("cnb.cool",)):
            return None
        summary = _clean_search_text(row.get("description"))
        if len(summary) > _SEARCH_SUMMARY_LENGTH:
            summary = summary[:_SEARCH_SUMMARY_LENGTH].rstrip() + "…"
        return Post(
            platform=self.platform,
            contents=None,
            source_id=path,
            url=url,
            title=path,
            summary=summary,
            author=self._repo_author(path.split("/", 1)[0]),
            favorite_count=parse_count(row.get("star_count")),
        )

    @staticmethod
    def _repo_author(owner: str) -> Author | None:
        owner = owner.strip()
        if not owner:
            return None
        encoded = quote(owner, safe="")
        profile_url = f"{_ORIGIN}/{encoded}"
        return Author(
            owner,
            source_id=owner,
            profile_url=profile_url
            if is_trusted_https_url(profile_url, ("cnb.cool",))
            else None,
        )

    def _search_post(self, row: object, resource: str, kind: str) -> Post | None:
        if not isinstance(row, dict):
            return None
        visibility = row.get("repo_visibility_level")
        if (
            not isinstance(visibility, str)
            or visibility.strip().casefold() != "public"
        ):
            return None
        repo = row.get("repo_slug")
        if not isinstance(repo, str) or re.fullmatch(self._REPO_PATTERN, repo) is None:
            return None
        number = row.get("number")
        if type(number) is int:
            number_text = str(number)
        elif isinstance(number, str):
            number_text = number.strip()
        else:
            return None
        if re.fullmatch(r"[1-9][0-9]{0,18}", number_text) is None:
            return None
        title = _clean_search_text(row.get("title"))
        if not title:
            return None
        url = f"{_ORIGIN}/{repo}/-/{resource}/{number_text}"
        if not is_trusted_https_url(url, ("cnb.cool",)):
            return None
        return Post(
            platform=self.platform,
            contents=None,
            source_id=f"{repo}#{kind}:{number_text}",
            url=url,
            title=title,
            summary=self._search_summary(row),
            author=self._author_from(row.get("author")),
            timestamp=self._timestamp(row.get("created_time")),
            updated_at=self._timestamp(row.get("updated_time")),
            comment_count=parse_count(row.get("comment_counts")),
        )

    @staticmethod
    def _search_summary(row: dict[str, Any]) -> str:
        highlight = row.get("highlight")
        body = highlight.get("body") if isinstance(highlight, dict) else None
        if isinstance(body, list):
            parts = [_clean_search_text(value) for value in body]
            summary = " ".join(part for part in parts if part)
        else:
            summary = _clean_search_text(body)
        if len(summary) > _SEARCH_SUMMARY_LENGTH:
            summary = summary[:_SEARCH_SUMMARY_LENGTH].rstrip() + "…"
        return summary

    @handle("cnb.cool/", REPOSITORY_PATTERN)
    @handle("cnb.cool/", ITEM_PATTERN)
    async def _parse_link(self, searched: Match[str]) -> Post:
        """Parse a CNB repository, Issue or Pull Request link.

        Args:
            searched: URL match containing the repository path and optionally
                the resource kind and item number.

        Returns:
            The parsed repository, Issue or Pull Request.

        Raises:
            ContentUnavailableError: The resource does not exist or is not visible.
            ParseException: CNB returns invalid data or the request fails.
        """
        if searched.groupdict().get("kind") is None:
            return await self._parse_repository(searched["repo"])
        repo = searched["repo"]
        resource = searched["kind"]
        number = searched["number"]
        is_issue = resource == "issues"
        kind = "issue" if is_issue else "pull"
        label = "Issue" if is_issue else "Pull Request"
        url = f"{_ORIGIN}/{repo}/-/{resource}/{number}"
        has_cookie = bool(self.cookies.get_cookie_header_for_url(url))
        if has_cookie:
            repo_visibility = await self._fetch_page_visibility(url)
            self._check_public_visibility(repo_visibility)

        payload = await self._request_json(url, label=label)
        if not isinstance(payload, dict):
            raise ParseException("CNB 返回了无效的详情数据")

        title = payload.get("title")
        item_number = payload.get("number")
        if (
            not isinstance(item_number, (str, int))
            or str(item_number) != number
            or not isinstance(title, str)
            or not title.strip()
            or (is_issue and payload.get("invisible") is True)
        ):
            raise ContentUnavailableError(f"CNB {label} 不存在或无法公开访问")

        if not has_cookie and self._context_needs_assistant(
            payload.get("author_context")
        ):
            repo_visibility = await self._fetch_page_visibility(url)
            self._check_public_visibility(repo_visibility, allow_empty=True)
        contents = self._body_contents(payload.get("body"), url, markdown=True)
        comment_count = parse_count(payload.get("comment_count"))
        if not is_issue:
            comment_count = self._sum_counts(
                payload.get("comment_count"),
                payload.get("review_count"),
                payload.get("review_comment_count"),
            )

        comments: list[Comment] = []
        thread: CommentThread | None = None
        if self.cfg.collection.max_comments > 0:
            if comment_count == 0:
                thread = CommentThread(kind, url, state="end")
            else:
                comments, _, thread = await self._initial_comments(kind, url)

        info = payload.get("state")
        if not is_issue and payload.get("is_merged") is True:
            info = "merged"
        extra = (
            {"info": info}
            if isinstance(info, str) and info.strip()
            else {}
        )
        return Post(
            platform=self.platform,
            source_id=f"{repo}#{kind}:{number}",
            url=url,
            title=title.strip(),
            author=self._author_from(
                payload.get("author"), payload.get("author_context")
            ),
            contents=contents,
            timestamp=self._timestamp(payload.get("created_at")),
            updated_at=self._timestamp(payload.get("updated_at")),
            comment_count=comment_count,
            comments=comments,
            comment_thread=thread,
            extra=extra,
        )

    async def _parse_repository(self, repo: str) -> Post:
        url = f"{_ORIGIN}/{repo}"
        has_cookie = bool(self.cookies.get_cookie_header_for_url(url))
        repo_visibility = "public"
        if has_cookie:
            repo_visibility = await self._fetch_page_visibility(url)
            self._check_public_visibility(repo_visibility)

        payload = await self._request_json(url, label="仓库")
        if not isinstance(payload, dict):
            raise ParseException("CNB 返回了无效的详情数据")
        path = payload.get("path")
        if not isinstance(path, str) or re.fullmatch(self._REPO_PATTERN, path) is None:
            raise ContentUnavailableError("CNB 仓库不存在或无法公开访问")
        raw_visibility = payload.get("visibility_level")
        if not (has_cookie and raw_visibility in (None, "")):
            visibility = (
                raw_visibility.strip().casefold()
                if isinstance(raw_visibility, str)
                else ""
            )
            self._check_public_visibility(visibility)
            if has_cookie and visibility != repo_visibility:
                raise ContentUnavailableError("无法确认 CNB 仓库可见性，已拒绝解析")

        canonical_url = f"{_ORIGIN}/{path}"
        if not is_trusted_https_url(canonical_url, ("cnb.cool",)):
            raise ContentUnavailableError("CNB 仓库不存在或无法公开访问")
        description = payload.get("description")
        description = description.strip() if isinstance(description, str) else ""
        info_parts: list[str] = []
        languages = payload.get("languages")
        language = languages.get("language") if isinstance(languages, dict) else None
        if isinstance(language, str) and language.strip():
            info_parts.append(language.strip())
        license_name = payload.get("license")
        if isinstance(license_name, str) and license_name.strip():
            info_parts.append(license_name.strip())
        forks = parse_count(payload.get("fork_count"))
        if forks is not None:
            info_parts.append(f"Fork {forks}")
        extra = {"info": " · ".join(info_parts)} if info_parts else {}
        return Post(
            platform=self.platform,
            source_id=path,
            url=canonical_url,
            title=path,
            author=self._repo_author(path.split("/", 1)[0]),
            contents=[TextContent(description)],
            timestamp=self._timestamp(payload.get("created_at")),
            updated_at=self._timestamp(
                payload.get("updated_at") or payload.get("last_updated_at")
            ),
            favorite_count=parse_count(payload.get("star_count")),
            extra=extra,
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one page of CNB Issue or Pull Request comments and reviews.

        CNB returns comments, reviews and inline review comments in the same
        paginated activity timeline as state changes. Activity pages are read
        with a fixed page size and only comment-bearing entries are returned,
        using a ``"activity_page:offset"`` cursor for continuation.

        Args:
            thread: The resource verified while parsing the Issue or PR.
            position: Opaque continuation cursor, or None for the first page.

        Returns:
            Comment-bearing activities in source order and the next cursor.

        Raises:
            ParseException: The resource, cursor or response is invalid.
        """
        match = re.fullmatch(self.ITEM_PATTERN, thread.source_id)
        if match is None:
            raise ParseException("CNB 评论链接无效")
        repo = match["repo"]
        resource = match["kind"]
        number = match["number"]
        if not (
            (thread.kind == "issue" and resource == "issues")
            or (thread.kind == "pull" and resource == "pulls")
        ):
            raise ParseException("CNB 评论类型无效")

        activity_page, offset = self._parse_comment_position(position)
        label = "Issue" if thread.kind == "issue" else "Pull Request"
        try:
            rows = await self._request_json(
                f"{_ORIGIN}/{repo}/-/{resource}/{number}/activities",
                label=label,
                params={"page": activity_page, "page_size": _ACTIVITY_PAGE_SIZE},
            )
        except ContentUnavailableError as exc:
            raise ParseException("CNB 评论不可用") from exc
        if not isinstance(rows, list):
            raise ParseException("CNB 未返回有效评论数据")

        url = f"{_ORIGIN}/{repo}/-/{resource}/{number}"
        if not self._assistant_nickname and self._rows_need_assistant(rows):
            await self._fetch_page_visibility(url)
        items: list[Comment] = []
        for activity in rows:
            if isinstance(activity, dict):
                items.extend(self._comments_from_activity(activity, url))

        if offset > len(items):
            raise ParseException("CNB 评论位置无效")
        limit = min(max(1, self.cfg.collection.max_comments), 100)
        selected = items[offset : offset + limit]
        next_offset = offset + len(selected)
        if next_offset < len(items):
            next_position: PagePosition | None = f"{activity_page}:{next_offset}"
        elif len(rows) >= _ACTIVITY_PAGE_SIZE:
            next_position = f"{activity_page + 1}:0"
        else:
            next_position = None
        return Page(tuple(selected), next_position=next_position)

    @staticmethod
    def _parse_comment_position(position: PagePosition | None) -> tuple[int, int]:
        if position is None:
            return 1, 0
        if type(position) is int:
            if position < 1:
                raise ParseException("CNB 评论位置无效")
            return position, 0
        if isinstance(position, str):
            match = re.fullmatch(r"([1-9][0-9]{0,9}):([0-9]{1,6})", position)
            if match is not None:
                return int(match[1]), int(match[2])
        raise ParseException("CNB 评论位置无效")

    def _comments_from_activity(
        self, activity: dict[str, Any], url: str
    ) -> list[Comment]:
        payload = activity.get("payload")
        if not isinstance(payload, dict):
            return []
        activity_type = activity.get("type")
        if activity_type == "commented":
            author_value, author_context = self._activity_author_context(
                payload, activity
            )
            comment = self._comment(
                body=payload.get("body"),
                author_value=author_value,
                author_context=author_context,
                timestamp_value=(
                    payload.get("created_at")
                    or activity.get("created_at")
                    or activity.get("submitted_at")
                ),
                source_id=(
                    parse_comment_id(payload.get("comment_id"))
                    or parse_comment_id(activity.get("id"))
                ),
                url=url,
            )
            return [comment] if comment is not None else []
        if activity_type == "reviewed":
            return self._review_comments(payload, activity, url)
        return []

    def _review_comments(
        self,
        payload: dict[str, Any],
        activity: dict[str, Any],
        url: str,
    ) -> list[Comment]:
        state = payload.get("state")
        state_text = state.strip() if isinstance(state, str) else ""
        body = payload.get("body")
        has_body = isinstance(body, str) and bool(body.strip())
        review_id = parse_comment_id(payload.get("review_id")) or parse_comment_id(
            activity.get("id")
        )
        if review_id is None:
            return []

        comments: list[Comment] = []
        if has_body or state_text in _REVIEW_STATES_WITHOUT_BODY:
            prefix = (
                f"审查：{state_text}"
                if state_text and state_text != "commented"
                else ""
            )
            author_value, author_context = self._activity_author_context(
                payload, activity
            )
            comment = self._comment(
                body=body,
                author_value=author_value,
                author_context=author_context,
                timestamp_value=(
                    payload.get("created_at")
                    or activity.get("created_at")
                    or activity.get("submitted_at")
                ),
                source_id=f"review-{review_id}",
                url=url,
                prefix=prefix,
            )
            if comment is not None:
                comments.append(comment)

        inline_comments = payload.get("comments")
        if not isinstance(inline_comments, list):
            inline_comments = []
        for index, inline in enumerate(inline_comments):
            if not isinstance(inline, dict) or inline.get("deleted") is True:
                continue
            author = inline.get("author")
            author_context = self._first_context(inline)
            if not isinstance(author, dict) or not (
                author.get("username") or author.get("nickname")
            ):
                author, fallback_context = self._activity_author_context(
                    payload, activity
                )
                if author_context is None:
                    author_context = fallback_context
            comment = self._comment(
                body=inline.get("body"),
                author_value=author,
                author_context=author_context,
                timestamp_value=(
                    inline.get("created_at")
                    or payload.get("created_at")
                    or activity.get("created_at")
                    or activity.get("submitted_at")
                ),
                source_id=f"review-{review_id}-inline-{index}",
                url=url,
                prefix=self._inline_review_location(inline),
            )
            if comment is not None:
                comments.append(comment)
        return comments

    @staticmethod
    def _first_context(source: dict[str, Any]) -> dict[str, Any] | None:
        for key in (
            "author_user_context",
            "author_meta",
            "actor_user_context",
            "actor_meta",
        ):
            context = source.get(key)
            if isinstance(context, dict) and context:
                return context
        return None

    @classmethod
    def _activity_author_context(
        cls, payload: dict[str, Any], activity: dict[str, Any]
    ) -> tuple[object, dict[str, Any] | None]:
        author = payload.get("author")
        if not (
            isinstance(author, dict)
            and (author.get("username") or author.get("nickname"))
        ):
            author = activity.get("actor")
        context = cls._first_context(payload)
        if context is None:
            context = cls._first_context(activity)
        return author, context

    @staticmethod
    def _context_needs_assistant(context: object) -> bool:
        if not isinstance(context, dict):
            return False
        npc_name = context.get("npc.name")
        channel = context.get("channel")
        return bool(
            isinstance(npc_name, str)
            and npc_name.strip()
            and isinstance(channel, str)
            and channel.strip().casefold().startswith("codebuddy")
        )

    @classmethod
    def _rows_need_assistant(cls, rows: list[Any]) -> bool:
        stack: list[object] = list(rows)
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                if cls._context_needs_assistant(value):
                    return True
                stack.extend(
                    item
                    for item in value.values()
                    if isinstance(item, (dict, list))
                )
            elif isinstance(value, list):
                stack.extend(
                    item for item in value if isinstance(item, (dict, list))
                )
        return False

    @staticmethod
    def _inline_review_location(inline: dict[str, Any]) -> str:
        path = inline.get("path")
        if not isinstance(path, str) or not path.strip():
            return ""
        line = parse_count(inline.get("start_line")) or parse_count(
            inline.get("end_line")
        )
        path = path.strip()
        return f"{path}:{line}" if line else path

    def _comment(
        self,
        *,
        body: object,
        author_value: object,
        timestamp_value: object,
        source_id: str | None,
        url: str,
        author_context: dict[str, Any] | None = None,
        prefix: str = "",
    ) -> Comment | None:
        contents = self._body_contents(body, url, markdown=False)
        if prefix:
            contents = [
                TextContent(f"{prefix}\n" if contents else prefix),
                *contents,
            ]
        elif not contents:
            return None
        author = self._author_from(author_value, author_context)
        return Comment(
            author=author.name if author else "",
            avatar=author.avatar if author else None,
            contents=tuple(contents),
            source_id=source_id,
            timestamp=self._timestamp(timestamp_value),
        )

    def _body_contents(
        self, body: object, url: str, *, markdown: bool
    ) -> list[Content]:
        text = body if isinstance(body, str) else ""
        if not text.strip():
            return [MarkdownContent("")] if markdown else []
        contents = article_contents(
            _MARKDOWN.render(text),
            url,
            _MEDIA_HOSTS,
            self.downloader,
            markdown=markdown,
            preserve_links=markdown,
        )
        if markdown and not contents:
            return [MarkdownContent("")]
        return contents

    def _author_from(
        self, user: object, context: object = None
    ) -> Author | None:
        npc_author = self._npc_author_from(context)
        if npc_author is not None:
            return npc_author
        if not isinstance(user, dict):
            return None
        username = user.get("username")
        nickname = user.get("nickname")
        username = username.strip() if isinstance(username, str) else ""
        nickname = nickname.strip() if isinstance(nickname, str) else ""
        if not username and not nickname:
            return None
        if not username:
            return Author(nickname)
        encoded = quote(username, safe="")
        profile_url = f"{_ORIGIN}/{encoded}"
        avatar_url = f"{_ORIGIN}/users/{encoded}/avatar/s"
        return Author(
            nickname or username,
            avatar=self.downloader.download(avatar_url, default_suffix=".jpg")
            if is_trusted_https_url(avatar_url, ("cnb.cool",))
            else None,
            source_id=username,
            profile_url=profile_url
            if is_trusted_https_url(profile_url, ("cnb.cool",))
            else None,
        )

    def _npc_author_from(self, context: object) -> Author | None:
        if not isinstance(context, dict):
            return None
        npc_name = context.get("npc.name")
        if not isinstance(npc_name, str) or not (npc_name := npc_name.strip()):
            return None
        channel = context.get("channel")
        channel = channel.strip() if isinstance(channel, str) else ""
        display_name = npc_name
        if self._assistant_nickname and (
            channel.casefold().startswith("codebuddy")
            or (
                self._assistant_name
                and npc_name.casefold() == self._assistant_name.casefold()
            )
        ):
            display_name = self._assistant_nickname
        if not display_name.casefold().endswith(" npc"):
            display_name = f"{display_name} NPC"

        avatar_url, suffix = self._npc_avatar_url(context, channel)
        avatar = None
        if avatar_url and is_trusted_https_url(avatar_url, ("cnb.cool",)):
            avatar = self.downloader.download(avatar_url, default_suffix=suffix)
        if avatar is None:
            # CNB 网页对未配置头像的 OCI NPC 也只展示通用 NPC 图标。
            avatar = MediaSource.from_path(_NPC_AVATAR_PATH)
        return Author(display_name, avatar=avatar, source_id=npc_name)

    @staticmethod
    def _npc_avatar_url(
        context: dict[str, Any], channel: str
    ) -> tuple[str, str]:
        avatar_path = context.get("npc.avatar")
        slug = context.get("npc.slug")
        sha = context.get("npc.sha")
        if (
            isinstance(avatar_path, str)
            and avatar_path.strip()
            and isinstance(slug, str)
            and slug.strip()
            and isinstance(sha, str)
            and sha.strip()
        ):
            path = avatar_path.strip()
            while path.startswith("./"):
                path = path[2:]
            path = path.lstrip("/")
            segments = [part for part in path.split("/") if part]
            slug_segments = [part for part in slug.strip().split("/") if part]
            if (
                segments
                and ".." not in segments
                and ".." not in slug_segments
                and not any(char in path for char in "?#")
            ):
                encoded_path = quote(path, safe="/")
                encoded_slug = quote("/".join(slug_segments), safe="/")
                encoded_sha = quote(sha.strip(), safe="")
                suffix = (
                    "." + segments[-1].rsplit(".", 1)[1].lower()
                    if "." in segments[-1]
                    else ".png"
                )
                return (
                    f"{_ORIGIN}/{encoded_slug}/-/git/raw/{encoded_sha}/"
                    f"{encoded_path}?max_in_byte=10485760",
                    suffix,
                )
        if channel and channel.casefold() != "oci":
            return (
                f"{_ORIGIN}/ai/{quote(channel, safe='')}/avatar",
                ".png",
            )
        return "", ".png"

    @staticmethod
    def _sum_counts(*values: object) -> int | None:
        counts = [
            count
            for value in values
            if (count := parse_count(value)) is not None
        ]
        return sum(counts) if counts else None

    @staticmethod
    def _timestamp(value: object) -> int | None:
        if type(value) is int:
            return value if value > 0 else None
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.strip())
        except (ValueError, OverflowError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        try:
            return int(parsed.timestamp())
        except (OverflowError, OSError, ValueError):
            return None

    @staticmethod
    def _check_public_visibility(visibility: str, *, allow_empty: bool = False) -> None:
        if allow_empty and not visibility:
            return
        if visibility == "secret":
            raise ContentUnavailableError("密钥仓库不允许解析")
        if visibility in ("private", "internal"):
            raise ContentUnavailableError("私有仓库不允许解析")
        if visibility != "public":
            raise ContentUnavailableError("无法确认 CNB 仓库可见性，已拒绝解析")

    async def _fetch_page_visibility(self, url: str) -> str:
        try:
            raw = await self._request_bytes(url, label="页面", accept=_HTML_ACCEPT)
        except (ContentUnavailableError, ParseException):
            return ""
        assistant_name, assistant_nickname, visibility = self._extract_page_metadata(
            raw.decode("utf-8", errors="replace")
        )
        if assistant_name:
            self._assistant_name = assistant_name
        if assistant_nickname:
            self._assistant_nickname = assistant_nickname
        return visibility

    @classmethod
    def _extract_page_metadata(cls, text: str) -> tuple[str, str, str]:
        match = re.search(
            r'<script[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
            text,
            re.S | re.I,
        )
        if match is None:
            return "", "", ""
        try:
            data = json.loads(match.group(1))
        except (TypeError, ValueError):
            return "", "", ""
        assistant_name = ""
        assistant_nickname = ""
        visibility = ""
        stack: list[object] = [data]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                for key, item in value.items():
                    if key == "slugVisibility" and not visibility:
                        if isinstance(item, str):
                            visibility = item.strip().casefold()
                    elif key == "codeAssistantShowInfo" and isinstance(item, dict):
                        if not assistant_name and isinstance(item.get("name"), str):
                            assistant_name = item["name"].strip()
                        if not assistant_nickname and isinstance(
                            item.get("nickname"), str
                        ):
                            assistant_nickname = " ".join(
                                item["nickname"].split()
                            )
                    elif isinstance(item, (dict, list)):
                        stack.append(item)
            elif isinstance(value, list):
                stack.extend(
                    item for item in value if isinstance(item, (dict, list))
                )
        return assistant_name, assistant_nickname, visibility

    async def _request_json(
        self,
        url: str,
        *,
        label: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        raw = await self._request_bytes(
            url,
            label=label,
            accept=_API_ACCEPT,
            params=params,
        )
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ParseException("CNB 返回了无效的详情数据") from exc

    async def _request_bytes(
        self,
        url: str,
        *,
        label: str,
        accept: str,
        params: dict[str, Any] | None = None,
        include_cookie: bool = True,
    ) -> bytes:
        for _ in range(6):
            if not is_trusted_https_url(url, ("cnb.cool",)):
                raise ContentUnavailableError("CNB 请求跳转到不受支持的地址")
            headers = dict(_API_HEADERS)
            headers["Accept"] = accept
            if include_cookie and (
                cookie := self.cookies.get_cookie_header_for_url(url)
            ):
                headers["Cookie"] = cookie
            try:
                async with self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    allow_redirects=False,
                ) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("Location")
                        if not isinstance(location, str) or not location:
                            raise ContentUnavailableError("CNB 未返回跳转地址")
                        url = urljoin(url, location)
                        params = None
                        continue
                    if response.status in {401, 403, 404, 410}:
                        raise ContentUnavailableError(
                            f"CNB {label} 不存在或无法公开访问"
                        )
                    if response.status != 200:
                        raise ParseException(
                            f"CNB {label} 请求失败（HTTP {response.status}）"
                        )
                    raw = await read_page_body(response)
            except ContentUnavailableError:
                raise
            except (ClientError, TimeoutError) as exc:
                raise ParseException(f"CNB {label} 请求失败") from exc
            return bytes(raw)
        raise ParseException("CNB 请求跳转次数过多")
