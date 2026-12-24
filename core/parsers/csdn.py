"""Search and parse public CSDN blog articles."""

import json
from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import (
    Author,
    Comment,
    CommentThread,
    Platform,
    Post,
)
from ..utils.article import article_contents
from ..utils.comments import (
    comment_media_url,
    fetch_comment_json,
    html_comment_content,
    parse_comment_count,
    parse_comment_id,
)
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle


class CSDNParser(BaseParser):
    """Read public CSDN blog content."""

    platform: ClassVar[Platform] = Platform("csdn", "CSDN")
    ARTICLE_PATH = r"/(?P<account>[\w-]+)/article/details/(?P<id>[1-9]\d{0,18})/?"
    IMAGE_HOSTS = ("csdnimg.cn",)

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search the public CSDN blog index.

        Args:
            keyword: Text to search for.
            page: One-based result page.
            count: Requested page size.

        Returns:
            Selectable blog articles in CSDN's result order.

        Raises:
            ParseException: CSDN returns an invalid search response.
        """
        keyword = keyword.strip()
        if not keyword or count < 1:
            return []

        query = urlencode({"q": keyword, "t": "blog", "p": max(1, page), "ps": count})
        raw, _ = await fetch_public_page(
            self.session,
            f"https://so.csdn.net/api/v3/search?{query}",
            ("so.csdn.net",),
            headers={"Accept": "application/json"},
        )
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ParseException("CSDN 搜索响应无效") from exc
        if not isinstance(payload, dict) or not isinstance(
            rows := payload.get("result_vos"), list
        ):
            raise ParseException("CSDN 搜索响应无效")

        results = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = row.get("url")
            title = row.get("title")
            if not isinstance(url, str) or not isinstance(title, str):
                continue
            if not is_trusted_https_url(url, ("blog.csdn.net",)):
                continue
            parsed = urlsplit(url)
            route = fullmatch(self.ARTICLE_PATH, parsed.path)
            if (
                parsed.hostname != "blog.csdn.net"
                or route is None
                or route["id"] in seen
            ):
                continue
            title = BeautifulSoup(title, "html.parser").get_text().strip()
            if not title:
                continue
            author = row.get("author")
            description = row.get("description")
            results.append(
                Post(
                    platform=self.platform,
                    contents=None,
                    source_id=route["id"],
                    title=title,
                    url=f"https://blog.csdn.net{parsed.path.rstrip('/')}",
                    author=Author(author.strip())
                    if isinstance(author, str) and author.strip()
                    else None,
                    summary=BeautifulSoup(description, "html.parser").get_text().strip()
                    if isinstance(description, str)
                    else "",
                )
            )
            seen.add(route["id"])
        return results

    @handle(
        "blog.csdn.net/",
        rf"(?<![\w.@/-])https?://blog\.csdn\.net{ARTICLE_PATH}(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_article(self, searched: Match[str]) -> Post:
        """Read the article body and exclude page controls from the preview.

        Args:
            searched: The matched CSDN article URL.

        Returns:
            The article and its text, code blocks, tables, and images in reading order.
        """
        account, article_id = searched.group("account", "id")
        url = f"https://blog.csdn.net/{account}/article/details/{article_id}"
        html, final_url = await fetch_public_page(self.session, url, ("blog.csdn.net",))
        page = BeautifulSoup(html, "html.parser")
        canonical = page.select_one("link[rel=canonical]")
        href = canonical.get("href") if canonical else None
        for candidate in (
            final_url,
            urljoin(final_url, href) if isinstance(href, str) else final_url,
        ):
            parsed = urlsplit(candidate)
            route = fullmatch(self.ARTICLE_PATH, parsed.path)
            if (
                parsed.hostname != "blog.csdn.net"
                or route is None
                or route["id"] != article_id
            ):
                raise ContentUnavailableError("CSDN 链接未指向同一篇文章")
        heading = page.select_one("#articleContentId")
        body = page.select_one("#content_views")
        if heading is None or body is None:
            raise ContentUnavailableError("CSDN 文章正文不可访问")
        for node in body.select(
            ".hljs-button, .code-toolbar > .toolbar, .hide-article-box, .recommend-box"
        ):
            node.decompose()
        contents = article_contents(
            body,
            final_url,
            self.IMAGE_HOSTS,
            self.downloader,
            markdown=True,
            preserve_links=True,
        )
        if not contents:
            raise ContentUnavailableError("CSDN 文章正文为空")
        title = heading.get_text(strip=True)
        author_node = page.select_one(".article-info-box .follow-nickName")
        author = author_node.get_text(strip=True) if author_node else account
        comments, comment_count, comment_thread = await self._initial_comments(
            "article", final_url
        )
        return Post(
            platform=self.platform,
            source_id=article_id,
            url=final_url,
            title=title,
            author=Author(author, profile_url=f"https://blog.csdn.net/{account}"),
            contents=contents,
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one CSDN article comment page by page number."""
        page = 1 if position is None else position
        if type(page) is not int or page < 1:
            raise ParseException("Invalid CSDN comment page")
        url = thread.source_id
        route = fullmatch(self.ARTICLE_PATH, urlsplit(url).path)
        if route is None:
            raise ParseException("Invalid CSDN comment resource")
        article_id = route["id"]
        limit = self.cfg.collection.max_comments

        payload = await fetch_comment_json(
            self.session,
            f"https://blog.csdn.net/phoenix/web/v1/comment/list/{article_id}",
            "POST",
            params={"page": page, "size": limit, "fold": "unfold", "commentId": ""},
            headers={"Referer": url},
        )
        data = payload.get("data")
        if (
            payload.get("code") != 200
            or not isinstance(data, dict)
            or not isinstance(rows := data.get("list"), list)
        ):
            raise ParseException("CSDN did not return comment rows")

        comments = []
        for entry in rows:
            match entry:
                case {"info": {"content": str(html)} as row}:
                    contents = html_comment_content(
                        html, url, self.IMAGE_HOSTS, self.downloader
                    )
                    if not contents:
                        continue
                    author = row.get("nickName")
                    if not isinstance(author, str) or not author.strip():
                        author = row.get("userName")
                    avatar_url = comment_media_url(row.get("avatar"), self.IMAGE_HOSTS)
                    comments.append(
                        Comment(
                            author=author.strip() if isinstance(author, str) else "",
                            contents=contents,
                            source_id=parse_comment_id(row.get("commentId")),
                            like_count=parse_comment_count(row.get("digg")),
                            avatar=self.downloader.download(
                                avatar_url, default_suffix=".jpg"
                            )
                            if avatar_url
                            else None,
                        )
                    )
        return Page(
            tuple(comments),
            next_position=page + 1 if rows else None,
            total=parse_comment_count(data.get("count")),
        )
