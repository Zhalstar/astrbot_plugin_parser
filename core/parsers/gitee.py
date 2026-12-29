"""Search public Gitee repositories and parse public issues and pull requests."""

import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from os import environ
from re import IGNORECASE, Match, fullmatch, search
from typing import Any, ClassVar
from urllib.parse import urlencode, urljoin, urlsplit

from aiohttp import ClientError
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
from ..utils.webpage import fetch_public_page, read_page_body
from .base import BaseParser, handle

_API_ROOT = "https://gitee.com/api/v5/repos"
_MEDIA_HOSTS = (
    "gitee.com",
    "foruda.gitee.com",
    "images.gitee.com",
    "raw.giteeusercontent.com",
)
_MARKDOWN = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
_HTML_HEADERS = {"Accept": "text/html"}


class _RateLimitedError(ParseException):
    """The Gitee API explicitly reported a rate limit."""


class GiteeParser(BaseParser):
    """Search public repositories and read Gitee repository activity."""

    platform: ClassVar[Platform] = Platform("gitee", "Gitee")
    _REPO_PREFIX = (
        r"\A\s*(?<![\w.@/-])https?://gitee\.com/"
        r"(?P<repo>[A-Za-z0-9_][\w.-]{0,99}/[A-Za-z0-9_][\w.-]{0,99})"
    )
    _END = r"/?(?:[?#][^\s<>]*)?\s*\Z"
    REPOSITORY_PATTERN = _REPO_PREFIX + _END
    ITEM_PATTERN = (
        _REPO_PREFIX
        + r"(?:/issues/(?P<issue>I[A-Z0-9]{1,15})|/pulls/(?P<pull>[1-9][0-9]{0,9}))"
        + _END
    )

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(
            config, proxy=self.proxy, trusted_hosts=_MEDIA_HOSTS
        )
        self._resources.push_async_callback(self.downloader.close)

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search public repositories through Gitee's web search.

        Args:
            keyword: Repository search terms.
            page: One-based result page.
            count: Requested page size, capped at 100.

        Returns:
            Repository results in the order returned by Gitee.

        Raises:
            ParseException: Gitee returns an invalid payload or curl fails.
            aiohttp.ClientResponseError: The search request fails.
        """
        keyword = keyword.strip()
        count = min(count, 100)
        if not keyword or count < 1:
            return []

        # This widget powers the public repository search on so.gitee.com.
        url = "https://so.gitee.com/v1/search/widget/wong1slagnlmzwvsu5ya"
        params = {"q": keyword, "from": (max(1, page) - 1) * count, "size": count}
        async with self.session.get(
            url,
            params=params,
            headers={"Accept": "application/json"},
        ) as response:
            use_curl = response.status == 405
            if not use_curl:
                response.raise_for_status()
                payload = await response.json()

        if use_curl:
            # The site's edge can respond with 405 to aiohttp on Windows.
            env = {
                key: value
                for key, value in environ.items()
                if key.lower() not in {"https_proxy", "all_proxy", "no_proxy"}
            }
            if self.proxy:
                env["https_proxy"] = self.proxy
            try:
                process = await asyncio.create_subprocess_exec(
                    "curl",
                    "--disable",
                    "--silent",
                    "--fail",
                    "--max-time",
                    str(self.cfg.network.common_timeout),
                    "--max-filesize",
                    str(4 * 1024 * 1024),
                    "--header",
                    "Accept: application/json",
                    f"{url}?{urlencode(params)}",
                    stdout=asyncio.subprocess.PIPE,
                    env=env,
                )
            except FileNotFoundError as exc:
                raise ParseException(
                    "Gitee 仓库搜索返回 HTTP 405，需要 curl 重试"
                ) from exc
            try:
                stdout, _ = await process.communicate()
            except asyncio.CancelledError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()
                raise
            if process.returncode:
                raise ParseException(
                    f"Gitee 仓库搜索失败，curl 退出码 {process.returncode}"
                )
            try:
                payload = json.loads(stdout)
            except ValueError as exc:
                raise ParseException("Gitee 仓库搜索返回了无效结果") from exc

        match payload:
            case {"hits": {"hits": list(rows)}}:
                pass
            case _:
                raise ParseException("Gitee 仓库搜索返回了无效结果")

        results = []
        for row in rows:
            match row:
                case {
                    "fields": {
                        "id": [int(repo_id), *_],
                        "url": [str(url), *_],
                    } as fields
                }:
                    pass
                case _:
                    continue
            if (
                not url.startswith("https://")
                or (matched := fullmatch(self.REPOSITORY_PATTERN, url)) is None
            ):
                continue
            path = matched["repo"]
            subtitle = ""
            match fields.get("description"):
                case [str(description), *_]:
                    subtitle = description
            stars = None
            match fields.get("count.star"):
                case [value, *_]:
                    stars = parse_count(value)
            results.append(
                Post(
                    platform=self.platform,
                    contents=None,
                    source_id=str(repo_id),
                    title=path,
                    url=url,
                    summary=subtitle,
                    favorite_count=stars,
                    author=Author(author)
                    if (author := path.split("/", 1)[0])
                    else None,
                )
            )
        return results

    @handle("gitee.com/", REPOSITORY_PATTERN)
    @handle("gitee.com/", ITEM_PATTERN)
    async def _parse_link(self, searched: Match[str]) -> Post:
        path = searched["repo"]
        if path.split("/")[0].casefold() in {
            "api",
            "enterprises",
            "explore",
            "gists",
            "help",
            "organizations",
            "packages",
            "search",
            "settings",
            "users",
        }:
            raise ContentUnavailableError("链接不是 Gitee 仓库、Issue 或 Pull Request")
        groups = searched.groupdict()
        issue, pull = groups.get("issue"), groups.get("pull")
        try:
            return await self._parse_api_link(path, issue, pull)
        except _RateLimitedError:
            return await self._parse_web_link(path, issue, pull)

    async def _parse_api_link(
        self, path: str, issue: str | None, pull: str | None
    ) -> Post:
        repo = await self._request_detail(f"{_API_ROOT}/{path}")
        repo_id = repo.get("id")
        name = repo.get("full_name")
        url = f"https://gitee.com/{name}"
        if (
            not isinstance(name, str)
            or name.casefold() != path.casefold()
            or type(repo_id) is not int
            or repo_id <= 0
            or repo.get("public") is not True
            or repo.get("private") is not False
            or repo.get("html_url") not in (url, f"{url}.git")
        ):
            raise ContentUnavailableError("Gitee 仓库不存在或无法公开访问")
        if issue:
            return await self._parse_item(name, repo_id, "issue", issue)
        if pull:
            return await self._parse_item(name, repo_id, "pull", int(pull))
        forks = parse_count(repo.get("forks_count"))
        extra = " · ".join(
            filter(
                None,
                (
                    repo.get("language"),
                    repo.get("license"),
                    f"Fork {forks}" if forks is not None else None,
                ),
            )
        )
        return Post(
            platform=self.platform,
            url=url,
            title=name,
            favorite_count=parse_count(repo.get("stargazers_count")),
            contents=[TextContent(repo.get("description") or "")],
            extra={"info": extra},
        )

    async def _request_detail(self, endpoint: str) -> dict[str, Any]:
        redirect = None
        async with self.session.get(endpoint, allow_redirects=False) as response:
            if response.status == 429 or (
                response.status == 403
                and (
                    "Retry-After" in response.headers
                    or response.headers.get("X-RateLimit-Remaining") == "0"
                    or "rate limit exceeded"
                    in (await response.text(errors="replace")).lower()
                )
            ):
                raise _RateLimitedError("Gitee API 请求过于频繁，请稍后再试")
            if response.status in {404, 410}:
                raise ContentUnavailableError("Gitee 内容不存在或无法公开访问")
            if response.status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                if not location:
                    raise ContentUnavailableError("Gitee 未返回跳转地址")
                redirect = urljoin(endpoint, location)
            else:
                response.raise_for_status()
                raw = await read_page_body(response)
        if redirect is not None:
            raw, _ = await fetch_public_page(self.session, redirect, ("gitee.com",))
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise ParseException("Gitee 返回了无效的详情数据") from exc
        if not isinstance(payload, dict):
            raise ParseException("Gitee 返回了无效的详情数据")
        return payload

    async def _parse_web_link(
        self, repo: str, issue: str | None, pull: str | None
    ) -> Post:
        if issue:
            suffix, page_class = f"/issues/{issue}", "issues_show"
        elif pull:
            suffix, page_class = f"/pulls/{pull}", "pull_requests_show"
        else:
            suffix, page_class = "", "projects_show"
        url = f"https://gitee.com/{repo}{suffix}"
        html, final_url = await fetch_public_page(
            self.session, url, ("gitee.com",), headers=_HTML_HEADERS
        )
        soup = BeautifulSoup(html, "html.parser")
        canonical = soup.select_one('head meta[property="og:url"]')
        canonical_url = canonical.get("content") if canonical else None
        header = soup.select_one(f"body.{page_class} .git-project-header")
        if (
            not isinstance(canonical_url, str)
            or canonical_url.casefold() != url.casefold()
            or final_url.casefold() != url.casefold()
            or header is None
            or header.select_one(
                ".git-project-title > .project-title > .icon-project-public, "
                ".git-project-title a.git-project-gvp-badge[href='/gvp']"
            )
            is None
        ):
            raise ContentUnavailableError("Gitee 网页不存在或无法公开访问")
        url = canonical_url
        repo = urlsplit(url).path[1:].removesuffix(suffix)

        if not (issue or pull):
            description = soup.select_one('head meta[property="og:description"]')
            summary = description.get("content") if description else None
            stars = header.select_one("a.action-social-count[href$='/stargazers']")
            return Post(
                platform=self.platform,
                url=url,
                title=repo,
                favorite_count=parse_count(stars.get("title")) if stars else None,
                contents=[
                    TextContent(summary.removeprefix(f"{repo}.git: ").strip())
                    if isinstance(summary, str)
                    else TextContent("")
                ],
            )

        if issue:
            title = soup.select_one("#git-issue #git-issue-title")
            number_node = soup.select_one("#git-issue #issue-number-button")
            body = soup.select_one('#git-issue .git-issue-description[type="Issue"]')
            author_node = soup.select_one("#git-issue .git-issue-meta a.author")
            author_block = author_node
            date = soup.select_one("#git-issue .git-issue-meta .created_at > span")
            date_text = date.get_text(strip=True) if date else ""
            count = soup.select_one("#git-issue .issue-comments-header .count")
            item_id = parse_count(body.get("typeid")) if body else None
            if number_node is None or number_node.get_text(strip=True) != f"#{issue}":
                raise ContentUnavailableError("Gitee Issue 网页与链接不一致")
        else:
            title = soup.select_one(".pull-request__subject .js-pull-request-title")
            body = soup.select_one(
                '.pull-request__subject .js-pull-request-body .markdown-body[type="PullRequest"]'
            )
            author_block = soup.select_one(
                ".pull-request__subject .main-container .author.d-inline-flex-center"
            )
            author_node = (
                author_block.select_one("a.author_link") if author_block else None
            )
            date_text = (
                " ".join(
                    str(part)
                    for part in author_block.find_all(string=True, recursive=False)
                )
                if author_block
                else ""
            )
            count = soup.select_one(
                "#pull-request-tabs a[data-nav='comments'] .pr_notes_count"
            )
            item_id = parse_count(body.get("type-id")) if body else None
        if (
            title is None
            or not (title_text := title.get_text(" ", strip=True))
            or body is None
            or not item_id
        ):
            raise ContentUnavailableError("Gitee 网页缺少可公开读取的正文")

        raw_markdown = body.select_one("rich-markdown-renderer > textarea.content")
        contents = self._body_contents(
            {"body": raw_markdown.get_text()}
            if raw_markdown
            else {"body_html": str(body)},
            url,
            markdown=True,
        )
        login = author_node.get("data-username") if author_node else None
        avatar = author_block.select_one("img[src]") if author_block else None
        if issue and login and avatar is None:
            avatar = next(
                (
                    image
                    for image in soup.select(
                        "#git-issue .git-issue-participates img.participant-item[src][data-username]"
                    )
                    if image["data-username"] == login
                ),
                None,
            )
        profile = author_node.get("href") if author_node else None
        author = self._author_from(
            {
                "login": login,
                "avatar_url": avatar.get("src") if avatar else None,
                "html_url": urljoin(url, profile)
                if isinstance(profile, str)
                and profile.startswith("/")
                and not profile.startswith("//")
                else None,
            }
        )
        date_match = search(r"\b\d{4}-\d{2}-\d{2} \d{2}:\d{2}\b", date_text)
        comment_count = parse_count(count.get_text(strip=True)) if count else None
        comments: tuple[Comment, ...] = ()
        kind = "issue" if issue else "pull"
        thread = None
        if self.cfg.collection.max_comments > 0:
            if comment_count == 0:
                thread = CommentThread(kind, url, state="end")
            elif issue:
                comments, thread = await self._web_issue_comments(
                    url, item_id, comment_count
                )
            else:
                comments, comment_count, thread = await self._web_pull_comments(
                    url, item_id, comment_count
                )
        return Post(
            platform=self.platform,
            source_id=str(item_id),
            url=url,
            title=title_text,
            author=author,
            contents=contents,
            timestamp=self._timestamp(f"{date_match[0]}+08:00") if date_match else None,
            comment_count=comment_count,
            comments=list(comments),
            comment_thread=thread,
        )

    async def _web_issue_comments(
        self, url: str, item_id: int, total: int | None
    ) -> tuple[tuple[Comment, ...], CommentThread]:
        endpoint = f"{url}/comments_timeline"
        retry = CommentThread("issue", url, state="retry_first")
        try:
            html, final_url = await fetch_public_page(
                self.session,
                endpoint,
                ("gitee.com",),
                headers={
                    **_HTML_HEADERS,
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": url,
                },
            )
        except (ClientError, TimeoutError, ParseException):
            return (), retry
        if final_url != endpoint:
            return (), retry

        rows = []
        soup = BeautifulSoup(html, "html.parser")
        for note in soup.select(".single-comment-wrapper[data-note-id]"):
            discussion = note.get("data-discussion")
            if not isinstance(discussion, str) or not discussion.startswith(
                f"discussion-issue-{item_id}-"
            ):
                continue
            body = note.select_one(".note-content.markdown-body")
            if body is None:
                continue
            markdown = body.select_one("rich-markdown-renderer > textarea.content")
            avatar = note.select_one(
                ":scope > .header img.head-img[src], :scope > .header img.avatar[src]"
            )
            time = note.get("data-created-at")
            milliseconds = (
                parse_count(time.partition(".")[0]) if isinstance(time, str) else None
            )
            rows.append(
                {
                    "id": note["data-note-id"],
                    "in_reply_to_id": note.get("data-parent-id"),
                    "user": {
                        "login": note.get("data-username"),
                        "avatar_url": avatar.get("src") if avatar else None,
                    },
                    "body": markdown.get_text() if markdown else None,
                    "body_html": None if markdown else str(body),
                    "created_at": milliseconds // 1000
                    if milliseconds is not None
                    else None,
                }
            )
        comments = self._comments_from_rows(rows, url, is_pull=False)
        if not comments:
            return (), retry
        loaded = sum(1 + len(comment.replies) for comment in comments)
        return comments, CommentThread(
            "issue",
            url,
            state="end" if total is not None and loaded >= total else "preview_only",
        )

    async def _web_pull_comments(
        self, url: str, item_id: int, total: int | None
    ) -> tuple[tuple[Comment, ...], int | None, CommentThread]:
        endpoint = f"{url}/conversations.json"
        retry = CommentThread("pull", url, state="retry_first")
        try:
            raw, final_url = await fetch_public_page(
                self.session,
                endpoint,
                ("gitee.com",),
                headers={"Accept": "application/json"},
            )
            payload = json.loads(raw)
        except (ClientError, TimeoutError, ParseException, ValueError):
            return (), total, retry
        if (
            final_url != endpoint
            or not isinstance(payload, dict)
            or parse_count(payload.get("pr_id")) != item_id
            or not isinstance(entries := payload.get("list"), list)
        ):
            return (), total, retry

        rows = []
        pending = [(entry, None, {}) for entry in reversed(entries)]
        while pending:
            entry, parent_id, location = pending.pop()
            match entry:
                case {
                    "item_kind": "diff_position",
                    "position": dict() as position,
                    "notes": list() as notes,
                }:
                    location = {
                        "path": position.get("new_path") or position.get("old_path"),
                        "new_line": position.get("new_line")
                        or position.get("old_line"),
                        "resolved": entry.get("resolved_state"),
                    }
                    pending.extend((note, None, location) for note in reversed(notes))
                case {
                    "type": "pullrequest_note",
                    "id": int() as note_id,
                    "data": dict() as data,
                }:
                    author = entry.get("author")
                    ancestors = entry.get("ancestor_ids")
                    rows.append(
                        {
                            "id": note_id,
                            "body": data.get("note"),
                            "body_html": data.get("note_html"),
                            "user": {**author, "login": author.get("username")}
                            if isinstance(author, dict)
                            else None,
                            "created_at": data.get("created_at"),
                            "in_reply_to_id": ancestors[-1]
                            if isinstance(ancestors, list) and ancestors
                            else parent_id,
                            **location,
                        }
                    )
                    if isinstance(descendants := entry.get("descendants"), list):
                        pending.extend(
                            (reply, note_id, {}) for reply in reversed(descendants)
                        )
        comments = self._comments_from_rows(rows, url, is_pull=True)
        if (web_total := parse_count(payload.get("count"))) is not None:
            total = web_total
        loaded = sum(1 + len(comment.replies) for comment in comments)
        if total is not None and loaded >= total:
            thread = CommentThread("pull", url, state="end")
        elif comments:
            thread = CommentThread("pull", url, state="preview_only")
        else:
            thread = retry
        return comments, total, thread

    async def _parse_item(
        self, repo: str, repo_id: int, kind: str, number: str | int
    ) -> Post:
        is_issue = kind == "issue"
        resource = f"{repo}/{'issues' if is_issue else 'pulls'}/{number}"
        url = f"https://gitee.com/{resource}"
        payload = await self._request_detail(f"{_API_ROOT}/{resource}")
        label = "Issue" if is_issue else "Pull Request"
        match payload:
            case {"repository": {"id": item_repo_id}} if is_issue:
                pass
            case {"base": {"repo": {"id": item_repo_id}}} if not is_issue:
                pass
            case _:
                item_repo_id = None
        title = payload.get("title")
        item_number = payload.get("number")
        if (
            type(item_number) is not type(number)
            or item_number != number
            or type(item_repo_id) is not int
            or item_repo_id != repo_id
            or payload.get("html_url") != url
            or any(
                payload.get(flag)
                for flag in ("private", "confidential", "security_hole")
            )
            or not isinstance(title, str)
            or not title.strip()
        ):
            raise ContentUnavailableError(f"Gitee {label} 不存在或无法公开访问")

        comment_count = parse_count(payload.get("comments")) if is_issue else None
        if self.cfg.collection.max_comments <= 0:
            comments, thread = [], None
        elif comment_count == 0:
            comments, thread = [], CommentThread(kind, url, state="end")
        else:
            comments, total, thread = await self._initial_comments(kind, url)
            if comment_count is None:
                comment_count = total
            if (
                thread is not None
                and thread.state == "retry_first"
                and (item_id := parse_count(payload.get("id")))
            ):
                if is_issue:
                    web_comments, thread = await self._web_issue_comments(
                        url, item_id, comment_count
                    )
                else:
                    web_comments, comment_count, thread = await self._web_pull_comments(
                        url, item_id, comment_count
                    )
                comments = list(web_comments)

        contents = self._body_contents(payload, url, markdown=True)
        if not is_issue and isinstance(reviewers := payload.get("api_reviewers"), list):
            approvals = [
                reviewer["accept"]
                for reviewer in reviewers
                if isinstance(reviewer, dict) and type(reviewer.get("accept")) is bool
            ]
            if approvals:
                contents.append(
                    TextContent(f"审查通过 {sum(approvals)}/{len(approvals)}")
                )

        return Post(
            platform=self.platform,
            source_id=parse_comment_id(payload.get("id")),
            url=url,
            title=title,
            author=self._author_from(payload.get("user")),
            contents=contents,
            timestamp=self._timestamp(payload.get("created_at")),
            updated_at=self._timestamp(payload.get("updated_at")),
            comment_count=comment_count,
            comments=comments,
            comment_thread=thread,
            extra={"info": payload.get("state")},
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one public Gitee Issue or PR comment page.

        Args:
            thread: The resource verified while parsing the Issue or PR.
            position: One-based page number, or None for the initial page.

        Returns:
            The comments, reported total and next page.

        Raises:
            ParseException: The resource, page number or response is invalid.
        """
        match = fullmatch(self.ITEM_PATTERN, thread.source_id)
        if match is None:
            raise ParseException("Gitee 评论链接无效")
        repo, issue, pull = match.group("repo", "issue", "pull")
        if thread.kind == "issue" and issue is not None:
            resource = f"{repo}/issues/{issue}"
        elif thread.kind == "pull" and pull is not None:
            resource = f"{repo}/pulls/{pull}"
        else:
            raise ParseException("Gitee 评论类型无效")
        page = 1 if position is None else position
        if type(page) is not int or page < 1:
            raise ParseException("Gitee 评论页码无效")

        limit = min(max(1, self.cfg.collection.max_comments), 100)
        try:
            async with self.session.get(
                f"{_API_ROOT}/{resource}/comments",
                params={"page": page, "per_page": limit},
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise ParseException(
                        f"Gitee 评论请求失败（HTTP {response.status}）"
                    )
                rows = await response.json()
                total = parse_count(response.headers.get("total_count"))
                total_pages = parse_count(response.headers.get("total_page"))
        except (ClientError, TimeoutError, ValueError) as exc:
            raise ParseException("Gitee 未返回有效评论数据") from exc
        if not isinstance(rows, list):
            raise ParseException("Gitee 未返回有效评论数据")

        url = f"https://gitee.com/{resource}"
        if total_pages is not None:
            has_more = page < total_pages
        elif total is not None:
            has_more = page * limit < total
        else:
            has_more = len(rows) >= limit
        return Page(
            self._comments_from_rows(rows, url, is_pull=thread.kind == "pull"),
            next_position=page + 1 if rows and has_more else None,
            total=total,
        )

    def _comments_from_rows(
        self, rows: list[Any], url: str, *, is_pull: bool
    ) -> tuple[Comment, ...]:
        comments: dict[str, Comment] = {}
        for row in rows:
            if (
                not isinstance(row, dict)
                or (comment_id := parse_comment_id(row.get("id"))) is None
            ):
                continue
            contents = self._body_contents(row, url, markdown=False)
            path = row.get("path")
            if is_pull and isinstance(path, str) and path.strip():
                line = parse_count(row.get("new_line"))
                location = f"{path}:{line}" if line else path
                if type(row.get("resolved")) is bool:
                    location += " · 已解决" if row["resolved"] else " · 未解决"
                contents.insert(0, TextContent(location + "\n"))
            if not contents:
                continue
            author = self._author_from(row.get("user"))
            reply_to = row.get("in_reply_to_user")
            reply_name = reply_to.get("login") if isinstance(reply_to, dict) else None
            comments[comment_id] = Comment(
                author=author.name if author else "",
                avatar=author.avatar if author else None,
                contents=tuple(contents),
                source_id=comment_id,
                reply_id=parse_comment_id(row.get("in_reply_to_id")),
                reply_name=reply_name if isinstance(reply_name, str) else "",
                timestamp=self._timestamp(row.get("created_at")),
            )

        return self._group_replies(comments)

    @staticmethod
    def _group_replies(comments: dict[str, Comment]) -> tuple[Comment, ...]:
        # Group replies to roots in the same page and keep cross-page reply IDs.
        roots: list[tuple[str, Comment]] = []
        replies: dict[str, list[Comment]] = {}
        for comment_id, comment in comments.items():
            root = comment_id
            visited = {root}
            while (parent_id := comments[root].reply_id) is not None and (
                parent_id in comments
            ):
                if parent_id in visited:
                    root = comment_id
                    break
                visited.add(parent_id)
                root = parent_id
            if root == comment_id:
                roots.append((comment_id, comment))
            else:
                parent = comments.get(comment.reply_id) if comment.reply_id else None
                if parent is not None and not comment.reply_name:
                    comment = replace(comment, reply_name=parent.author)
                replies.setdefault(root, []).append(comment)

        return tuple(
            replace(root, replies=tuple(nested))
            if (nested := replies.get(root_id))
            else root
            for root_id, root in roots
        )

    def _body_contents(
        self, payload: dict[str, Any], url: str, *, markdown: bool
    ) -> list[Content]:
        body = payload.get("body")
        body = body if isinstance(body, str) else ""
        html = payload.get("body_html")
        if not isinstance(html, str) or not html.strip():
            html = _MARKDOWN.render(body)
        if markdown and body and search(r"<img\b", html, flags=IGNORECASE) is None:
            return [MarkdownContent(body)]
        contents = article_contents(
            html,
            url,
            _MEDIA_HOSTS,
            self.downloader,
            markdown=markdown,
            preserve_links=markdown,
        )
        if markdown and not contents:
            return [MarkdownContent("")]
        return contents

    def _author_from(self, user: object) -> Author | None:
        if not isinstance(user, dict):
            return None
        name = user.get("login")
        if not isinstance(name, str) or not name.strip():
            return None
        avatar = user.get("avatar_url")
        profile = user.get("html_url")
        return Author(
            name.strip(),
            avatar=self.downloader.download(avatar, default_suffix=".jpg")
            if isinstance(avatar, str)
            and is_trusted_https_url(avatar, _MEDIA_HOSTS)
            and urlsplit(avatar).hostname in _MEDIA_HOSTS
            else None,
            source_id=parse_comment_id(user.get("id")),
            profile_url=profile
            if isinstance(profile, str)
            and is_trusted_https_url(profile, ("gitee.com",))
            else None,
        )

    @staticmethod
    def _timestamp(value: object) -> int | None:
        if type(value) is int:
            return value
        if isinstance(value, str):
            with suppress(ValueError, OverflowError, OSError):
                return int(datetime.fromisoformat(value).timestamp())
        return None
