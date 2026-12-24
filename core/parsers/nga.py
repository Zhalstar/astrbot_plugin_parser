import asyncio
import json
import random
import re
import time
from functools import partial
from html import unescape
from pathlib import Path
from typing import Any, ClassVar

from aiohttp import ClientError
from bs4 import BeautifulSoup, Tag
from yarl import URL

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..constants import COMMON_HEADER
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, LoginRequiredError, ParseException
from ..models import (
    Author,
    Comment,
    CommentThread,
    ImageContent,
    MediaSource,
    Post,
    TextContent,
)
from ..utils.comments import comment_media_url, parse_comment_count, parse_comment_id
from ..utils.cookie import CookieJar
from .base import BaseParser, Platform, handle


class NGAParser(BaseParser):
    """NGA 解析器"""

    platform: ClassVar[Platform] = Platform(name="nga", display_name="NGA")
    BASE_URL: ClassVar[str] = "https://bbs.nga.cn"
    ATTACHMENTS_URL: ClassVar[str] = "https://img.nga.cn/attachments"
    AVATAR_HOSTS: ClassVar[tuple[str, ...]] = ("img.nga.cn", "img4.nga.cn")
    DEFAULT_SEARCH_FID: ClassVar[str] = "7"
    SEARCH_BOARD_PAGES: ClassVar[int] = 3

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.headers = COMMON_HEADER.copy()
        self.mycfg = config.parser.nga
        self.headers.update(
            {
                "Referer": f"{self.BASE_URL}/",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "keep-alive",
                "Upgrade-Insecure-Requests": "1",
            }
        )
        self.cookiejar = CookieJar(config, self.mycfg, domain="bbs.nga.cn")
        if self.cookiejar.cookies_str:
            self.headers["cookie"] = self.cookiejar.cookies_str
        self.downloader = AiohttpDownloader(
            config, headers={"Referer": f"{self.BASE_URL}/"}, proxy=self.proxy
        )
        self._resources.push_async_callback(self.downloader.close)
        self.avatar_downloader = AiohttpDownloader(
            config,
            headers={"Referer": f"{self.BASE_URL}/"},
            proxy=self.proxy,
            trusted_hosts=self.AVATAR_HOSTS,
        )
        self._resources.push_async_callback(self.avatar_downloader.close)

    @classmethod
    def nga_url(cls, tid: str | int) -> str:
        """Build the canonical URL for a thread."""
        return f"{cls.BASE_URL}/read.php?tid={tid}"

    async def _fetch_page(self, url: URL) -> str:
        try:
            for attempt in range(2):
                async with self.session.get(
                    str(url), headers=self.headers, allow_redirects=True
                ) as response:
                    status = response.status
                    text = await response.text(encoding="gb18030", errors="replace")
                if status == 200:
                    return text
                if status != 403:
                    raise ParseException(f"NGA returned HTTP {status}")
                if attempt == 0 and (
                    cookie := re.search(
                        r"document\.cookie\s*=\s*['\"]guestJs=([^;'\"]+)", text
                    )
                ):
                    self.session.cookie_jar.update_cookies(
                        {"guestJs": cookie.group(1)}, response_url=url
                    )
                    await asyncio.sleep(0.3)
                    url = url.update_query(rand=random.randint(0, 999))
                    continue
                break
        except (ClientError, TimeoutError) as exc:
            raise ParseException(f"NGA request failed: {exc}") from exc
        raise LoginRequiredError("NGA denied access to this page")

    async def _fetch_data(self, url: URL) -> dict[str, Any]:
        try:
            payload = json.loads(await self._fetch_page(url), strict=False)
        except (ValueError, RecursionError) as exc:
            raise ParseException("NGA returned invalid JSON") from exc
        if not isinstance(payload, dict) or payload.get("error"):
            raise ParseException("NGA did not return forum data")
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _rows(value: Any) -> list[dict[str, Any]]:
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
        return []

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Find matching titles in the first pages of a board.

        Args:
            keyword: Search phrase, optionally prefixed by a board as fid:<id>.
            page: One-based page of matching results.
            count: Number of matches to seek before stopping board requests.

        Returns:
            Matching thread links in board order.
        """
        keyword = keyword.strip()
        fid = self.DEFAULT_SEARCH_FID
        if keyword.casefold().startswith("fid:"):
            parts = keyword.split(maxsplit=1)
            fid = parts[0][4:]
            if len(parts) != 2 or not re.fullmatch(r"-?[0-9]+", fid):
                return []
            keyword = parts[1]
        if not keyword or page < 1 or count < 1:
            return []

        board = URL(f"{self.BASE_URL}/thread.php").with_query(fid=fid)
        if (
            not self.cookiejar.cookies_str
            and "guestJs" not in self.session.cookie_jar.filter_cookies(board)
        ):
            await self._fetch_page(board)

        keyword = keyword.casefold()
        result_page = 1
        seen = set()
        results = []
        for board_page in range(1, self.SEARCH_BOARD_PAGES + 1):
            try:
                data = await self._fetch_data(
                    board.update_query(page=board_page, __output=8)
                )
            except ParseException:
                if board_page == 1:
                    raise
                break
            rows = self._rows(data.get("__T"))
            if not rows:
                break
            for row in rows:
                tid = str(row.get("tid") or "")
                title = unescape(str(row.get("subject") or "")).strip()
                if not tid.isascii() or not tid.isdecimal() or tid in seen:
                    continue
                if keyword not in title.casefold():
                    continue
                seen.add(tid)
                results.append(
                    Post(
                        platform=self.platform,
                        contents=None,
                        source_id=tid,
                        title=title,
                        url=self.nga_url(tid),
                        author=Author(author)
                        if (author := unescape(str(row.get("author") or "")))
                        else None,
                    )
                )
            if len(results) >= count:
                if result_page == page:
                    return results
                result_page += 1
                results.clear()
        return results if result_page == page else []

    @handle("ngabbs.com", r"tid=(?P<tid>\d+)")
    @handle("nga.178.com", r"tid=(?P<tid>\d+)")
    @handle("bbs.nga.cn", r"tid=(?P<tid>\d+)")
    async def _parse(self, searched: re.Match[str]) -> Post:
        tid = searched.group("tid")
        url = self.nga_url(tid)
        html = await self._fetch_page(URL(url))
        soup = BeautifulSoup(html, "html.parser")

        title_tag = soup.find(id="postsubject0")
        content_tag = soup.find(id="postcontent0")
        if title_tag is None and content_tag is None:
            if "\u767b\u5f55" in soup.get_text():
                raise LoginRequiredError("NGA requires login to view this thread")
            raise ParseException("NGA returned no thread content")
        title = title_tag.get_text(strip=True) if isinstance(title_tag, Tag) else ""

        # 提取作者 - 先从 postauthor0 标签提取 uid，再从 JavaScript 中查找用户名
        author = None
        uid = None
        author_tag = soup.find(id="postauthor0")
        if author_tag and isinstance(author_tag, Tag):
            # 从 href 属性中提取 uid: href="nuke.php?func=ucp&uid=24278093"
            href = author_tag.get("href", "")
            uid_match = re.search(r"[?&]uid=(\d+)", str(href))
            if uid_match:
                uid = uid_match.group(1)
                # 从 JavaScript 的 commonui.userInfo.setAll() 中查找对应用户名
                script_pattern = r"commonui\.userInfo\.setAll\s*\(\s*(\{.*?\})\s*\)"
                script_match = re.search(script_pattern, html, re.DOTALL)
                if script_match:
                    try:
                        user_info_json = script_match.group(1)
                        user_info = json.loads(user_info_json)
                        # 使用提取的 uid 查找用户名
                        if uid in user_info:
                            author = user_info[uid].get("username")
                    except (json.JSONDecodeError, KeyError):
                        # JSON 解析失败或数据结构不符合预期,保持 author 为 None
                        pass
        author = (
            Author(
                author,
                source_id=uid,
                profile_url=f"{self.BASE_URL}/nuke.php?func=ucp&uid={uid}"
                if uid
                else None,
            )
            if author
            else None
        )
        # 提取时间 - 从第一个帖子的 postdate0
        timestamp = None
        time_tag = soup.find(id="postdate0")
        if time_tag and isinstance(time_tag, Tag):
            timestr = time_tag.get_text(strip=True)
            timestamp = int(time.mktime(time.strptime(timestr, "%Y-%m-%d %H:%M")))

        # 提取文本 - postcontent0
        text = ""
        contents = []
        if content_tag and isinstance(content_tag, Tag):
            text = content_tag.get_text("\n", strip=True)
            # Collect images before cleaning the BBCode.
            img_urls: list[str] = re.findall(r"\[img\](.*?)\[/img\]", text)
            normalized_urls = []
            for u in img_urls:
                if u.startswith("./"):
                    normalized_urls.append(self.ATTACHMENTS_URL + u[1:])
                elif u.startswith("http://") or u.startswith("https://"):
                    normalized_urls.append(u)
                else:
                    normalized_urls.append(f"{self.ATTACHMENTS_URL}/{u.lstrip('/')}")
            contents.extend(
                [
                    ImageContent(self.downloader.download(url, default_suffix=".jpg"))
                    for url in normalized_urls
                ]
            )
            text = self.clean_nga_text(text)

        if text:
            contents.insert(0, TextContent(text))

        page = URL(searched.string).query.get("page", "1")
        if not re.fullmatch(r"[1-9][0-9]*", page):
            page = "1"
        comments, comment_count, comment_thread = await self._initial_comments(
            "thread", str(URL(url).update_query(page=page))
        )
        return Post(
            platform=self.platform,
            source_id=tid,
            title=title,
            url=url,
            author=author,
            contents=contents,
            timestamp=timestamp,
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read a full page of replies, starting at the linked page."""
        url = URL(thread.source_id)
        page = parse_comment_count(
            url.query.get("page") if position is None else position
        )
        if not page:
            raise ParseException("Invalid NGA comment page")
        data = await self._fetch_data(url.update_query(page=page, __output=8))
        raw_rows = data.get("__R")
        if not isinstance(raw_rows, (dict, list)):
            raise ParseException("NGA did not return comment rows")

        users = data.get("__U")
        users = users if isinstance(users, dict) else {}
        topic = data.get("__T")
        count = (
            parse_comment_count(topic.get("replies"))
            if isinstance(topic, dict)
            else None
        )
        comments = []
        avatars: dict[str, MediaSource] = {}
        rows = self._rows(raw_rows)
        for row in rows:
            replies = []
            for child in self._rows(row.get("comment")):
                if reply := self._comment(child, users, avatars):
                    replies.append(reply)
            if str(row.get("lou")) == "0":
                comments.extend(replies)
            elif comment := self._comment(row, users, avatars, replies=tuple(replies)):
                comments.append(comment)
        has_replies = any(str(row.get("lou")) != "0" for row in rows)
        return Page(
            tuple(comments),
            next_position=page + 1 if has_replies else None,
            total=count,
        )

    def _comment(
        self,
        row: dict[str, Any],
        users: dict[str, Any],
        avatars: dict[str, MediaSource],
        *,
        replies: tuple[Comment, ...] = (),
    ) -> Comment | None:
        content = unescape(str(row.get("content") or ""))
        pictures = []
        for url in re.findall(r"\[img\](.*?)\[/img\]", content):
            if url.startswith("./"):
                url = self.ATTACHMENTS_URL + url[1:]
            if image_url := comment_media_url(url, ("nga.cn", "ngabbs.com")):
                pictures.append(
                    self.downloader.download(image_url, default_suffix=".jpg")
                )
        text = self.clean_nga_text(re.sub(r"<br\s*/?>", "\n", content, flags=re.I))
        if not text and not pictures and not replies:
            return None
        uid = str(row.get("authorid") or "")
        user = users.get(uid)
        name = user.get("username") if isinstance(user, dict) else None
        avatar = None
        if uid.isascii() and uid.isdecimal() and uid != "0":
            avatar = avatars.get(uid)
            if avatar is None:
                raw_avatar = user.get("avatar") if isinstance(user, dict) else None
                avatar = MediaSource(
                    partial(self._load_comment_avatar, uid, raw_avatar)
                )
                avatars[uid] = avatar
        return Comment(
            author=unescape(
                str(name or (f"UID {uid}" if uid.isdecimal() else "匿名用户"))
            ),
            contents=(
                *((TextContent(text),) if text else ()),
                *(ImageContent(source) for source in pictures),
            ),
            source_id=parse_comment_id(row.get("pid")),
            timestamp=parse_comment_count(row.get("postdatetimestamp")),
            like_count=parse_comment_count(row.get("score")),
            avatar=avatar,
            replies=replies,
        )

    async def _load_comment_avatar(self, uid: str, avatar: object) -> Path:
        # NGA may append additional avatars to the first URL.
        image = avatar.split("|", 1)[0].strip() if isinstance(avatar, str) else ""
        url = comment_media_url(image, self.AVATAR_HOSTS)
        if not url:
            data = await self._fetch_data(
                URL(f"{self.BASE_URL}/nuke.php").with_query(
                    __lib="ucp", __act="get_avatar", uid=uid, __output=8
                )
            )
            value = data.get("0")
            image = value.split("|", 1)[0].strip() if isinstance(value, str) else ""
            url = comment_media_url(image, self.AVATAR_HOSTS)
        if not url:
            raise ContentUnavailableError("NGA did not provide an avatar")
        return await self.avatar_downloader.download(url, default_suffix=".jpg")

    @staticmethod
    def clean_nga_text(text: str) -> str:
        rules: list[tuple[str, str, int]] = [
            # 移除图片标签（完整和不完整的）
            (r"\[img\][^\[\]]*\[/img\]", "", 0),
            (r"\[img\][^\[\]]*", "", 0),
            # 处理URL标签，保留链接文本
            (r"\[url=[^\]]*\]([^\[]*?)\[/url\]", r"\1", 0),
            (r"\[url\]([^\[]*?)\[/url\]", r"\1", 0),
            # 移除引用标签
            (r"\[quote\].*?\[/quote\]", "", re.DOTALL),
            # 处理格式标签，保留文本内容（b, i, u）
            (r"\[(b|i|u)\](.*?)\[/\1\]", r"\2", re.DOTALL),
            # 处理带属性的格式标签（color, size）
            (r"\[(color|size)=[^\]]*\](.*?)\[/\1\]", r"\2", re.DOTALL),
            # 移除其他未配对的标签
            (r"\[[^]]+\]", "", 0),
            # 清理空白字符
            (r"\n{3,}", "\n\n", 0),  # 多个换行符压缩为两个
            (r"[ \t]+", " ", 0),  # 多个空格/制表符压缩为一个空格
            (r"\n\s+\n", "\n\n", 0),  # 清理空行中的空白字符
        ]

        for rule in rules:
            pattern, replacement, flags = rule[0], rule[1], rule[2]
            text = re.sub(pattern, replacement, text, flags=flags)

        return text.strip()
