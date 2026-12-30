"""Search public GitLab.com projects and parse their issues and merge requests."""

import json
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from re import Match, fullmatch
from typing import Any, ClassVar
from urllib.parse import quote, urljoin

from aiohttp import ClientError, ClientTimeout
from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import (
    Author,
    Comment,
    CommentThread,
    Content,
    MarkdownContent,
    Platform,
    Post,
    TextContent,
)
from ..utils.article import article_contents
from ..utils.comments import parse_comment_id
from ..utils.counts import parse_count
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle

_WEB_ROOT = "https://gitlab.com"
_IMAGE_HOSTS = ("gitlab.com",)
_AVATAR_HOSTS = (*_IMAGE_HOSTS, "secure.gravatar.com")
_JSON_HEADERS = {"Accept": "application/json"}
_MARKDOWN = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])


class GitLabParser(BaseParser):
    """Read public GitLab projects, issues and merge requests."""

    platform: ClassVar[Platform] = Platform("gitlab", "GitLab")
    PROJECTS_API = f"{_WEB_ROOT}/api/v4/projects"
    SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
    PROJECT_PATTERN = (
        rf"\A\s*(?<![\w.@/-])https?://gitlab\.com/(?P<project>{SEGMENT}(?:/{SEGMENT}){{1,19}})"
        r"(?:/-/(?P<kind>issues|work_items|merge_requests)/(?P<iid>[1-9][0-9]{0,18}))?/?"
        r"(?:[?#][^\s<>]*)?\s*\Z"
    )

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(
            config, proxy=self.proxy, trusted_hosts=_IMAGE_HOSTS
        )
        self.avatar_downloader = AiohttpDownloader(
            config,
            proxy=self.proxy,
            timeout=ClientTimeout(total=config.network.common_timeout),
            trusted_hosts=_AVATAR_HOSTS,
        )
        self._resources.push_async_callback(self.downloader.close)
        self._resources.push_async_callback(self.avatar_downloader.close)

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search public GitLab.com projects through the anonymous Projects API.

        Args:
            keyword: Project search terms.
            page: One-based result page.
            count: Requested page size, capped at 100.

        Returns:
            Projects in descending order of star count.

        Raises:
            ParseException: GitLab returns an invalid search payload.
            aiohttp.ClientResponseError: The search request fails.
        """
        keyword = keyword.strip()
        count = min(count, 100)
        if not keyword or count < 1:
            return []

        async with self.session.get(
            self.PROJECTS_API,
            params={
                "search": keyword,
                "visibility": "public",
                "simple": "true",
                "order_by": "star_count",
                "sort": "desc",
                "page": max(1, page),
                "per_page": count,
            },
            headers=_JSON_HEADERS,
        ) as response:
            response.raise_for_status()
            rows = await response.json()

        if not isinstance(rows, list):
            raise ParseException("GitLab 项目搜索返回了无效结果")

        results = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            project_id, url = row.get("id"), row.get("web_url")
            if (
                not isinstance(project_id, int)
                or not isinstance(url, str)
                or not url.startswith("https://")
                or (matched := fullmatch(self.PROJECT_PATTERN, url)) is None
                or matched["iid"] is not None
            ):
                continue
            path = matched["project"]
            description = row.get("description")
            results.append(
                Post(
                    platform=self.platform,
                    contents=None,
                    source_id=str(project_id),
                    title=path,
                    url=url,
                    summary=description if isinstance(description, str) else "",
                    favorite_count=parse_count(row.get("star_count")),
                    author=Author(author)
                    if (author := path.rpartition("/")[0])
                    else None,
                )
            )
        return results

    @handle("gitlab.com/", PROJECT_PATTERN)
    async def _parse_link(self, searched: Match[str]) -> Post:
        """Verify a public project and optionally preview an item by its IID.

        Args:
            searched: The matched project, issue or merge request URL.

        Returns:
            The public project, issue or merge request preview.
        """
        path, kind, iid = searched.group("project", "kind", "iid")
        if path.split("/")[0].casefold() in {
            "admin",
            "api",
            "dashboard",
            "explore",
            "groups",
            "help",
            "oauth",
            "projects",
            "public",
            "search",
            "snippets",
            "users",
        }:
            raise ContentUnavailableError(
                "链接不是 GitLab 项目、Issue 或 Merge Request"
            )
        api = self.PROJECTS_API
        project = await self._request_detail(f"{api}/{quote(path, safe='')}")
        project_id = project.get("id")
        name = project.get("path_with_namespace")
        url = f"{_WEB_ROOT}/{name}"
        if (
            not isinstance(name, str)
            or name.casefold() != path.casefold()
            or type(project_id) is not int
            or project_id <= 0
            or project.get("visibility") != "public"
            or project.get("web_url") != url
        ):
            raise ContentUnavailableError("GitLab 项目不存在或无法公开访问")
        if iid:
            return await self._parse_item(url, project_id, kind, int(iid))
        forks = parse_count(project.get("forks_count"))
        return Post(
            platform=self.platform,
            url=url,
            title=name,
            favorite_count=parse_count(project.get("star_count")),
            contents=[TextContent(project.get("description") or "")],
            extra={"info": f"Fork {forks}"} if forks is not None else {},
        )

    async def _request_detail(self, url: str) -> dict[str, Any]:
        raw, _ = await fetch_public_page(
            self.session, url, ("gitlab.com",), headers=_JSON_HEADERS
        )
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise ParseException("GitLab 返回了无效的详情数据") from exc
        if not isinstance(payload, dict):
            raise ParseException("GitLab 返回了无效的详情数据")
        return payload

    async def _parse_item(
        self, project_url: str, project_id: int, kind: str, iid: int
    ) -> Post:
        is_merge_request = kind == "merge_requests"
        resource = "merge_requests" if is_merge_request else "issues"
        endpoint = f"{self.PROJECTS_API}/{project_id}/{resource}/{iid}"
        payload = await self._request_detail(endpoint)
        url = payload.get("web_url")
        title = payload.get("title")
        if (
            payload.get("iid") != iid
            or payload.get("project_id") != project_id
            or not isinstance(title, str)
            or not title.strip()
        ):
            raise ContentUnavailableError("GitLab 条目不存在或无法公开访问")
        if is_merge_request:
            if (
                payload.get("target_project_id", project_id) != project_id
                or payload.get("confidential")
                or url != f"{project_url}/-/merge_requests/{iid}"
            ):
                raise ContentUnavailableError(
                    "GitLab Merge Request 不存在或无法公开访问"
                )
        elif (
            payload.get("confidential") is not False
            or payload.get("issue_type", "issue" if kind == "issues" else "") != "issue"
            or url
            not in (
                f"{project_url}/-/issues/{iid}",
                f"{project_url}/-/work_items/{iid}",
            )
        ):
            raise ContentUnavailableError("GitLab Issue 不存在或无法公开访问")

        item_id = parse_count(payload.get("id"))
        contents = self._body_contents(
            payload.get("description"), None, url, project_id, markdown=True
        )
        count = parse_count(payload.get("user_notes_count"))
        comments, thread = [], None
        if self.cfg.collection.max_comments > 0 and item_id:
            source = f"{project_url}/-/{resource}/{iid}#{project_id}:{item_id}"
            if count == 0:
                thread = CommentThread(resource, source, state="end")
            else:
                comments, _, thread = await self._initial_comments(resource, source)
        if is_merge_request and item_id:
            with suppress(ClientError, TimeoutError, ParseException):
                approvals = await self._request_detail(f"{endpoint}/approvals")
                approved_by = approvals.get("approved_by")
                if approvals.get("id") == item_id and isinstance(approved_by, list):
                    required = parse_count(approvals.get("approvals_required"))
                    approval_text = (
                        f"{len(approved_by)}/{required}"
                        if required
                        else str(len(approved_by))
                    )
                    contents.append(TextContent(f"审查通过 {approval_text}"))
        return Post(
            platform=self.platform,
            url=url,
            source_id=str(item_id) if item_id else None,
            title=title,
            author=self._author(payload.get("author")),
            contents=contents,
            timestamp=self._timestamp(payload.get("created_at")),
            updated_at=self._timestamp(payload.get("updated_at")),
            like_count=parse_count(payload.get("upvotes")),
            comment_count=count,
            comments=comments,
            comment_thread=thread,
            extra={"info": payload.get("state")},
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one page from the public GitLab discussion timeline.

        Args:
            thread: The resource verified by the project and item detail APIs.
            position: The opaque cursor supplied by GitLab, if any.

        Returns:
            Comments in source order and the next cursor.

        Raises:
            ParseException: The resource, cursor or upstream response is invalid.
        """
        url, _, scope = thread.source_id.rpartition("#")
        match = fullmatch(self.PROJECT_PATTERN, url)
        ids = fullmatch(r"([1-9][0-9]*):([1-9][0-9]*)", scope)
        if (
            match is None
            or ids is None
            or thread.kind not in ("issues", "merge_requests")
            or match["kind"] != thread.kind
        ):
            raise ParseException("GitLab 评论链接无效")
        if position is not None and (not isinstance(position, str) or not position):
            raise ParseException("GitLab 评论页游标无效")
        project_id, item_id = map(int, ids.groups())
        iid = int(match["iid"])
        is_merge_request = thread.kind == "merge_requests"
        item_type = "MergeRequest" if is_merge_request else "Issue"
        params: dict[str, int | str] = {
            "notes_filter": 1,
            "per_page": min(100, max(1, self.cfg.collection.max_comments)),
        }
        if position is not None:
            params["cursor"] = position
        try:
            async with self.session.get(
                f"{_WEB_ROOT}/{match['project']}/-/{thread.kind}/{iid}/discussions.json",
                params=params,
                headers=_JSON_HEADERS,
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise ParseException(
                        f"GitLab 评论请求失败（HTTP {response.status}）"
                    )
                rows = await response.json()
                next_cursor = response.headers.get("X-Next-Page-Cursor")
        except (ClientError, TimeoutError, ValueError) as exc:
            raise ParseException("GitLab 未返回有效的评论数据") from exc
        if not isinstance(rows, list):
            raise ParseException("GitLab 未返回有效的评论数据")

        comments = []
        for discussion in rows:
            if not isinstance(discussion, dict) or not isinstance(
                notes := discussion.get("notes"), list
            ):
                continue
            replies = []
            for note in notes:
                if (
                    not isinstance(note, dict)
                    or note.get("system")
                    or note.get("internal")
                    or note.get("confidential")
                    or note.get("project_id") != project_id
                    or note.get("noteable_id") != item_id
                    or note.get("noteable_iid") != iid
                    or note.get("noteable_type") != item_type
                ):
                    continue
                contents = self._body_contents(
                    note.get("note"),
                    note.get("note_html"),
                    url,
                    project_id,
                    markdown=False,
                )
                if not contents:
                    continue
                author = self._author(note.get("author"))
                replies.append(
                    Comment(
                        author=author.name if author else "",
                        avatar=author.avatar if author else None,
                        contents=tuple(contents),
                        source_id=parse_comment_id(note.get("id")),
                        timestamp=self._timestamp(note.get("created_at")),
                    )
                )
            if not replies:
                continue
            if discussion.get("individual_note") is True:
                comments.extend(replies)
                continue

            root, *children = replies
            if is_merge_request and discussion.get("diff_discussion"):
                location = discussion.get("position")
                if isinstance(location, dict):
                    line = parse_count(location.get("new_line"))
                    if line:
                        path = location.get("new_path")
                    else:
                        path = location.get("old_path") or location.get("new_path")
                        line = parse_count(location.get("old_line"))
                    if isinstance(path, str) and path:
                        label = f"{path}:{line}" if line else path
                        resolved = discussion.get("resolved")
                        if type(resolved) is bool:
                            label += " · 已解决" if resolved else " · 未解决"
                        root = replace(
                            root, contents=(TextContent(label + "\n"), *root.contents)
                        )
            comments.append(
                replace(
                    root,
                    replies=tuple(
                        replace(reply, reply_id=root.source_id, reply_name=root.author)
                        for reply in children
                    ),
                )
            )
        return Page(tuple(comments), next_position=next_cursor or None)

    def _body_contents(
        self, value: object, html: object, url: str, project_id: int, *, markdown: bool
    ) -> list[Content]:
        text = value if isinstance(value, str) else ""
        soup = BeautifulSoup(
            html if isinstance(html, str) and html.strip() else _MARKDOWN.render(text),
            "html.parser",
        )
        rewrote_link = False
        for node in soup.select("a[href], img"):
            for attr in (
                ("href",) if node.name == "a" else ("src", "data-src", "data-original")
            ):
                value = node.get(attr)
                if isinstance(value, str):
                    relative = value.removeprefix("./").removeprefix("/")
                    if fullmatch(r"uploads/[0-9a-f]{32}/.+", relative):
                        node[attr] = f"{_WEB_ROOT}/-/project/{project_id}/{relative}"
                        rewrote_link = True
                    elif (
                        markdown
                        and attr == "href"
                        and (
                            value.startswith("#")
                            or (value.startswith("/") and not value.startswith("//"))
                        )
                    ):
                        node[attr] = urljoin(url, value)
                        rewrote_link = True
        if markdown and text and not rewrote_link and not soup.find("img"):
            return [MarkdownContent(text)]
        return article_contents(
            soup,
            url,
            _IMAGE_HOSTS,
            self.downloader,
            markdown=markdown,
            preserve_links=markdown,
        )

    def _author(self, user: object) -> Author | None:
        if not isinstance(user, dict):
            return None
        name = user.get("name") or user.get("username")
        if not isinstance(name, str) or not name.strip():
            return None
        avatar = user.get("avatar_url")
        profile = user.get("web_url") or user.get("path")
        if (
            isinstance(avatar, str)
            and avatar.startswith("/")
            and not avatar.startswith("//")
        ):
            avatar = urljoin(_WEB_ROOT, avatar)
        if (
            isinstance(profile, str)
            and profile.startswith("/")
            and not profile.startswith("//")
        ):
            profile = urljoin(_WEB_ROOT, profile)
        return Author(
            name.strip(),
            avatar=self.avatar_downloader.download(
                avatar, default_suffix=".jpg", retries=0
            )
            if isinstance(avatar, str) and is_trusted_https_url(avatar, _AVATAR_HOSTS)
            else None,
            source_id=parse_comment_id(user.get("id")),
            profile_url=profile
            if isinstance(profile, str) and is_trusted_https_url(profile, _IMAGE_HOSTS)
            else None,
        )

    @staticmethod
    def _timestamp(value: object) -> int | None:
        if isinstance(value, str):
            with suppress(ValueError, OverflowError, OSError):
                return int(datetime.fromisoformat(value).timestamp())
        return None
