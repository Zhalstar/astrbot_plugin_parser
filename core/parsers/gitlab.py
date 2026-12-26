"""Search and preview public GitLab.com projects and issues."""

import json
from datetime import datetime
from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import quote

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


class GitLabParser(BaseParser):
    """Search and preview public projects, including nested namespaces."""

    platform: ClassVar[Platform] = Platform("gitlab", "GitLab")
    PROJECTS_API = "https://gitlab.com/api/v4/projects"
    SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
    PROJECT_PATTERN = (
        rf"\A\s*(?<![\w.@/-])https?://gitlab\.com/(?P<project>{SEGMENT}(?:/{SEGMENT}){{1,19}})"
        r"(?:/-/(?P<kind>issues|work_items)/(?P<iid>[1-9]\d{0,18}))?/?"
        r"(?:[?#][^\s<>]*)?\s*\Z"
    )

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
            headers={"Accept": "application/json"},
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
        """Verify a public project and optionally preview an issue by its IID.

        Args:
            searched: The matched project or issue URL.

        Returns:
            The public project or issue preview.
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
            raise ContentUnavailableError("链接不是 GitLab 项目或 Issue")
        api = self.PROJECTS_API
        raw, _ = await fetch_public_page(
            self.session, f"{api}/{quote(path, safe='')}", ("gitlab.com",)
        )
        project = json.loads(raw)
        project_id = project.get("id")
        name = project.get("path_with_namespace") or ""
        url = f"https://gitlab.com/{name}"
        if (
            name.casefold() != path.casefold()
            or not isinstance(project_id, int)
            or project_id <= 0
            or project.get("visibility") != "public"
            or project.get("web_url") != url
        ):
            raise ContentUnavailableError("GitLab 项目不存在或无法公开访问")
        if iid:
            raw, _ = await fetch_public_page(
                self.session, f"{api}/{project_id}/issues/{iid}", ("gitlab.com",)
            )
            issue = json.loads(raw)
            issue_url = issue.get("web_url")
            if (
                str(issue.get("iid")) != iid
                or issue.get("project_id") != project_id
                or issue.get("confidential") is not False
                or issue.get("issue_type", "issue" if kind == "issues" else "")
                != "issue"
                or issue_url
                not in (f"{url}/-/issues/{iid}", f"{url}/-/work_items/{iid}")
                or not issue.get("title")
            ):
                raise ContentUnavailableError("GitLab Issue 不存在或无法公开访问")
            user = issue.get("author") or {}
            author = user.get("name") or user.get("username")
            created = issue.get("created_at")
            return Post(
                platform=self.platform,
                url=issue_url,
                title=f"{name} #{iid} · {issue['title']}",
                author=Author(author) if author else None,
                contents=[MarkdownContent(issue.get("description") or "")],
                timestamp=int(datetime.fromisoformat(created).timestamp())
                if created
                else None,
                extra={"info": issue.get("state")},
            )
        forks = parse_count(project.get("forks_count"))
        return Post(
            platform=self.platform,
            url=url,
            title=name,
            favorite_count=parse_count(project.get("star_count")),
            contents=[TextContent(project.get("description") or "")],
            extra={"info": f"Fork {forks}"} if forks is not None else {},
        )
