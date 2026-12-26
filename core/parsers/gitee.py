"""Search public Gitee repositories and preview repositories and issues."""

import asyncio
import json
from contextlib import suppress
from datetime import datetime
from os import environ
from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urlencode

from ..exception import ContentUnavailableError, ParseException
from ..models import (
    Author,
    MarkdownContent,
    Platform,
    Post,
    TextContent,
)
from ..utils.counts import parse_count
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class GiteeParser(BaseParser):
    """Search and preview public Gitee repositories."""

    platform: ClassVar[Platform] = Platform("gitee", "Gitee")
    REPOSITORY_PATTERN = (
        r"\A\s*(?<![\w.@/-])https?://gitee\.com/"
        r"(?P<repo>[A-Za-z0-9_][\w.-]{0,99}/[A-Za-z0-9_][\w.-]{0,99})"
        r"(?:/issues/(?P<issue>I[A-Z0-9]{1,15}))?/?(?:[?#][^\s<>]*)?\s*\Z"
    )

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
                or matched["issue"] is not None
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
    async def _parse_link(self, searched: Match[str]) -> Post:
        """Verify repository visibility before previewing a repository or issue.

        Args:
            searched: The matched repository or issue URL.

        Returns:
            The public repository or issue preview.
        """
        path, number = searched.group("repo", "issue")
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
            raise ContentUnavailableError("链接不是 Gitee 仓库或 Issue")
        endpoint = f"https://gitee.com/api/v5/repos/{path}"
        raw, _ = await fetch_public_page(self.session, endpoint, ("gitee.com",))
        repo = json.loads(raw)
        repo_id = repo.get("id")
        name = repo.get("full_name") or ""
        url = f"https://gitee.com/{name}"
        if (
            name.casefold() != path.casefold()
            or not isinstance(repo_id, int)
            or repo_id <= 0
            or repo.get("public") is not True
            or repo.get("private") is not False
            or repo.get("html_url") not in {url, f"{url}.git"}
        ):
            raise ContentUnavailableError("Gitee 仓库不存在或无法公开访问")
        if number:
            raw, _ = await fetch_public_page(
                self.session, f"{endpoint}/issues/{number}", ("gitee.com",)
            )
            issue = json.loads(raw)
            issue_url = f"{url}/issues/{number}"
            if (
                issue.get("number") != number
                or (issue.get("repository") or {}).get("id") != repo_id
                or issue.get("html_url") != issue_url
                or issue.get("private")
                or issue.get("confidential")
                or not issue.get("title")
            ):
                raise ContentUnavailableError("Gitee Issue 不存在或无法公开访问")
            user = (issue.get("user") or {}).get("login")
            created = issue.get("created_at")
            return Post(
                platform=self.platform,
                url=issue_url,
                title=f"{name} #{number} · {issue['title']}",
                author=Author(user) if user else None,
                contents=[MarkdownContent(issue.get("body") or "")],
                timestamp=int(datetime.fromisoformat(created).timestamp())
                if created
                else None,
                extra={"info": issue.get("state")},
            )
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
