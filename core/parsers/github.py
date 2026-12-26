"""Search and preview public GitHub repositories."""

from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import ImageContent, Platform, Post
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class GitHubParser(BaseParser):
    """Search public repositories and fetch their OpenGraph cards."""

    platform: ClassVar[Platform] = Platform("github", "GitHub")
    REPOSITORY_PATTERN = (
        r"\A\s*(?<![\w.@/-])https://github\.com/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/"
        r"(?P<repo>[A-Za-z0-9_.-]{1,100})/?(?:[?#][^\s<>]*)?\s*\Z"
    )

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search public repositories using GitHub's anonymous REST API.

        Args:
            keyword: Search terms and optional GitHub repository qualifiers.
            page: One-based result page.
            count: Requested page size, capped at 100.

        Returns:
            Repository results in GitHub's best-match order.

        Raises:
            ParseException: GitHub rate limits the request or returns an invalid payload.
            aiohttp.ClientResponseError: GitHub returns another HTTP error.
        """
        keyword = keyword.strip()
        page = max(1, page)
        count = min(count, 100)
        if not keyword or count < 1 or (page - 1) * count >= 1000:
            return []

        async with self.session.get(
            "https://api.github.com/search/repositories",
            params={"q": keyword, "page": page, "per_page": count},
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "astrbot-plugin-parser",
            },
        ) as response:
            if response.status == 429 or (
                response.status == 403
                and (
                    response.headers.get("X-RateLimit-Remaining") == "0"
                    or "Retry-After" in response.headers
                )
            ):
                raise ParseException("GitHub 仓库搜索请求过于频繁，请稍后再试")
            response.raise_for_status()
            payload = await response.json()

        rows = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ParseException("GitHub 仓库搜索返回了无效结果")

        results = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            repo_id, url = row.get("id"), row.get("html_url")
            if not isinstance(repo_id, int) or not isinstance(url, str):
                continue
            if (repo_match := fullmatch(self.REPOSITORY_PATTERN, url)) is None:
                continue
            results.append(
                Post(
                    platform=self.platform,
                    contents=None,
                    source_id=str(repo_id),
                    title=f"{repo_match['owner']}/{repo_match['repo']}",
                    url=url,
                )
            )
        return results

    @handle("github.com/", REPOSITORY_PATTERN)
    async def _parse_repository(self, searched: Match[str]) -> Post:
        owner, repo = searched.group("owner", "repo")
        if owner.casefold() in {
            "orgs",
            "users",
            "settings",
            "topics",
            "collections",
            "features",
            "marketplace",
            "sponsors",
            "apps",
        } or repo in {".", ".."}:
            raise ContentUnavailableError("链接不是 GitHub 仓库主页")
        url = f"https://github.com/{owner}/{repo}"
        html, final_url = await fetch_public_page(self.session, url, ("github.com",))
        if (repo_match := fullmatch(self.REPOSITORY_PATTERN, final_url)) is None:
            raise ContentUnavailableError("链接不是 GitHub 仓库主页")
        image = BeautifulSoup(html, "html.parser").find("meta", property="og:image")
        source = image.get("content") if image else None
        if isinstance(source, str):
            image_url = urljoin(final_url, source)
            if is_trusted_https_url(
                image_url, ("githubassets.com", "githubusercontent.com")
            ):
                preview = ImageContent(
                    self.downloader.download(image_url, default_suffix=".jpg")
                )
                return Post(
                    platform=self.platform,
                    url=final_url,
                    title=f"{repo_match['owner']}/{repo_match['repo']}",
                    contents=[preview],
                )
        raise ContentUnavailableError("GitHub 未返回仓库预览卡片")
