import json
import re
from asyncio import Lock
from datetime import datetime, timedelta
from time import monotonic
from typing import ClassVar

from aiohttp import ClientError
from bs4 import BeautifulSoup

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..constants import COMMON_HEADER
from ..downloaders import AiohttpDownloader, YtDlpDownloader
from ..exception import ParseException
from ..models import (
    Author,
    Comment,
    CommentThread,
    Content,
    GalleryContent,
    ImageContent,
    MediaSource,
    Post,
    TextContent,
    VideoContent,
)
from ..utils.comments import (
    catalog_comment_body,
    comment_media_url,
    fetch_comment_json,
    parse_comment_count,
    parse_comment_id,
)
from ..utils.cookie import CookieJar
from ..utils.counts import parse_count
from ..utils.time import parse_duration
from .base import BaseParser, Platform, handle


class AcfunParser(BaseParser):
    """A站解析器"""

    platform: ClassVar[Platform] = Platform(name="acfun", display_name="A站")
    BASE_URL: ClassVar[str] = "https://www.acfun.cn"
    COMMENT_MEDIA_HOSTS: ClassVar[tuple[str, ...]] = (
        "imgs.aixifan.com",
        "tx-free-imgs.acfun.cn",
        "tx-free-imgs2.acfun.cn",
        "ali-imgs.acfun.cn",
        "tx2.a.kwimgs.com",
    )
    COMMENT_STICKER_PATTERN = re.compile(r"\[emot=acfun,[0-9]+/\]")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.headers = COMMON_HEADER.copy()
        self.mycfg = config.parser.acfun
        self.headers.update({"referer": f"{self.BASE_URL}/"})
        self.cookiejar = CookieJar(config, self.mycfg, domain="acfun.cn")
        if self.cookiejar.cookies_str:
            self.headers["cookie"] = self.cookiejar.cookies_str
        self.downloader = AiohttpDownloader(
            config, headers=self.headers, proxy=self.proxy
        )
        self.ytdlp = YtDlpDownloader(config, headers=self.headers, proxy=self.proxy)
        self._resources.push_async_callback(self.downloader.close)
        self.comment_downloader = AiohttpDownloader(
            config, proxy=self.proxy, trusted_hosts=self.COMMENT_MEDIA_HOSTS
        )
        self._resources.push_async_callback(self.comment_downloader.close)
        self._comment_sticker_urls: dict[str, str] = {}
        self._comment_stickers_refresh_at = 0.0
        self._comment_stickers_lock = Lock()

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search AcFun videos and normalize the returned items.

        Args:
            keyword: Text to search for.
            page: One-based result page.
            count: Requested batch size. AcFun returns its default page size.

        Returns:
            Search results that can be parsed by their video URLs.

        Raises:
            ParseException: The search API returned an unsuccessful response.
        """
        if count < 1:
            return []
        async with self.session.get(
            "https://www.acfun.cn/rest/pc-direct/search/video",
            params={"keyword": keyword, "pCursor": max(1, page)},
            headers=self.headers,
        ) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)

        if not isinstance(payload, dict) or payload.get("result") != 0:
            raise ParseException("AcFun video search failed")

        rows = payload.get("videoList")
        if not isinstance(rows, list):
            raise ParseException("AcFun video search returned an invalid response")

        results = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            content_id = str(row.get("contentId") or row.get("id") or "").strip()
            if not content_id:
                continue

            title = str(row.get("title") or "").strip()
            if not title:
                title = (
                    BeautifulSoup(str(row.get("emTitle") or ""), "html.parser")
                    .get_text()
                    .strip()
                )
            author = str(row.get("userName") or "").strip()
            cover = str(row.get("coverUrl") or "").strip()
            results.append(
                Post(
                    platform=self.platform,
                    contents=None,
                    source_id=content_id,
                    title=title,
                    url=f"{self.BASE_URL}/v/ac{content_id}",
                    cover=ImageContent(
                        self.downloader.download(cover, default_suffix=".jpg")
                    )
                    if cover
                    else None,
                    author=Author(author) if author else None,
                    duration=parse_duration(row.get("playDuration")),
                    view_count=parse_comment_count(row.get("viewCount")),
                )
            )
        return results

    @handle(
        "acfun.cn/communityCircle/moment",
        r"acfun\.cn/communityCircle/moment/(?P<moment_id>\d+)",
    )
    async def _parse_moment(self, searched: re.Match[str]):
        """Parse an AcFun community post.

        Args:
            searched: URL match containing the moment ID.

        Returns:
            The post metadata, text, and pictures.

        Raises:
            ParseException: The post is unavailable or does not contain content.
        """
        moment_id = searched["moment_id"]
        headers = {
            **self.headers,
            "User-Agent": "AcFun/6.79.1 (iPhone; iOS 17.0; Scale/3.00)",
            "acPlatform": "IPHONE",
        }
        async with self.session.get(
            "https://api-ipv6.app.acfun.cn/rest/app/moment/detail",
            params={"momentId": moment_id},
            headers=headers,
        ) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)

        moment = payload.get("moment") if isinstance(payload, dict) else None
        if not isinstance(moment, dict) or not moment:
            raise ParseException("无法获取 AcFun 动态，可能已删除或不可见")

        body = str(moment.get("text") or "").strip()
        image_urls = [
            url
            for image in moment.get("imgs") or []
            if isinstance(image, dict)
            and (url := image.get("expandedUrl") or image.get("originUrl"))
            and isinstance(url, str)
        ]
        if not image_urls:
            for image in moment.get("imgInfos") or []:
                thumbnail = (
                    image.get("thumbnailImage") if isinstance(image, dict) else None
                )
                if isinstance(thumbnail, dict):
                    for entry in thumbnail.get("cdnUrls") or []:
                        if (
                            isinstance(entry, dict)
                            and isinstance(url := entry.get("url"), str)
                            and url
                        ):
                            image_urls.append(url)
                            break
        if not body and not image_urls:
            raise ParseException("AcFun 动态没有可发送的内容")

        user = moment.get("user")
        author = None
        if isinstance(user, dict) and user.get("name"):
            author = Author(
                user["name"],
                avatar=self.downloader.download(avatar_url, default_suffix=".jpg")
                if (avatar_url := user.get("headUrl"))
                else None,
            )
        images = tuple(
            ImageContent(self.downloader.download(url, default_suffix=".jpg"))
            for url in dict.fromkeys(image_urls)
        )
        contents: list[Content] = []
        if body:
            contents.append(TextContent(body))
        if len(images) > 1:
            contents.append(GalleryContent(images))
        else:
            contents.extend(images)
        comments, comment_count, comment_thread = await self._initial_comments(
            "4", moment_id
        )
        return Post(
            platform=self.platform,
            url=f"https://m.acfun.cn/communityCircle/moment/{moment_id}",
            author=author,
            timestamp=self._parse_timestamp(str(moment.get("createTime") or "")),
            contents=contents,
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one AcFun comment page by page number."""
        page = 1 if position is None else position
        if type(page) is not int or page < 1:
            raise ParseException("Invalid AcFun comment page")

        payload = await fetch_comment_json(
            self.session,
            f"{self.BASE_URL}/rest/pc-direct/comment/list",
            params={
                "sourceId": thread.source_id,
                "sourceType": int(thread.kind),
                "page": page,
            },
            headers=COMMON_HEADER,
        )
        rows = payload.get("rootComments")
        if payload.get("result") != 0 or not isinstance(rows, list):
            raise ParseException("AcFun did not return comment rows")

        comments = []
        sticker_sources: dict[str, MediaSource] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            text = row.get("content")
            if not isinstance(text, str) or not (text := text.strip()):
                continue
            body = ()
            if tokens := set(self.COMMENT_STICKER_PATTERN.findall(text)):
                body = catalog_comment_body(
                    text,
                    tokens,
                    await self._get_comment_sticker_urls(),
                    self.comment_downloader,
                    sticker_sources,
                )
            timestamp = parse_comment_count(row.get("timestamp"))
            if timestamp is not None and timestamp >= 10**12:
                timestamp //= 1000
            # AcFun uses headUrl for the profile picture and avatarImage for its frame.
            avatar_candidates = []
            if isinstance(head_urls := row.get("headUrl"), list):
                avatar_candidates.extend(
                    entry.get("url") for entry in head_urls if isinstance(entry, dict)
                )
            if isinstance(avatar_info := row.get("userHeadImgInfo"), dict):
                avatar_candidates.append(avatar_info.get("thumbnailImageCdnUrl"))
            avatar_urls = list(
                dict.fromkeys(
                    url
                    for candidate in avatar_candidates
                    if (url := comment_media_url(candidate, self.COMMENT_MEDIA_HOSTS))
                )
            )
            device = row.get("deviceModel")
            comments.append(
                Comment(
                    author=str(row.get("userName") or "AcFun 用户"),
                    contents=body or (TextContent(text),),
                    source_id=parse_comment_id(row.get("commentId")),
                    timestamp=timestamp,
                    like_count=parse_comment_count(row.get("likeCount")),
                    avatar=self.comment_downloader.download(
                        avatar_urls[0],
                        default_suffix=".jpg",
                        backup_urls=tuple(avatar_urls[1:]),
                    )
                    if avatar_urls
                    else None,
                    reply_count=parse_comment_count(row.get("subCommentCount")),
                    pinned=row.get("isSticky") is True,
                    device=device.strip() if isinstance(device, str) else "",
                )
            )
        last_page = parse_comment_count(payload.get("totalPage"))
        return Page(
            tuple(comments),
            next_position=page + 1
            if rows and (last_page is None or page < last_page)
            else None,
            total=parse_comment_count(payload.get("commentCount")),
        )

    async def _get_comment_sticker_urls(self) -> dict[str, str]:
        async with self._comment_stickers_lock:
            if monotonic() < self._comment_stickers_refresh_at:
                return self._comment_sticker_urls

            payload = await fetch_comment_json(
                self.session,
                f"{self.BASE_URL}/rest/pc-direct/emotion/getUserEmotion",
                "POST",
                headers=COMMON_HEADER,
            )
            urls = {}
            packages = payload.get("emotionPackageList")
            if payload.get("result") == 0 and isinstance(packages, list):
                for package in packages:
                    if not isinstance(package, dict) or not isinstance(
                        emotions := package.get("emotions"), list
                    ):
                        continue
                    for emotion in emotions:
                        match emotion:
                            case {
                                "id": int() | str() as emotion_id,
                                "bigImageInfo": {
                                    "thumbnailImage": {
                                        "cdnUrls": [{"url": str(raw_url)}, *_]
                                    }
                                },
                            }:
                                url = comment_media_url(
                                    raw_url.removeprefix("http:"),
                                    self.COMMENT_MEDIA_HOSTS,
                                )
                                if url:
                                    urls[f"[emot=acfun,{emotion_id}/]"] = url
            self._comment_sticker_urls = urls
            self._comment_stickers_refresh_at = monotonic() + (3600 if urls else 60)
            return urls

    def _parse_timestamp(self, value: str) -> int | None:
        """Convert AcFun timestamps and relative dates using the configured timezone.

        Args:
            value: Timestamp text returned by AcFun.

        Returns:
            Unix seconds, or None if the value is unrecognized.
        """
        value = value.strip()
        now = datetime.now(self.cfg.timezone)
        if value == "刚刚":
            return int(now.timestamp())
        if match := re.fullmatch(r"(\d+)\s*(秒|分钟|小时|天)前", value):
            seconds = {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400}
            return int(now.timestamp()) - int(match[1]) * seconds[match[2]]
        if match := re.fullmatch(r"(昨天|前天)(?:\s+(\d{1,2}:\d{2}))?", value):
            date = now.date() - timedelta(days=1 if match[1] == "昨天" else 2)
            value = f"{date} {match[2]}" if match[2] else date.isoformat()
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return int(
                    datetime.strptime(value, fmt)
                    .replace(tzinfo=self.cfg.timezone)
                    .timestamp()
                )
            except ValueError:
                continue
        return None

    @handle("acfun.cn", r"(?:ac=|/ac)(?P<acid>\d+)")
    async def _parse(self, searched: re.Match[str]):
        acid = int(searched.group("acid"))
        url = f"{self.BASE_URL}/v/ac{acid}"

        (
            m3u8_url,
            title,
            description,
            author_name,
            upload_time,
            avatar_url,
            cover_url,
            dimensions,
            like_count,
            view_count,
        ) = await self.parse_video_info(url)
        author = (
            Author(
                author_name,
                avatar=self.downloader.download(avatar_url, default_suffix=".jpg")
                if avatar_url
                else None,
            )
            if author_name
            else None
        )
        video = VideoContent(
            self.ytdlp.download_hls_video(
                m3u8_url,
                video_name=f"acfun_{acid}_remuxed.mp4",
                legacy_cache_name=f"acfun_{acid}.mp4",
            ),
            cover=self.downloader.download(cover_url, default_suffix=".jpg")
            if cover_url
            else None,
            title=title,
            description=description,
            dimensions=dimensions,
        )

        comments, comment_count, comment_thread = await self._initial_comments(
            "3", str(acid)
        )
        return Post(
            platform=self.platform,
            url=url,
            title=title,
            author=author,
            timestamp=self._parse_timestamp(upload_time),
            contents=[video],
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
            like_count=like_count,
            view_count=view_count,
        )

    async def parse_video_info(
        self, url: str
    ) -> tuple[
        str,
        str,
        str,
        str,
        str,
        str,
        str,
        tuple[int, int] | None,
        int | None,
        int | None,
    ]:
        """Read the video metadata from the AcFun page.

        Args:
            url: Video page URL.

        Returns:
            Playlist URL, title, description, author, upload date, avatar, cover,
            dimensions of the selected representation, like count, and view count.
        """

        # 拼接查询参数
        url = f"{url}?quickViewId=videoInfo_new&ajaxpipe=1"

        async with self.session.get(url, headers=self.headers) as resp:
            if resp.status >= 400:
                raise ClientError(f"HTTP {resp.status}")
            raw = await resp.text()

        matched = re.search(r"window\.videoInfo =(.*?)</script>", raw)
        if not matched:
            raise ParseException("解析 acfun 视频信息失败")
        json_str = str(matched.group(1))
        json_str = json_str.replace('\\\\"', '\\"').replace('\\"', '"')
        video_info = json.loads(json_str)

        title = video_info.get("title") or ""
        description = video_info.get("description") or ""
        user = video_info.get("user") or {}
        author = user.get("name") or ""
        upload_time = str(video_info.get("createTime") or "")

        ks_play_json = video_info["currentVideoInfo"]["ksPlayJson"]
        ks_play = json.loads(ks_play_json)
        representations = ks_play["adaptationSet"][0]["representation"]
        playable = [entry for entry in representations if entry.get("url")]
        if not playable:
            raise ParseException("未找到可播放的 AcFun 视频")
        selected = playable[min(3, len(playable) - 1)]
        width, height = selected.get("width"), selected.get("height")
        dimensions = (
            (width, height)
            if isinstance(width, int)
            and isinstance(height, int)
            and min(width, height) > 0
            else None
        )
        return (
            selected["url"],
            title,
            description,
            author,
            upload_time,
            user.get("headUrl") or "",
            video_info.get("coverUrl") or "",
            dimensions,
            parse_count(video_info.get("likeCountShow")),
            parse_count(video_info.get("viewCount")),
        )
