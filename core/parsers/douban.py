"""Search public Douban subjects and preview subjects and group topics."""

import json
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urlencode, urljoin, urlsplit

from aiohttp import ClientError
from bs4 import BeautifulSoup

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import (
    ContentUnavailableError,
    ParseException,
    VerificationRequiredError,
)
from ..models import (
    Author,
    Comment,
    CommentThread,
    Content,
    GalleryContent,
    ImageContent,
    Platform,
    Post,
    TextContent,
)
from ..utils.article import article_contents
from ..utils.comments import (
    comment_media_url,
    fetch_comment_json,
    parse_comment_count,
    parse_comment_id,
)
from ..utils.counts import parse_rating_value
from ..utils.url import is_trusted_https_url
from ..utils.webpage import MOBILE_PAGE_HEADERS, fetch_public_page, read_page_body
from .base import BaseParser, handle


class DoubanParser(BaseParser):
    """Show movie and book details or the opening post of a group topic."""

    platform: ClassVar[Platform] = Platform("douban", "豆瓣")
    DOMAINS = ("movie.douban.com", "book.douban.com", "m.douban.com", "sec.douban.com")
    TOPIC_DOMAINS = ("douban.com",)
    IMAGE_DOMAINS = ("doubanio.com", "douban.com")
    TOPIC_PATH = r"/group/topic/(?P<id>[1-9][0-9]{0,18})/?"

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search anonymous movie and book suggestions.

        Args:
            keyword: Subject title to search for.
            page: Only the first page is available from the suggestion endpoints.
            count: Requested batch size. The endpoints return fixed lists.

        Returns:
            Deduplicated movie and book suggestions in alternating order.

        Raises:
            ParseException: Both suggestion endpoints return unusable responses.
            ClientError: Both endpoints fail and the first failure is an HTTP error.
            TimeoutError: Both endpoints fail and the first failure is a timeout.
        """
        keyword = keyword.strip()
        if not keyword or page != 1 or count < 1:
            return []

        batches: list[list[Post]] = []
        failures: list[Exception] = []
        for kind, label, cover_key, author_key in (
            ("movie", "电影", "img", "sub_title"),
            ("book", "图书", "pic", "author_name"),
        ):
            host = f"{kind}.douban.com"
            query = urlencode({"q": keyword})
            try:
                body, final_url = await fetch_public_page(
                    self.session,
                    f"https://{host}/j/subject_suggest?{query}",
                    (host, "sec.douban.com"),
                    headers=MOBILE_PAGE_HEADERS,
                )
                if urlsplit(final_url).hostname == "sec.douban.com":
                    raise VerificationRequiredError("豆瓣要求在官方页面完成访问验证")
                try:
                    rows = json.loads(body)
                except (ValueError, RecursionError) as exc:
                    raise ParseException("豆瓣搜索返回了无效的 JSON") from exc
                if not isinstance(rows, list):
                    raise ParseException("豆瓣搜索返回了无效的候选列表")
            except (ClientError, TimeoutError, ParseException) as exc:
                failures.append(exc)
                batches.append([])
                continue

            results: dict[str, Post] = {}
            for row in rows:
                match row:
                    case {"id": str(subject_id), "title": str(title)} if (
                        subject_id not in results
                        and fullmatch(r"[1-9][0-9]{0,18}", subject_id)
                        and title.strip()
                    ):
                        pass
                    case _:
                        continue
                year = row.get("year")
                subtitle = " · ".join(
                    part for part in (label, year) if isinstance(part, str) and part
                )
                author = row.get(author_key)
                cover = row.get(cover_key)
                url = f"https://{host}/subject/{subject_id}/"
                results[subject_id] = Post(
                    platform=self.platform,
                    contents=None,
                    source_id=f"{kind}:{subject_id}",
                    title=title.strip(),
                    url=url,
                    summary=subtitle,
                    author=Author(author.strip())
                    if isinstance(author, str) and author.strip()
                    else None,
                    cover=ImageContent(
                        self.downloader.download(
                            cover, default_suffix=".jpg", headers={"Referer": url}
                        )
                    )
                    if isinstance(cover, str)
                    and is_trusted_https_url(cover, self.IMAGE_DOMAINS)
                    else None,
                )
            batches.append(list(results.values()))

        if len(failures) == len(batches):
            raise failures[0]
        return [
            result
            for pair in zip_longest(*batches)
            for result in pair
            if result is not None
        ]

    @handle(
        "douban.com/",
        r"(?<![\w.@/-])https?://(?:(?P<desktop>movie|book)\.douban\.com/|"
        r"m\.douban\.com/(?P<mobile>movie|book)/)subject/([1-9]\d{0,18})/?"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_subject(self, searched: Match[str]) -> Post:
        """Fetch a public movie or book subject and read its visible fields.

        Args:
            searched: The matched desktop or mobile subject URL.

        Returns:
            The public subject overview and available cover.
        """
        desktop, mobile, subject_id = searched.groups()
        kind = desktop or mobile
        host = f"{kind}.douban.com"
        path = f"/subject/{subject_id}"
        url = f"https://{host}{path}/"
        mobile_path = f"/{kind}{path}"
        html, final_url = await fetch_public_page(
            self.session,
            f"https://m.douban.com{mobile_path}/",
            self.DOMAINS,
            headers=MOBILE_PAGE_HEADERS,
        )
        final = urlsplit(final_url)
        if final.hostname == "sec.douban.com":
            raise VerificationRequiredError("豆瓣要求在官方页面完成访问验证")
        if (final.hostname, final.path.rstrip("/")) not in {
            (host, path),
            ("m.douban.com", mobile_path),
        }:
            raise ContentUnavailableError("豆瓣链接未指向同一个条目")
        page = BeautifulSoup(html, "html.parser")
        title = page.select_one("h1, .sub-title")
        info = page.select_one("#info")
        mobile_info = page.select_one(".sub-info")
        if title is None or (info is None and mobile_info is None):
            raise ContentUnavailableError("豆瓣条目信息不可访问")
        synopsis = page.select_one("#link-report .all") or page.select_one(
            '[property="v:summary"], #link-report .intro, #link-report .short, '
            ".subject-intro .bd p, .subject-section_intro .section-intro_desc"
        )
        rating = page.select_one('meta[itemprop="ratingValue"]') or page.select_one(
            ".rating_num"
        )
        author = (
            info.select_one('[rel="v:directedBy"]' if kind == "movie" else "a")
            if info
            else None
        )
        cover = page.select_one('meta[property="og:image"]')
        source = cover.get("content") if cover else None
        if not source and (poster := page.select_one("#mainpic img")):
            source = poster.get("src")
        image = urljoin(final_url, source) if isinstance(source, str) else ""
        details: list[str] = []
        if info:
            for line_break in info.find_all("br"):
                line_break.replace_with("\n")
            details.extend(
                " ".join(line.split())
                for line in info.get_text().splitlines()
                if line.strip()
            )
        elif mobile_info:
            details.extend(
                " ".join(node.get_text(" ", strip=True).split())
                for node in mobile_info.select(".sub-original-title, .sub-meta")
            )
        rating_metrics: dict[str, float | int] = {}
        if rating:
            score = rating.get("content") or rating.get_text(strip=True)
            if isinstance(score, str) and score not in {"", "0", "0.0"}:
                details.append(f"豆瓣评分 {score}")
                if (value := parse_rating_value(score)) is not None:
                    rating_metrics["value"] = value
        if maximum := page.select_one('[itemprop="bestRating"]'):
            if (
                scale := parse_rating_value(
                    maximum.get("content") or maximum.get_text(strip=True)
                )
            ) is not None and scale > 0:
                rating_metrics["scale"] = scale
        if votes := page.select_one('[itemprop="ratingCount"], [property="v:votes"]'):
            if (
                count := parse_comment_count(
                    votes.get("content") or votes.get_text(strip=True)
                )
            ) is not None:
                rating_metrics["vote_count"] = count
        if synopsis:
            details.extend(("", synopsis.get_text("\n", strip=True)))
        elif (
            meta := page.select_one('meta[property="og:description"]')
        ) and isinstance(value := meta.get("content"), str):
            details.append(value)
        contents: list[Content] = []
        if description := "\n".join(details):
            contents.append(TextContent(description))
        cover_image = None
        if is_trusted_https_url(image, self.IMAGE_DOMAINS):
            cover_image = ImageContent(
                self.downloader.download(
                    image, default_suffix=".jpg", headers={"Referer": url}
                )
            )
            contents.append(cover_image)
        return Post(
            platform=self.platform,
            url=url,
            title=title.get_text(" ", strip=True),
            author=Author(author.get_text(strip=True)) if author else None,
            cover=cover_image,
            contents=contents,
            extra={"platform_metrics": {"rating": rating_metrics}}
            if rating_metrics
            else {},
        )

    @handle(
        "douban.com/group/topic/",
        rf"(?<![\w.@/-])https?://(?:(?:www|m)\.)?douban\.com{TOPIC_PATH}"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_topic(self, searched: Match[str]) -> Post:
        """Read the opening post and preserve the order of text and images."""
        topic_id = searched["id"]
        url = f"https://www.douban.com/group/topic/{topic_id}/"
        api_url = f"https://m.douban.com/rexxar/api/v2/group/topic/{topic_id}"
        async with self.session.get(
            api_url, headers=MOBILE_PAGE_HEADERS, allow_redirects=False
        ) as response:
            if response.status != 200:
                raise ContentUnavailableError("豆瓣小组帖子暂不可访问")
            try:
                topic = json.loads(await read_page_body(response))
            except (ValueError, RecursionError) as exc:
                raise ContentUnavailableError("豆瓣小组帖子数据无效") from exc

        if (
            not isinstance(topic, dict)
            or str(topic.get("id")) != topic_id
            or not isinstance(title := topic.get("title"), str)
            or not title.strip()
        ):
            raise ContentUnavailableError("豆瓣未返回对应的小组帖子")

        share_url = topic.get("url")
        if (
            isinstance(share_url, str)
            and is_trusted_https_url(share_url, self.TOPIC_DOMAINS)
            and (route := fullmatch(self.TOPIC_PATH, urlsplit(share_url).path))
            and route["id"] == topic_id
        ):
            url = share_url
        headers = {"Referer": url}

        body = topic.get("content")
        contents = article_contents(
            body if isinstance(body, str) else "",
            url,
            self.IMAGE_DOMAINS,
            self.downloader,
            markdown=True,
        )
        photos = topic.get("photos")
        if topic.get("image_layout") == "horizontal" and isinstance(photos, list):
            images: list[ImageContent] = []
            seen = {
                item.source.url for item in contents if isinstance(item, ImageContent)
            }
            for photo in photos:
                match photo:
                    case {"image": {"large": {"url": str(image)}}} if (
                        image not in seen
                        and is_trusted_https_url(image, self.IMAGE_DOMAINS)
                    ):
                        images.append(
                            ImageContent(
                                self.downloader.download(
                                    image, default_suffix=".jpg", headers=headers
                                )
                            )
                        )
                        seen.add(image)
            if images:
                contents.append(GalleryContent(tuple(images)))

        author = None
        match topic.get("author"):
            case {"name": str(name)} as profile if name.strip():
                avatar = profile.get("avatar")
                author = Author(
                    name,
                    avatar=self.downloader.download(
                        avatar, default_suffix=".jpg", headers=headers
                    )
                    if isinstance(avatar, str)
                    and is_trusted_https_url(avatar, self.IMAGE_DOMAINS)
                    else None,
                )

        timestamp = None
        if isinstance(created := topic.get("create_time"), str):
            with suppress(ValueError):
                published = datetime.fromisoformat(created)
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone(timedelta(hours=8)))
                timestamp = int(published.timestamp())

        comments, reported_total, comment_thread = await self._initial_comments(
            "topic", url
        )
        comment_count = (
            reported_total
            if reported_total is not None
            else parse_comment_count(topic.get("comments_count"))
        )
        return Post(
            platform=self.platform,
            url=url,
            title=title,
            author=author,
            timestamp=timestamp,
            contents=contents,
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one page of Douban group topic comments by offset."""
        offset = 0 if position is None else position
        if type(offset) is not int or offset < 0:
            raise ParseException("Invalid Douban comment offset")

        url = thread.source_id
        route = fullmatch(self.TOPIC_PATH, urlsplit(url).path)
        if route is None:
            raise ParseException("Invalid Douban comment resource")
        params = {"count": str(self.cfg.collection.max_comments)}
        if offset:
            params["start"] = str(offset)
        response = await fetch_comment_json(
            self.session,
            f"https://m.douban.com/rexxar/api/v2/group/topic/{route['id']}/comments",
            params=params,
            headers=MOBILE_PAGE_HEADERS,
        )
        rows = response.get("comments")
        if not isinstance(rows, list):
            if offset != 0 or not isinstance(response.get("popular_comments"), list):
                raise ParseException("Douban did not return comment rows")
            rows = []
        next_position = offset + len(rows) if rows else None
        headers = {"Referer": url}
        comments = []
        seen_comments = set()
        sections = ("popular_comments", "comments") if offset == 0 else ("comments",)
        for section in sections:
            rows = response.get(section)
            if not isinstance(rows, list):
                continue
            for row in rows:
                match row:
                    case {
                        "id": str(comment_id),
                        "text": str(text),
                        "author": dict(user),
                    } if comment_id not in seen_comments:
                        seen_comments.add(comment_id)
                    case _:
                        continue
                avatar_url = comment_media_url(user.get("avatar"), self.IMAGE_DOMAINS)
                pictures = []
                if isinstance(photos := row.get("photos"), list):
                    for photo in photos:
                        match photo:
                            case {"image": {"large": {"url": str(source)}}} if (
                                image_url := comment_media_url(
                                    source, self.IMAGE_DOMAINS
                                )
                            ):
                                pictures.append(
                                    self.downloader.download(
                                        image_url,
                                        default_suffix=".jpg",
                                        headers=headers,
                                    )
                                )
                if not text.strip() and not pictures:
                    continue
                created_at = None
                if isinstance(created := row.get("create_time"), str):
                    with suppress(ValueError, OSError, OverflowError):
                        published = datetime.fromisoformat(created)
                        if published.tzinfo is None:
                            published = published.replace(
                                tzinfo=timezone(timedelta(hours=8))
                            )
                        created_at = int(published.timestamp())
                ref = row.get("ref_comment")
                ref_author = ref.get("author") if isinstance(ref, dict) else None
                comments.append(
                    Comment(
                        source_id=parse_comment_id(row.get("id")),
                        author=str(user.get("name") or ""),
                        contents=(
                            *((TextContent(text.strip()),) if text.strip() else ()),
                            *(ImageContent(source) for source in pictures),
                        ),
                        avatar=self.downloader.download(
                            avatar_url, default_suffix=".jpg", headers=headers
                        )
                        if avatar_url
                        else None,
                        timestamp=created_at,
                        like_count=parse_comment_count(row.get("vote_count")),
                        location=str(row.get("ip_location") or ""),
                        reply_id=parse_comment_id(ref.get("id"))
                        if isinstance(ref, dict)
                        else None,
                        reply_name=str(ref_author.get("name") or "")
                        if isinstance(ref_author, dict)
                        else "",
                    )
                )
        return Page(
            tuple(comments),
            next_position=next_position,
            total=parse_comment_count(response.get("total")),
        )
