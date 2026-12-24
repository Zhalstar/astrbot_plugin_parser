"""Search and parse public Hupu threads."""

import json
from hashlib import md5
from html import unescape
from re import Match, fullmatch
from typing import ClassVar
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..downloaders import AiohttpDownloader, YtDlpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import (
    Author,
    Comment,
    CommentThread,
    ImageContent,
    Platform,
    Post,
    VideoContent,
)
from ..utils.article import article_contents
from ..utils.comments import (
    comment_media_url,
    fetch_comment_json,
    html_comment_content,
    parse_comment_count,
    parse_comment_id,
)
from ..utils.media_files import generate_file_name
from ..utils.url import is_trusted_https_url
from ..utils.webpage import MOBILE_PAGE_HEADERS, fetch_public_page, read_page_body
from .base import BaseParser, handle


class HupuParser(BaseParser):
    """Read the main post from the public thread page state."""

    platform: ClassVar[Platform] = Platform("hupu", "虎扑")
    SEARCH_URL = "https://m.hupu.com/api/v2/search2"
    THREAD_ID = r"(?P<id>[1-9]\d{0,19})(?:_\d+)?(?:\.html)?"
    MEDIA_DOMAINS = ("hupu.com", "hoopchina.com.cn")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(config, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)
        self.ytdlp = YtDlpDownloader(config, proxy=self.proxy)

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search public Hupu threads through the mobile website.

        Args:
            keyword: Text to search for.
            page: One-based page from the upstream search.
            count: Requested batch size. Hupu returns its default page size.

        Returns:
            Public thread candidates in the order returned by Hupu.

        Raises:
            ContentUnavailableError: The search response failed or was invalid.
        """
        keyword = keyword.strip()
        if not keyword or count <= 0:
            return []
        async with self.session.get(
            self.SEARCH_URL,
            params={
                "keyword": keyword,
                "puid": 0,
                "type": "posts",
                "topicId": 0,
                "page": max(page, 1),
            },
            headers=MOBILE_PAGE_HEADERS,
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ContentUnavailableError("虎扑搜索暂不可用")
            try:
                payload = json.loads(await read_page_body(response))
            except (ValueError, RecursionError) as exc:
                raise ContentUnavailableError("虎扑搜索数据无效") from exc

        match payload:
            case {"status": "200" | 200, "data": {"result": None}}:
                return []
            case {"status": "200" | 200, "data": {"result": {"data": list(rows)}}}:
                pass
            case _:
                raise ContentUnavailableError("虎扑搜索暂不可用")

        results: dict[str, Post] = {}
        for row in rows:
            match row:
                case {"id": int() | str() as post_id, "title": str(title)}:
                    post_id = str(post_id)
                case _:
                    continue
            if (
                post_id in results
                or not fullmatch(r"[1-9][0-9]{0,19}", post_id)
                or row.get("display_type", "threads") != "threads"
            ):
                continue

            title = (
                BeautifulSoup(title, "html.parser").get_text()
                if "<" in title
                else unescape(title)
            ).strip()
            if not title:
                continue

            author = row.get("username")
            forum = row.get("forum_name")
            thumbnail = row.get("picture")
            url = f"https://bbs.hupu.com/{post_id}.html"
            results[post_id] = Post(
                platform=self.platform,
                contents=None,
                source_id=post_id,
                title=title,
                url=url,
                author=Author(author.strip())
                if isinstance(author, str) and author.strip()
                else None,
                summary=forum.strip() if isinstance(forum, str) else "",
                cover=ImageContent(
                    self.downloader.download(
                        thumbnail, default_suffix=".jpg", headers={"Referer": url}
                    )
                )
                if isinstance(thumbnail, str)
                and is_trusted_https_url(thumbnail, self.MEDIA_DOMAINS)
                else None,
            )
        return list(results.values())

    @handle(
        "hupu.com/",
        rf"(?<![\w.@/-])https?://(?:bbs\.hupu\.com/|m\.hupu\.com/bbs(?:-share)?/){THREAD_ID}"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_thread(self, searched: Match[str]) -> Post:
        """Extract the public main post, images and direct video attachments.

        Args:
            searched: The matched desktop or mobile Hupu thread URL.

        Returns:
            The public main post and deferred media.
        """
        thread_id = searched["id"]
        url = f"https://bbs.hupu.com/{thread_id}.html"
        html, final_url = await fetch_public_page(
            self.session,
            f"https://m.hupu.com/bbs/{thread_id}.html",
            ("bbs.hupu.com", "m.hupu.com"),
            headers=MOBILE_PAGE_HEADERS,
        )
        final = urlsplit(final_url)
        route = fullmatch(rf"/(?:bbs/)?{self.THREAD_ID}", final.path)
        if route is None or route["id"] != thread_id:
            raise ContentUnavailableError("虎扑链接未指向同一个主帖")
        state = BeautifulSoup(html, "html.parser").select_one("script#__NEXT_DATA__")
        if state is None or not state.string:
            raise ContentUnavailableError("虎扑主帖正文不可访问")
        props = json.loads(state.string).get("props") or {}
        page_props = props.get("pageProps") or {}
        thread = (page_props.get("detail") or {}).get("thread") or {}
        avatar_url = None
        mobile_video = {}
        if not thread:
            mobile = (page_props.get("threadData") or {}).get("data") or {}
            info = page_props.get("threadInfo") or {}
            basic = mobile.get("basicInfo") or {}
            thread = (info.get("t_detail") or {}).copy()
            if not basic or str(thread.get("tid")) != str(basic.get("tid")):
                raise ContentUnavailableError("虎扑主帖标识不一致")
            thread["status"] = basic.get("status")
            thread["visibleRange"] = mobile.get("visibleRange")
            mobile_author = info.get("t_author") or {}
            thread["author"] = {
                "puname": mobile_author.get("username"),
                "header": mobile_author.get("header"),
            }
            match mobile.get("moduleConfigList"):
                case {"user": {"moduleContent": {"header": str(header)}}}:
                    avatar_url = comment_media_url(header, self.MEDIA_DOMAINS)
            mobile_video = mobile.get("video_info") or {}
        if (
            str(thread.get("tid")) != thread_id
            or str(thread.get("status", 0)) != "0"
            or thread.get("visibleRange") not in (None, "", "ALL_SEE")
            or any(
                thread.get(key) in (True, 1, "1", "true")
                for key in (
                    "isAudit",
                    "isHidden",
                    "isDelete",
                    "isSelfDelete",
                    "hidePost",
                )
            )
        ):
            raise ContentUnavailableError("虎扑主帖不存在或无法公开访问")
        body = BeautifulSoup(thread.get("content") or "", "html.parser")
        contents = article_contents(
            body, url, self.MEDIA_DOMAINS, self.downloader, markdown=True
        )
        videos = [
            (thread.get("video"), thread.get("videoCover")),
            (mobile_video.get("url"), mobile_video.get("cover"))
            if isinstance(mobile_video, dict)
            else (None, None),
        ]
        videos.extend(
            (
                tag.get("src")
                or tag.get("data-src")
                or (source.get("src") if (source := tag.find("source")) else None),
                tag.get("poster"),
            )
            for tag in body.find_all("video")
        )
        seen: set[str] = set()
        for source, poster in videos:
            if not isinstance(source, str) or not source:
                continue
            video_url = urljoin(url, source)
            if video_url.startswith("http://"):
                video_url = "https://" + video_url.removeprefix("http://")
            if video_url in seen or not is_trusted_https_url(
                video_url, self.MEDIA_DOMAINS
            ):
                continue
            video_path = urlsplit(video_url).path.lower()
            if video_path.endswith(".m3u8"):
                video = self.ytdlp.download_hls_video(
                    video_url, video_name=generate_file_name(video_url, ".mp4")
                )
            elif video_path.endswith(".mp4"):
                video = self.downloader.download(
                    video_url, default_suffix=".mp4", headers={"Referer": url}
                )
            else:
                continue
            seen.add(video_url)
            cover = urljoin(url, poster) if isinstance(poster, str) else ""
            contents.append(
                VideoContent(
                    video,
                    cover=self.downloader.download(
                        cover, default_suffix=".jpg", headers={"Referer": url}
                    )
                    if is_trusted_https_url(cover, self.MEDIA_DOMAINS)
                    else None,
                )
            )

        if not contents:
            raise ContentUnavailableError("虎扑主帖未返回正文或可用媒体")
        title = unescape(thread.get("title") or "")
        author_data = thread.get("author") or {}
        author = None
        if name := author_data.get("puname"):
            avatar_url = avatar_url or comment_media_url(
                author_data.get("header"), self.MEDIA_DOMAINS
            )
            author = Author(
                name,
                avatar=self.downloader.download(
                    avatar_url, default_suffix=".jpg", headers={"Referer": final_url}
                )
                if avatar_url
                else None,
            )
        created = str(thread.get("createdAt") or "")
        comments, comment_count, comment_thread = await self._initial_comments(
            "thread", thread_id
        )
        return Post(
            platform=self.platform,
            source_id=thread_id,
            url=url,
            title=title,
            author=author,
            timestamp=(
                int(created) // (1000 if len(created) > 10 else 1)
                if created.isdecimal()
                else None
            ),
            contents=contents,  # type: ignore
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one page of Hupu replies in score order."""
        page = 1 if position is None else position
        if type(page) is not int or page < 1:
            raise ParseException("Invalid Hupu comment page")

        url = f"https://bbs.hupu.com/{thread.source_id}.html"
        params = {
            "fid": "",
            "tid": thread.source_id,
            "order": "score",
            "page": str(page),
        }
        query = "&".join(f"{key}={params[key]}" for key in sorted(params))
        signature = md5(
            f"{query}HUPU_SALT_AKJfoiwer394Jeiow4u309".encode(),
            usedforsecurity=False,
        ).hexdigest()
        payload = await fetch_comment_json(
            self.session,
            "https://bbs.mobileapi.hupu.com/1/7.5.51/threads/getsThreadPostList",
            params={**params, "sign": signature},
            headers=MOBILE_PAGE_HEADERS,
        )
        match payload:
            case {"data": {"result": {"list": list(rows)}}}:
                pass
            case _:
                raise ParseException("Hupu did not return comment rows")

        comments = []
        for row in rows:
            match row:
                case {"content": str(html), "userName": str(name)}:
                    contents = html_comment_content(
                        html, url, self.MEDIA_DOMAINS, self.downloader
                    )
                    if not contents:
                        continue
                    avatar = comment_media_url(row.get("userImg"), self.MEDIA_DOMAINS)
                    comments.append(
                        Comment(
                            author=name,
                            contents=contents,
                            source_id=parse_comment_id(row.get("pid")),
                            avatar=self.downloader.download(
                                avatar, default_suffix=".jpg"
                            )
                            if avatar
                            else None,
                            timestamp=parse_comment_count(row.get("create_time")),
                            like_count=parse_comment_count(row.get("light_count")),
                            location=str(row.get("location") or ""),
                        )
                    )
        return Page(tuple(comments), next_position=page + 1 if rows else None)
