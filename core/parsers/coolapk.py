"""Parse public Coolapk feed posts."""

import json
from re import Match, fullmatch
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientError
from bs4 import BeautifulSoup
from bs4.element import Tag

from astrbot.api import logger

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import (
    Author,
    Comment,
    Content,
    GalleryContent,
    ImageContent,
    MediaSource,
    Platform,
    Post,
    StickerContent,
    TextContent,
)
from ..utils.article import article_contents
from ..utils.comments import comment_media_url, parse_comment_id, split_comment_body
from ..utils.counts import parse_count
from ..utils.webpage import MOBILE_PAGE_HEADERS, fetch_public_page
from .base import BaseParser, handle

_FEED_URL = (
    r"(?<![\w.@/%=-])(?:https?://)?(?:www\.|m\.)?coolapk(?:1s)?\.com/feed/"
    r"(?P<id>[1-9][0-9]{0,19})/?(?=$|[\s?#<>\"'\])，。！？；、])"
)
_ORIGIN = "https://www.coolapk.com"
_PUBLIC_HOST = "www.coolapk1s.com"
_IMAGE_HOSTS = ("image.coolapk.com", "avatar.coolapk.com")
_STICKER_HOST = "static.coolapk.com"
_IMAGE_PROXY = "https://image.coolapk1s.com/proxy?"
_IMAGE_HEADERS = {**MOBILE_PAGE_HEADERS, "Referer": f"{_ORIGIN}/"}
_FEED_AUTHOR_VALUES = (True, 1, "1")


class CoolapkParser(BaseParser):
    """Read public feed details and the first page of replies."""

    platform: ClassVar[Platform] = Platform("coolapk", "酷安")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(
            config, proxy=self.proxy, trusted_hosts=(*_IMAGE_HOSTS, _STICKER_HOST)
        )
        self._resources.push_async_callback(self.downloader.close)

    @handle("coolapk.com/feed/", _FEED_URL)
    @handle("coolapk1s.com/feed/", _FEED_URL)
    async def _parse_feed(self, searched: Match[str]) -> Post:
        post_id = searched["id"]
        url = f"{_ORIGIN}/feed/{post_id}"
        public_url = f"https://{_PUBLIC_HOST}/feed/{post_id}"
        page, _ = await self._fetch_page(f"/feed/{post_id}")
        feed = page.get("feed")
        if str(page.get("id")) != post_id or not isinstance(feed, dict):
            raise ContentUnavailableError("酷安动态不存在或无法公开访问")

        contents = self._read_contents(feed, url, markdown=True)
        title = feed.get("message_title")
        title = title.strip() if isinstance(title, str) else ""
        if not contents and not title and isinstance(feed.get("title"), str):
            title = feed["title"].strip()
        if not contents and not title:
            raise ContentUnavailableError("酷安动态正文不可访问")

        author = None
        if isinstance(name := feed.get("username"), str) and name.strip():
            author = Author(
                name.strip(),
                avatar=self._media(feed.get("userAvatar")),
                source_id=parse_comment_id(feed.get("uid")),
            )
        comments = []
        if self.cfg.collection.max_comments > 0:
            try:
                replies, document = await self._fetch_page(
                    f"/reply/{post_id}", referer=public_url
                )
                if isinstance(rows := replies.get("replies"), list):
                    stickers = self._comment_stickers(document)
                    feed_avatar = author.avatar if author else None
                    comments = [
                        comment
                        for row in rows
                        if (
                            comment := self._read_comment(
                                row, url, stickers, feed_avatar=feed_avatar
                            )
                        )
                        is not None
                    ]
            except (ClientError, TimeoutError, ParseException) as exc:
                logger.debug("Coolapk replies unavailable: %s", exc)

        cover = self._media(feed.get("message_cover"))
        summary = page.get("aiSummary")
        return Post(
            platform=self.platform,
            source_id=post_id,
            url=url,
            title=title,
            summary=summary.strip() if isinstance(summary, str) else "",
            author=author,
            timestamp=parse_count(feed.get("dateline")),
            cover=ImageContent(cover) if cover else None,
            contents=contents,
            comment_count=parse_count(feed.get("replynum")),
            like_count=parse_count(feed.get("likenum")),
            share_count=parse_count(feed.get("forwardnum")),
            comments=comments,
        )

    async def _fetch_page(
        self, path: str, *, referer: str = ""
    ) -> tuple[dict[str, Any], BeautifulSoup]:
        headers = {**MOBILE_PAGE_HEADERS, "Accept": "text/html"}
        if referer:
            headers["Referer"] = referer
        html, final_url = await fetch_public_page(
            self.session,
            f"https://{_PUBLIC_HOST}{path}",
            (_PUBLIC_HOST,),
            headers=headers,
        )
        final = urlsplit(final_url)
        if final.hostname != _PUBLIC_HOST or final.path.rstrip("/") != path:
            raise ContentUnavailableError("酷安分享页跳转到其他内容")
        document = BeautifulSoup(html, "html.parser")
        script = document.find("script", id="__NEXT_DATA__")
        if script is None or script.string is None:
            raise ParseException("酷安分享页缺少正文数据")
        try:
            data = json.loads(script.string)
        except (ValueError, RecursionError) as exc:
            raise ParseException("酷安分享页返回了无效数据") from exc
        match data:
            case {"props": {"pageProps": dict() as page_props}}:
                return page_props, document
            case _:
                raise ParseException("酷安分享页返回了无效数据")

    def _comment_stickers(self, document: BeautifulSoup) -> dict[str, StickerContent]:
        stickers: dict[str, StickerContent] = {}
        for image in document.select("img[alt][src]"):
            token, source = image.get("alt"), image.get("src")
            if (
                not isinstance(token, str)
                or not fullmatch(r"\[[^\[\]\r\n]+\]", token)
                or token in stickers
                or not isinstance(source, str)
            ):
                continue
            if source.startswith(_IMAGE_PROXY):
                params = parse_qs(source.removeprefix(_IMAGE_PROXY))
                source = params.get("url", [""])[0]
            url = comment_media_url(source, (_STICKER_HOST,))
            if url is None:
                continue
            target = urlsplit(url)
            if target.hostname != _STICKER_HOST or not fullmatch(
                r"/emoticons/v[0-9]+/coolapk_emotion_[\w-]+\.png", target.path
            ):
                continue
            media = self.downloader.download(
                url, default_suffix=".png", headers=_IMAGE_HEADERS
            )
            stickers[token] = StickerContent(media, token)
        return stickers

    def _media(self, value: object) -> MediaSource | None:
        url = comment_media_url(value, _IMAGE_HOSTS)
        if url is None or urlsplit(url).hostname not in _IMAGE_HOSTS:
            return None
        return self.downloader.download(
            url, default_suffix=".jpg", headers=_IMAGE_HEADERS
        )

    def _read_contents(
        self, data: dict[str, Any], url: str, *, markdown: bool = False
    ) -> list[Content]:
        def read_inline_image(node: Tag) -> ImageContent | None:
            if node.name != "img":
                return None
            source = self._media(
                node.get("data-src") or node.get("data-original") or node.get("src")
            )
            if source is None:
                return None
            alt = node.get("alt")
            return ImageContent(source, alt=alt.strip() if isinstance(alt, str) else "")

        message = data.get("message")
        contents = article_contents(
            message if isinstance(message, str) else "",
            url,
            (),
            self.downloader,
            markdown=markdown,
            preserve_links=markdown,
            parse_special=read_inline_image,
        )
        if not isinstance(attachments := data.get("picArr"), list):
            return contents
        seen = {item.source.url for item in contents if isinstance(item, ImageContent)}
        images = []
        for attachment in attachments:
            if (source := self._media(attachment)) and source.url not in seen:
                seen.add(source.url)
                images.append(ImageContent(source))
        if len(images) == 1:
            contents.append(images[0])
        elif images:
            contents.append(GalleryContent(tuple(images)))
        return contents

    def _read_comment(
        self,
        row: object,
        url: str,
        stickers: dict[str, StickerContent],
        *,
        feed_avatar: MediaSource | None,
        parent: tuple[str | None, str] | None = None,
    ) -> Comment | None:
        if not isinstance(row, dict):
            return None
        contents = tuple(
            part
            for item in self._read_contents(row, url)
            for part in (
                split_comment_body(item.text, stickers)
                if isinstance(item, TextContent)
                else (item,)
            )
        )
        if not contents:
            return None
        source_id = parse_comment_id(row.get("id"))
        name, target = row.get("username"), row.get("rusername")
        author = name.strip() if isinstance(name, str) else ""
        reply_name = target.strip() if isinstance(target, str) else ""
        reply_id = None
        if parent is not None:
            parent_id, parent_name = parent
            if reply_name and reply_name == parent_name:
                reply_id = parent_id
        replies = ()
        author_replied = False
        if parent is None and isinstance(rows := row.get("replyRows"), list):
            author_replied = any(
                isinstance(child, dict)
                and child.get("isFeedAuthor") in _FEED_AUTHOR_VALUES
                for child in rows
            )
            replies = tuple(
                reply
                for child in rows
                if (
                    reply := self._read_comment(
                        child,
                        url,
                        stickers,
                        feed_avatar=feed_avatar,
                        parent=(source_id, author),
                    )
                )
                is not None
            )
        avatar = self._media(row.get("userAvatar"))
        if avatar is None and row.get("isFeedAuthor") in _FEED_AUTHOR_VALUES:
            avatar = feed_avatar
        return Comment(
            author=author,
            avatar=avatar,
            contents=contents,
            source_id=source_id,
            reply_id=reply_id,
            reply_name=reply_name,
            replies=replies,
            timestamp=parse_count(row.get("dateline")),
            reply_count=parse_count(row.get("replynum")),
            like_count=parse_count(row.get("likenum")),
            author_replied=author_replied,
        )
