import re
from asyncio import Lock
from collections import Counter
from random import choice
from time import monotonic
from typing import ClassVar, TypeAlias
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import msgspec
from aiohttp import ClientError, ClientTimeout
from msgspec import Struct, field

from ...config import PluginConfig
from ...constants import COMMON_HEADER, IOS_HEADER
from ...downloaders import AiohttpDownloader
from ...login.qr import QRLogin
from ...models import (
    Author,
    Comment,
    GalleryContent,
    ImageContent,
    MediaSource,
    Platform,
    Post,
    TextContent,
    VideoContent,
)
from ...utils.comments import (
    catalog_comment_body,
    comment_media_url,
    fetch_comment_json,
    parse_comment_count,
    parse_comment_id,
)
from ...utils.cookie import CookieJar
from ...utils.live_photo import live_photo
from ...utils.redirect import resolve_redirect
from ...utils.url import is_trusted_https_url
from ...utils.webpage import read_page_body
from ..base import BaseParser, ParseException, handle
from .login import KuaishouLoginProvider
from .search import COVER_DOMAINS, SHARE_PHOTO_URL, search_works


class KuaiShouParser(BaseParser):
    """快手解析器"""

    platform: ClassVar[Platform] = Platform(name="kuaishou", display_name="快手")
    PHOTO_URL = SHARE_PHOTO_URL
    PAGE_DOMAINS = ("kuaishou.com", "chenzhongtech.com", "gifshow.com")
    LIVE_VIDEO_HOSTS = ("v1-plat-fdl.wsukwai.com", "v4-plat-fdl.wsukwai.com")
    COMMENT_STICKER_HOSTS = (
        "hw2.a.kwimgs.com",
        "p66-plat.wsbkwai.com",
        "p66-plat.wskwai.com",
        "p66.a.yximgs.com",
        "tx2.a.yximgs.com",
        "ty2.a.kwimgs.com",
    )
    COMMENT_STICKER_PATTERN = re.compile(r"\[[^\[\]\r\n]+\]")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.ios_headers = {**IOS_HEADER, "Referer": "https://v.kuaishou.com/"}
        self.mycfg = config.parser.kuaishou
        self.cookiejar = CookieJar(config, self.mycfg, domain="kuaishou.com")
        login = QRLogin(config, KuaishouLoginProvider)
        self.login_flow = login.run
        self.check_login = login.check
        self._comment_device_id = f"web_{uuid4().hex}"
        self.downloader = AiohttpDownloader(
            config, headers=self.ios_headers, proxy=self.proxy
        )
        self._resources.push_async_callback(self.downloader.close)
        self.live_downloader = AiohttpDownloader(
            config,
            headers=self.ios_headers,
            proxy=self.proxy,
            trusted_hosts=self.LIVE_VIDEO_HOSTS,
        )
        self._resources.push_async_callback(self.live_downloader.close)
        self.sticker_downloader = AiohttpDownloader(
            config, proxy=self.proxy, trusted_hosts=self.COMMENT_STICKER_HOSTS
        )
        self._resources.push_async_callback(self.sticker_downloader.close)
        self._comment_sticker_urls: dict[str, str] = {}
        self._comment_stickers_refresh_at = 0.0
        self._comment_stickers_lock = Lock()

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search for Kuaishou works using the configured website session.

        Args:
            keyword: Text to search for.
            page: One-based page number.
            count: Number of candidates to seek before stopping cursor requests.

        Returns:
            Candidates whose URLs are handled by this parser.
        """
        if not (keyword := keyword.strip()) or page < 1 or count < 1:
            return []
        return await search_works(
            self.session,
            self.cookiejar,
            keyword,
            page,
            count,
            platform=self.platform,
            downloader=self.downloader,
        )

    @handle("v.kuaishou", r"v\.kuaishou\.com/[A-Za-z\d._?%&+\-=/#]+")
    @handle("kuaishou", r"(?:www\.)?kuaishou\.com/[A-Za-z\d._?%&+\-=/#]+")
    @handle("chenzhongtech", r"(?:v\.m\.)?chenzhongtech\.com/fw/[A-Za-z\d._?%&+\-=/#]+")
    @handle(
        "m.gifshow.com",
        r"(?<![\w.@/-])(?:https?://)?m\.gifshow\.com/fw/photo/[A-Za-z0-9]+/?"
        r"(?:\?[A-Za-z\d._%&+\-=/]*)?(?=$|[\s#<>\])，。！？])",
    )
    async def _parse_v_kuaishou(self, searched: re.Match[str]) -> Post:
        """Read a shared work and normalize its URL when the work ID is known."""
        url = "https://" + searched[0].removeprefix("https://").removeprefix("http://")
        real_url = await resolve_redirect(
            self.session,
            url,
            headers=self._page_headers(url),
            proxy=self.proxy,
            retries=self.cfg.network.download_retry_times,
        )
        real_url = urljoin(url, real_url)
        if not is_trusted_https_url(real_url, self.PAGE_DOMAINS):
            raise ParseException("Kuaishou redirected outside its share domains")

        # The photo endpoint exposes the same state for long and short videos.
        real_url = real_url.replace("/fw/long-video/", "/fw/photo/")

        async with self.session.get(
            real_url, headers=self._page_headers(real_url)
        ) as resp:
            if resp.status >= 400:
                raise ParseException(f"获取页面失败 {resp.status}")
            response_text = await resp.text()

        pattern = r"window\.INIT_STATE\s*=\s*(.*?)</script>"
        matched = re.search(pattern, response_text, flags=re.DOTALL)

        if not matched:
            raise ParseException("failed to parse video JSON info from HTML")

        json_str = matched.group(1).strip().removesuffix(";")
        init_state = msgspec.json.decode(json_str, type=KuaishouInitState)
        photo = next(
            (d.photo for d in init_state.values() if d.photo is not None), None
        )
        if photo is None:
            raise ParseException("window.init_state don't contains videos or pics")

        contents = []

        if video_url := photo.video_url:
            contents.append(
                VideoContent(
                    self.downloader.download(video_url, default_suffix=".mp4"),
                    cover=self.downloader.download(
                        photo.cover_url, default_suffix=".jpg"
                    )
                    if photo.cover_url
                    else None,
                    duration=(photo.duration or 0) / 1000,
                )
            )

        images: list[tuple[str, ImageContent]] = []
        atlas = photo.ext_params and photo.ext_params.atlas
        single = photo.ext_params and photo.ext_params.single
        img_urls = atlas.img_urls if atlas else []
        if atlas and img_urls:
            sizes = atlas.size
            for index, image_url in enumerate(img_urls):
                image_size = sizes[index] if len(sizes) == len(img_urls) else {}
                width, height = image_size.get("width"), image_size.get("height")
                images.append(
                    (
                        image_url,
                        ImageContent(
                            self.downloader.download(image_url, default_suffix=".jpg"),
                            dimensions=(width, height)
                            if isinstance(width, int)
                            and isinstance(height, int)
                            and min(width, height) > 0
                            else None,
                        ),
                    )
                )
        elif not video_url and (single or photo.photo_type == "SINGLE_PICTURE"):
            cover_url = next(
                (
                    cover.url
                    for cover in photo.cover_urls
                    if cover.url and is_trusted_https_url(cover.url, COVER_DOMAINS)
                ),
                None,
            )
            if cover_url:
                images.append(
                    (
                        cover_url,
                        ImageContent(
                            self.downloader.download(cover_url, default_suffix=".jpg"),
                            dimensions=(photo.width, photo.height)
                            if photo.width
                            and photo.height
                            and min(photo.width, photo.height) > 0
                            else None,
                        ),
                    )
                )

        clips = {}
        single_live = not atlas and single is not None and single.type == 3
        if images and not video_url and (atlas or single_live):
            clips = await self._fetch_live_clips(
                url, [image_url for image_url, _ in images], single_live=single_live
            )
        items = tuple(
            live_photo(self.live_downloader, clip, image)
            if (clip := clips.get(image_url))
            else image
            for image_url, image in images
        )
        if atlas and img_urls:
            music_urls = tuple(
                dict.fromkeys(
                    cdn.url
                    for cdn in atlas.music_cdn_list
                    if cdn.url and is_trusted_https_url(cdn.url, COVER_DOMAINS)
                )
            )
            soundtrack = (
                self.downloader.download(
                    music_urls[0], default_suffix=".mp3", backup_urls=music_urls[1:]
                )
                if music_urls
                else None
            )
            contents.append(GalleryContent(items, background_audio=soundtrack))
        else:
            contents.extend(items)

        author = Author(
            photo.name,
            avatar=self.downloader.download(photo.head_url, default_suffix=".jpg")
            if photo.head_url
            else None,
        )

        comments = []
        total = None
        limit = self.cfg.collection.max_comments
        if (
            limit > 0
            and photo.photo_id
            and re.fullmatch(r"[A-Za-z0-9]+", photo.photo_id)
        ):
            endpoint = "https://kph8gvfz.m.chenzhongtech.com/rest/wd/photo/comment/list"
            payload = await fetch_comment_json(
                self.session,
                endpoint,
                "POST",
                json={"photoId": photo.photo_id, "count": limit},
                headers=self._page_headers(endpoint),
                cookies={"did": self._comment_device_id},
            )
            if isinstance(rows := payload.get("rootComments"), list):
                total = parse_comment_count(payload.get("commentCount"))
                children = payload.get("subCommentsMap")
                sticker_sources: dict[str, MediaSource] = {}
                comments = [
                    comment
                    for row in rows
                    if (
                        comment := await self._read_comment(
                            row, sticker_sources, children
                        )
                    )
                    is not None
                ]
        return Post(
            platform=self.platform,
            source_id=photo.photo_id,
            url=f"{self.PHOTO_URL}{photo.photo_id}"
            if photo.photo_id and re.fullmatch(r"[A-Za-z0-9]+", photo.photo_id)
            else None,
            title=photo.caption,
            author=author,
            contents=contents,
            timestamp=photo.timestamp // 1000,
            comments=comments,
            comment_count=total,
        )

    async def _fetch_live_clips(
        self, share_url: str, image_urls: list[str], *, single_live: bool
    ) -> dict[str, str]:
        share_url = urlsplit(share_url)._replace(query="", fragment="").geturl()
        try:
            async with self.session.get(
                "https://api.bugpk.com/api/ksjx",
                params={"url": share_url},
                headers=self.ios_headers,
                allow_redirects=False,
                timeout=ClientTimeout(total=8),
            ) as response:
                if response.status != 200:
                    return {}
                payload = msgspec.json.decode(await read_page_body(response))
        except (ClientError, TimeoutError, msgspec.DecodeError, ParseException):
            return {}

        match payload:
            case {
                "code": 200 | "200",
                "data": {"type": "live", "live_photo": list(rows)},
            }:
                pass
            case _:
                return {}

        clips: dict[str, str | None] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            video = row.get("video")
            if not (
                isinstance(video, str)
                and is_trusted_https_url(video, self.LIVE_VIDEO_HOSTS)
                and urlsplit(video).hostname in self.LIVE_VIDEO_HOSTS
            ):
                continue
            # The API can omit the still URL for a confirmed single Live Photo.
            if single_live and len(rows) == 1:
                return {image_urls[0]: video}
            image = row.get("image")
            if not isinstance(image, str):
                continue
            # Bugpk also returns HTTP image identifiers. Only use their CDN paths.
            if image.startswith("http://"):
                image = "https://" + image.removeprefix("http://")
            if is_trusted_https_url(image, COVER_DOMAINS):
                path = urlsplit(image).path.lstrip("/")
                clips[path] = video if path not in clips else None

        # Match assets across CDN mirrors without assuming matching array positions.
        image_paths = [urlsplit(url).path.lstrip("/") for url in image_urls]
        path_counts = Counter(image_paths)
        return {
            url: video
            for url, path in zip(image_urls, image_paths, strict=True)
            if path and path_counts[path] == 1 and (video := clips.get(path))
        }

    async def _read_comment(
        self,
        row: object,
        sticker_sources: dict[str, MediaSource],
        children: object = None,
    ) -> Comment | None:
        match row:
            case {"content": str(text), "author_name": str(name)} if text.strip():
                pass
            case _:
                return None
        text = text.strip()
        body = ()
        if tokens := set(self.COMMENT_STICKER_PATTERN.findall(text)):
            body = catalog_comment_body(
                text,
                tokens,
                await self._get_comment_sticker_urls(),
                self.sticker_downloader,
                sticker_sources,
            )
        avatar = comment_media_url(
            row.get("headurl"),
            (*self.PAGE_DOMAINS, "kwai.net", "yximgs.com", "kwimgs.com"),
        )
        timestamp = parse_comment_count(row.get("timestamp"))
        group = (
            children.get(str(row.get("comment_id")))
            if isinstance(children, dict)
            else None
        )
        replies = group.get("subComments") if isinstance(group, dict) else None
        parsed_replies = (
            [
                comment
                for child in replies
                if (comment := await self._read_comment(child, sticker_sources))
                is not None
            ]
            if isinstance(replies, list)
            else []
        )
        return Comment(
            source_id=parse_comment_id(row.get("commentId") or row.get("comment_id")),
            author=name,
            contents=body or (TextContent(text),),
            avatar=self.downloader.download(avatar, default_suffix=".jpg")
            if avatar
            else None,
            timestamp=timestamp // 1000 if timestamp is not None else None,
            like_count=parse_comment_count(row.get("likedCount")),
            reply_count=parse_comment_count(row.get("subCommentCount")),
            location=str(row.get("authorArea") or ""),
            replies=tuple(parsed_replies),
        )

    async def _get_comment_sticker_urls(self) -> dict[str, str]:
        async with self._comment_stickers_lock:
            if monotonic() < self._comment_stickers_refresh_at:
                return self._comment_sticker_urls

            payload = await fetch_comment_json(
                self.session,
                "https://www.kuaishou.com/graphql",
                "POST",
                json={
                    "operationName": "visionBaseEmoticons",
                    "query": "query visionBaseEmoticons { visionBaseEmoticons { iconUrls } }",
                },
                headers=COMMON_HEADER,
            )
            urls = {}
            match payload:
                case {"data": {"visionBaseEmoticons": {"iconUrls": dict(icons)}}}:
                    urls = {
                        token: url
                        for token, candidate in icons.items()
                        if (
                            url := comment_media_url(
                                candidate, self.COMMENT_STICKER_HOSTS
                            )
                        )
                    }
            self._comment_sticker_urls = urls
            self._comment_stickers_refresh_at = monotonic() + (3600 if urls else 60)
            return urls

    def _page_headers(self, url: str) -> dict[str, str]:
        if cookie := self.cookiejar.get_cookie_header_for_url(url):
            return {**self.ios_headers, "Cookie": cookie}
        return self.ios_headers


class CdnUrl(Struct):
    cdn: str
    url: str | None = None


class Atlas(Struct):
    music_cdn_list: list[CdnUrl] = field(name="musicCdnList", default_factory=list)
    cdn_list: list[CdnUrl] = field(name="cdnList", default_factory=list)
    size: list[dict] = field(name="size", default_factory=list)
    img_route_list: list[str] = field(name="list", default_factory=list)

    @property
    def img_urls(self):
        if len(self.cdn_list) == 0 or len(self.img_route_list) == 0:
            return []
        cdn = choice(self.cdn_list).cdn
        return [f"https://{cdn}/{url.lstrip('/')}" for url in self.img_route_list]


class SinglePicture(Struct):
    type: int | None = None


class ExtParams(Struct):
    atlas: Atlas | None = None
    single: SinglePicture | None = None


class Photo(Struct):
    caption: str
    timestamp: int
    photo_id: str | None = field(default=None, name="photoId")
    photo_type: str | None = field(default=None, name="photoType")
    width: int | None = None
    height: int | None = None
    duration: int | None = None
    user_name: str = field(default="未知用户", name="userName")
    head_url: str | None = field(default=None, name="headUrl")
    cover_urls: list[CdnUrl] = field(name="coverUrls", default_factory=list)
    main_mv_urls: list[CdnUrl] | None = field(name="mainMvUrls", default=None)
    ext_params: ExtParams | None = None

    @property
    def name(self) -> str:
        return self.user_name.replace("\u3164", "").strip()

    @property
    def cover_url(self):
        return choice(self.cover_urls).url if len(self.cover_urls) != 0 else None

    @property
    def video_url(self):
        return choice(self.main_mv_urls).url if self.main_mv_urls else None


class TusjohData(Struct):
    result: int
    photo: Photo | None = None


KuaishouInitState: TypeAlias = dict[str, TusjohData]
