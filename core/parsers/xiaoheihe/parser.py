"""Parse Xiaoheihe posts and game pages."""

import re
from functools import partial
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlparse

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar

from ...cache import Page, PagePosition
from ...config import PluginConfig
from ...constants import COMMON_HEADER
from ...downloaders import AiohttpDownloader, YtDlpDownloader
from ...exception import (
    ContentUnavailableError,
    DownloadException,
    LoginRequiredError,
    ParseException,
    VerificationRequiredError,
)
from ...models import (
    Author,
    Comment,
    CommentThread,
    Content,
    ImageContent,
    LivePhotoContent,
    MediaSource,
    Platform,
    Post,
    TextContent,
    VideoContent,
)
from ...utils.comments import comment_media_url, parse_comment_count, parse_comment_id
from ...utils.counts import parse_count, parse_rating_value
from ...utils.url import is_trusted_https_url
from ..base import BaseParser, handle
from . import game, post, stickers
from .constants import API_BASE_URL, POST_IMAGE_HOSTS, V4_DATA, V4_EP
from .guest_signature import guest_query
from .login import XiaoheiheLogin
from .signature import sign_path


class XiaoheiheParser(BaseParser):
    """小黑盒解析器"""

    platform: ClassVar[Platform] = Platform(name="xiaoheihe", display_name="小黑盒")
    BASE_URL: ClassVar[str] = "https://www.xiaoheihe.cn"
    GAME_COVER_HOSTS = ("heyboxbj.max-c.com", "cdn.max-c.com")
    SEARCH_PAGE_SIZE = 30

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.headers = COMMON_HEADER.copy()
        self.mycfg = config.parser.xiaoheihe
        self.headers.update(
            {
                "accept": "application/json, text/plain, */*",
                "referer": f"{self.BASE_URL}/",
                "origin": self.BASE_URL,
            }
        )
        self.login = XiaoheiheLogin(config, self.headers)
        self.login_flow = self.login.run
        self.check_login = self.login.check
        self.downloader = AiohttpDownloader(
            config, headers=self.headers, proxy=self.proxy
        )
        self._resources.push_async_callback(self.downloader.close)
        self.post_images = AiohttpDownloader(
            config,
            headers=self.headers,
            proxy=self.proxy,
            trusted_hosts=POST_IMAGE_HOSTS,
        )
        self._resources.push_async_callback(self.post_images.close)
        self.game_covers = AiohttpDownloader(
            config,
            headers=self.headers,
            proxy=self.proxy,
            trusted_hosts=self.GAME_COVER_HOSTS,
        )
        self._resources.push_async_callback(self.game_covers.close)
        self._comment_sticker_sources: dict[str, MediaSource] = {}
        self.ytdlp = YtDlpDownloader(
            config, headers=self.headers, proxy=self.proxy or None
        )

    @property
    def session(self) -> ClientSession:
        """Reuse the parsing session without storing response cookies."""
        if self._session is None or self._session.closed:
            self._session = ClientSession(
                proxy=self.proxy,
                timeout=ClientTimeout(total=self.cfg.network.common_timeout),
                cookie_jar=DummyCookieJar(),
            )
        return self._session

    @property
    def _cookie_headers(self) -> dict[str, str]:
        """Read the current Cookie header for authenticated API requests."""
        cookies = self.cfg.get_cookies(self.platform.name).strip()
        if cookies[:7].casefold() == "cookie:":
            cookies = cookies[7:].strip()
        if "\r" in cookies or "\n" in cookies:
            raise LoginRequiredError("Invalid Xiaoheihe Cookie header")
        return {"cookie": cookies} if cookies else {}

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search Xiaoheihe posts and games in the website result order.

        Args:
            keyword: Text to search for.
            page: One-based result page.
            count: Candidate display count requested by the caller.

        Returns:
            Search candidates with details not yet loaded.

        Raises:
            ParseException: The search request fails or returns invalid data.
        """
        keyword = keyword.strip()
        if not keyword or count <= 0 or page < 1:
            return []
        headers = self._cookie_headers
        # The website advances offsets by 30; chat display counts cause repeats.
        try:
            context = (
                await self._build_request_context(headers["cookie"])
                if headers
                else None
            )
            payload = await self._request_web_api(
                "/bbs/app/api/general/search/v1",
                {
                    "q": keyword,
                    "search_type": "general",
                    "offset": (page - 1) * self.SEARCH_PAGE_SIZE,
                    "limit": self.SEARCH_PAGE_SIZE,
                    "is_pull_down": 0,
                    "dw": 628,
                },
                context,
                headers,
            )
        except (ClientError, TimeoutError, RecursionError) as exc:
            raise ParseException("小黑盒搜索请求失败") from exc
        match payload.get("result"):
            case {"items": list(items)}:
                return self._search_batch(items)
            case _:
                raise ParseException("小黑盒搜索响应缺少结果列表")

    def _search_batch(self, items: list) -> list[Post]:
        results: dict[str, Post] = {}
        for item in items:
            match item:
                case {"type": "new_game_list", "info": {"game_list": list(rows)}}:
                    category = "game"
                case {"type": ("link" | "game") as category, "info": dict(info)}:
                    rows = [info]
                case _:
                    continue
            for row in rows:
                if isinstance(row, dict) and (
                    candidate := self._search_candidate(category, row)
                ):
                    results.setdefault(candidate.url, candidate)
        return list(results.values())

    def _search_candidate(self, kind: str, row: dict[str, Any]) -> Post | None:
        is_game = kind == "game"
        raw_id = (
            row.get("steam_appid") or row.get("appid") or row.get("id")
            if is_game
            else row.get("linkid")
        )
        if type(raw_id) not in (int, str):
            return None
        item_id = str(raw_id).strip()
        if item_id == "0" or not re.fullmatch(r"[0-9a-z]+", item_id):
            return None

        cover = None
        if is_game:
            game_type = row.get("game_type") or "pc"
            if not isinstance(game_type, str) or not re.fullmatch(r"[a-z]+", game_type):
                return None
            url = self._canonical_game_web_url(item_id, game_type)
            title = game.build_game_title(row)
            image = row.get("image")
            if (
                isinstance(image, str)
                and is_trusted_https_url(image, self.GAME_COVER_HOSTS)
                and urlparse(image).hostname in self.GAME_COVER_HOSTS
            ):
                cover = ImageContent(
                    self.game_covers.download(image, default_suffix=".jpg")
                )
        else:
            url = f"{self.BASE_URL}/app/bbs/link/{item_id}"
            title = next(
                (
                    value.strip()
                    for value in (row.get("title"), row.get("description"))
                    if isinstance(value, str) and value.strip()
                ),
                "小黑盒帖子",
            )
            for key in ("thumbs", "imgs", "thumb", "image"):
                images = row.get(key)
                for image in images if isinstance(images, list) else (images,):
                    if isinstance(image, str) and post.is_image_url(image):
                        cover = ImageContent(
                            self.post_images.download(image, default_suffix=".jpg")
                        )
                        break
                if cover is not None:
                    break
        return Post(
            platform=self.platform,
            source_id=item_id,
            title=post.clean_text(
                re.sub(r"</?em\b[^>]*>", "", title, flags=re.IGNORECASE)
            ),
            summary="游戏" if is_game else "社区帖子",
            url=url,
            cover=cover,
            author=None if is_game else self._build_author(row),
            timestamp=parse_count(row.get("create_at")) if not is_game else None,
            comment_count=parse_comment_count(row.get("comment_num")),
            view_count=parse_count(row.get("view_num", row.get("click"))),
            like_count=parse_count(row.get("up")),
            contents=None,
        )

    @handle(
        "xiaoheihe.cn/app/bbs/link",
        r"xiaoheihe\.cn/app/bbs/link/(?P<link_id>[0-9a-z]+)",
    )
    async def _parse_bbs_web(self, searched: re.Match[str]):
        return await self._parse_bbs_by_link_id(searched.group("link_id"))

    @handle(
        "xiaoheihe.cn/bbs/post_share",
        r"(?<![\w.@/-])(?:https?://)?(?:www\.)?xiaoheihe\.cn/bbs/post_share"
        r"\?(?:[^&#\s<>\"']*&)*?link_id=(?P<link_id>[0-9A-Za-z]+)"
        r"(?=$|[&#\s<>\"')\]，。！？])",
    )
    @handle(
        "api.xiaoheihe.cn/v3/bbs/app/api/web/share",
        r"api\.xiaoheihe\.cn/v3/bbs/app/api/web/share\?[A-Za-z0-9._%&+=/#@?;-]*link_id=(?P<link_id>[0-9a-z]+)",
    )
    async def _parse_bbs_share(self, searched: re.Match[str]):
        return await self._parse_bbs_by_link_id(searched.group("link_id"))

    @handle(
        "api.xiaoheihe.cn/game/share_game_detail",
        r"api\.xiaoheihe\.cn/game/share_game_detail\?[A-Za-z0-9._%&+=/#@?;-]*appid=(?P<appid>[0-9a-z]+)[A-Za-z0-9._%&+=/#@?;-]*game_type=(?P<game_type>[a-z]+)",
    )
    async def _parse_game_share(self, searched: re.Match[str]):
        return await self._parse_game_by_appid(
            searched.group("appid"), searched.group("game_type")
        )

    @handle(
        "xiaoheihe.cn/app/topic/game",
        r"xiaoheihe\.cn/app/topic/game/(?P<game_type>[a-z]+)/(?P<appid>[0-9a-z]+)",
    )
    async def _parse_game_web(self, searched: re.Match[str]):
        return await self._parse_game_by_appid(
            searched.group("appid"), searched.group("game_type")
        )

    async def _parse_bbs_by_link_id(self, link_id: str):
        cookie_headers = self._cookie_headers
        if cookie_headers:
            request_ctx = await self._build_request_context(cookie_headers["cookie"])
            link = await self._fetch_link_tree(link_id, request_ctx, cookie_headers)
            source_kind = "xiaoheihe_link_tree"
        else:
            link = await self._fetch_guest_link(link_id)
            source_kind = "xiaoheihe_web_view"

        title = post.clean_text(str(link.get("title") or "")) or None
        final_url = f"{self.BASE_URL}/app/bbs/link/{link_id}"
        author = self._build_author(link)

        body_contents = post.parse_body_contents(
            link.get("text"),
            final_url,
            self.post_images,
            use_original_image=getattr(self.mycfg, "use_original_image", None)
            is not False,
        )
        image_urls = [
            preview.source.url
            for item in body_contents
            if isinstance(
                preview := item.preview if isinstance(item, LivePhotoContent) else item,
                ImageContent,
            )
        ]
        video_content = self._build_video_content(link)
        if video_content is not None:
            body_contents.append(video_content)

        comments, reported_total, comment_thread = await self._initial_comments(
            "post", str(link.get("linkid") or link_id)
        )
        comment_count = (
            reported_total
            if reported_total is not None
            else parse_comment_count(link.get("comment_num"))
        )
        return Post(
            platform=self.platform,
            title=title or "",
            url=final_url,
            author=author,
            contents=body_contents,
            comments=comments,
            comment_count=comment_count,
            comment_thread=comment_thread,
            extra={
                "body_image_urls": image_urls,
                "source_kind": source_kind,
                "has_video": bool(link.get("has_video")),
                "video_url": link.get("video_url"),
            },
        )

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read one Xiaoheihe comment page with its inline replies."""
        page = 1 if position is None else position
        if type(page) is not int or page < 1:
            raise ParseException("Invalid Xiaoheihe comment page")

        limit = self.cfg.collection.max_comments
        path = "/bbs/app/link/tree/v2"
        try:
            payload = await self._request_post_api(
                path,
                params={
                    **guest_query(path, thread.source_id),
                    "page": page,
                    "limit": min(limit, 30),
                    "is_first": int(page == 1),
                    "owner_only": 0,
                    "hide_cy": 0,
                    "x_client_type": "mobile",
                    "channel": "heybox",
                    "time_zone": "Asia/Shanghai",
                },
                headers={**self.headers, "referer": "https://api.maxjia.com/"},
            )
        except (ClientError, TimeoutError, RecursionError) as exc:
            raise ParseException("Xiaoheihe comments request failed") from exc
        match payload.get("result"):
            case {"comment": {"comments": list(rows)}} as result:
                pass
            case _:
                raise ParseException("Xiaoheihe did not return comment rows")
        comments = []
        for group in rows:
            match group:
                case {"comment": [root, *replies]}:
                    if (comment := self._read_comment(root, replies)) is not None:
                        comments.append(comment)
        total = None
        match result:
            case {"link": {"stats": {"comment_num": count}}}:
                total = parse_comment_count(count)
        return Page(
            tuple(comments), next_position=page + 1 if rows else None, total=total
        )

    def _read_comment(self, row: object, replies: list | None = None) -> Comment | None:
        match row:
            case {"text": str(message), "user": dict(user)}:
                pass
            case _:
                return None
        pictures = []
        if isinstance(images := row.get("imgs"), list):
            for image in images:
                match image:
                    case {"url": str(value)} if url := comment_media_url(
                        value, POST_IMAGE_HOSTS
                    ):
                        pictures.append(
                            self.post_images.download(url, default_suffix=".jpg")
                        )
        text = post.clean_text(message)
        if not text and not pictures and not row.get("is_cy"):
            return None
        avatar = comment_media_url(
            user.get("avatar") or user.get("avatar_url"), POST_IMAGE_HOSTS
        )
        if not text and row.get("is_cy"):
            text = "插眼"
        return Comment(
            author=str(user.get("username") or ""),
            contents=(
                *stickers.comment_body(
                    text,
                    self.post_images,
                    self.cfg.temp_dir,
                    self._comment_sticker_sources,
                ),
                *(ImageContent(source) for source in pictures),
            ),
            avatar=self.post_images.download(avatar, default_suffix=".jpg")
            if avatar
            else None,
            source_id=parse_comment_id(row.get("commentid")),
            timestamp=parse_comment_count(row.get("create_at")),
            like_count=parse_comment_count(row.get("up")),
            reply_count=parse_comment_count(row.get("child_num")),
            location=str(row.get("ip_location") or ""),
            replies=tuple(
                comment
                for child in replies or ()
                if (comment := self._read_comment(child)) is not None
            ),
        )

    async def _parse_game_by_appid(self, appid: str, game_type: str):
        appid = appid.strip()
        if not appid:
            raise ParseException("无效的小黑盒游戏 appid")

        web_url = self._canonical_game_web_url(appid, game_type)
        cookie_headers = self._cookie_headers
        async with self.session.get(
            web_url,
            headers={**self.headers, **cookie_headers},
            allow_redirects=not cookie_headers,
        ) as response:
            if response.status == 401:
                raise LoginRequiredError("小黑盒游戏页需要登录")
            if response.status != 200:
                raise ContentUnavailableError(
                    f"小黑盒游戏页返回 HTTP {response.status}"
                )
            html_text = await response.text()

        # 新版页面只提供应用入口，详情由页面组件按平台载入。
        if (
            "__NUXT_DATA__" not in html_text
            and "/@heybox-spa/website/app/" in html_text
        ):
            game_root = await self._fetch_game_detail(appid, game_type, cookie_headers)
            steam_appid = (
                game.pick_steam_appid(game_root, appid)
                if game_type in ("pc", "steam")
                else None
            )
        else:
            game_root = game.extract_game_root(html_text, appid)
            steam_appid = game.pick_steam_appid(game_root, appid)
        intro_root = await self._fetch_game_intro(steam_appid) if steam_appid else {}
        if not intro_root:
            intro_root = game_root

        title = game.build_game_title(game_root)
        desc = game.build_game_desc(html_text, game_root, intro_root)
        rating = {}
        if (score := parse_rating_value(game_root.get("score"))) is not None:
            rating["value"] = score
        if isinstance(stats := game_root.get("comment_stats"), dict):
            if (votes := parse_comment_count(stats.get("score_comment"))) is not None:
                rating["vote_count"] = votes
        image_urls = game.extract_game_images(game_root, html_text)
        video_entries = game.extract_game_videos(game_root, html_text)

        text_content = TextContent(desc) if desc else None

        contents: list[Content] = []
        if image_urls:
            contents.extend(
                [
                    ImageContent(self.downloader.download(url, default_suffix=".jpg"))
                    for url in image_urls
                ]
            )
        for video_url, video_cover in video_entries:
            contents.append(self._build_video_content_from_url(video_url, video_cover))
        if text_content is not None:
            contents.append(text_content)

        return Post(
            platform=self.platform,
            title=title,
            url=web_url,
            contents=contents,
            extra={
                "body_image_urls": image_urls,
                "source_kind": "xiaoheihe_game_page",
                "game_appid": appid,
                "steam_appid": steam_appid,
                "game_type": game_type,
                **({"platform_metrics": {"rating": rating}} if rating else {}),
                "video_url": video_entries[0][0] if video_entries else None,
                "video_urls": [item[0] for item in video_entries],
            },
        )

    async def _build_request_context(self, cookie_header: str) -> dict[str, str]:
        """Resolve the account and device details for a post request.

        Args:
            cookie_header: Cookie header captured when the parse started.

        Returns:
            The account ID, device ID, and device token for the request.
        """
        try:
            cookies = SimpleCookie(cookie_header)
        except CookieError:
            raise LoginRequiredError("Invalid Xiaoheihe Cookie header") from None
        token_cookie = cookies.get("x_xhh_tokenid")
        token = token_cookie.value if token_cookie else None
        device_id = None
        if token and token.startswith("B"):
            device_id = token[1:]

        if not token:
            token, device_id = await self._fetch_xhh_tokenid()

        if not token:
            raise ParseException("获取小黑盒 x_xhh_tokenid 失败")

        return {
            "x_xhh_tokenid": token,
            "device_id": device_id or "",
            "heybox_id": cookies["heybox_id"].value if "heybox_id" in cookies else "",
        }

    @classmethod
    def _canonical_game_web_url(cls, appid: str, game_type: str) -> str:
        return (
            f"{cls.BASE_URL}/app/topic/game/{game_type.strip().lower() or 'pc'}/{appid}"
        )

    async def _fetch_xhh_tokenid(self) -> tuple[str, str | None]:
        device_id = await self._fetch_device_id()
        if not device_id:
            raise ParseException("小黑盒 deviceprofile 未返回 deviceId")
        return f"B{device_id}", device_id

    async def _fetch_device_id(self) -> str | None:
        request_body = {
            "appId": "heybox_website",
            "organization": "0yD85BjYvGFAvHaSQ1mc",
            "ep": V4_EP,
            "data": V4_DATA,
            "os": "web",
            "encode": 5,
            "compress": 2,
        }
        async with self.session.post(
            "https://fp-it.portal101.cn/deviceprofile/v4",
            json=request_body,
            headers=self.headers,
        ) as response:
            try:
                # This endpoint serves JSON as text/plain.
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise ParseException("小黑盒 deviceprofile 接口返回非 JSON") from exc
        detail = payload.get("detail") if isinstance(payload, dict) else None
        device_id = detail.get("deviceId") if isinstance(detail, dict) else None
        return str(device_id) if device_id else None

    async def _fetch_game_detail(
        self, appid: str, game_type: str, headers: dict[str, str]
    ) -> dict[str, Any]:
        if game_type in ("pc", "steam"):
            path = "/game/get_game_detail/"
            query = {"steam_appid": appid}
        else:
            path = (
                "/game/console/get_game_detail/"
                if game_type == "console"
                else "/game/mobile/get_game_detail/"
            )
            query = {"appid": appid, "platf": game_type}
        context = (
            await self._build_request_context(headers["cookie"]) if headers else None
        )
        payload = await self._request_web_api(path, query, context, headers)
        result = payload.get("result")
        if not isinstance(result, dict):
            raise ParseException("小黑盒游戏详情格式无效")
        returned_id = result.get("appid") or result.get("app_id")
        if game_type in ("pc", "steam"):
            returned_id = result.get("steam_appid") or returned_id
        if str(returned_id) != appid:
            raise ParseException("小黑盒游戏详情与所选游戏不匹配")
        return result

    async def _fetch_game_intro(self, steam_appid: int) -> dict[str, Any]:
        cookie_headers = self._cookie_headers
        async with self.session.get(
            f"{API_BASE_URL}/game/game_introduction/",
            params={"steam_appid": steam_appid, "return_json": 1},
            headers={**self.headers, **cookie_headers},
            allow_redirects=not cookie_headers,
        ) as response:
            try:
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise ParseException("小黑盒游戏简介接口返回非 JSON") from exc
        if not isinstance(payload, dict):
            return {}
        if payload.get("status") == "show_captcha":
            raise VerificationRequiredError("小黑盒游戏简介需要验证")
        if payload.get("status") == "login":
            raise LoginRequiredError("小黑盒游戏简介需要登录")
        if payload.get("status") != "ok":
            return {}
        result = payload.get("result")
        return result if isinstance(result, dict) else {}

    async def _fetch_link_tree(
        self, link_id: str, request_ctx: dict[str, str], cookie_headers: dict[str, str]
    ) -> dict[str, Any]:
        payload = await self._request_web_api(
            "/bbs/app/link/tree",
            {"link_id": link_id, "owner_only": "0", "limit": 20},
            request_ctx,
            cookie_headers,
        )
        return self._extract_link(payload.get("result"))

    async def _request_web_api(
        self,
        path: str,
        query: dict[str, str | int],
        request_ctx: dict[str, str] | None,
        cookie_headers: dict[str, str],
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "os_type": "web",
            "app": "heybox",
            "client_type": "web",
            "version": "999.0.4",
            "web_version": "3.0",
            "x_client_type": "web",
            "x_client_version": "",
            "x_app": "heybox_website",
            "x_os_type": "Windows",
            "device_info": "Chrome",
            **query,
            **sign_path(path),
        }
        cookies = None
        if request_ctx is not None:
            params["heybox_id"] = request_ctx["heybox_id"]
            params["device_id"] = request_ctx.get("device_id", "")
            cookies = {"x_xhh_tokenid": request_ctx["x_xhh_tokenid"]}
        return await self._request_post_api(
            path,
            params=params,
            cookies=cookies,
            headers={**self.headers, **cookie_headers},
        )

    async def _fetch_guest_link(self, link_id: str) -> dict[str, Any]:
        path = "/bbs/app/link/web/view"
        payload = await self._request_post_api(
            path,
            params={**guest_query(path, link_id), "return_json": 1},
            headers=self.headers,
        )
        link = self._extract_link(payload.get("result"))
        if link.get("has_video") and not link.get("video_url"):
            path = "/bbs/app/api/video/info"
            video_id = str(link.get("linkid") or link_id)
            video = await self._request_post_api(
                path,
                params={**guest_query(path, video_id), "x_client_type": "mobile"},
                headers=self.headers,
            )
            nested = video.get("result")
            link["video_url"] = video.get("video_url") or (
                nested.get("video_url") if isinstance(nested, dict) else None
            )
        return {**link, "text": link.get("content"), "user": link.get("poster")}

    async def _request_post_api(
        self,
        path: str,
        *,
        params: dict[str, str | int],
        headers: dict[str, str],
        cookies: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        async with self.session.get(
            f"{API_BASE_URL}{path}",
            params=params,
            cookies=cookies,
            headers=headers,
            allow_redirects=False,
        ) as response:
            if response.status == 401:
                raise LoginRequiredError("Xiaoheihe requires valid Cookie credentials")
            if response.status != 200:
                raise ContentUnavailableError(
                    f"小黑盒 {path} 返回 HTTP {response.status}"
                )
            try:
                payload = await response.json(content_type=None)
            except ValueError as exc:
                raise ParseException(f"小黑盒 {path} 接口返回非 JSON") from exc
        if not isinstance(payload, dict):
            raise ParseException(f"小黑盒 {path} 接口返回的数据格式无效")
        status = payload.get("status")
        if status == "login":
            raise LoginRequiredError("小黑盒需要重新登录")
        if status == "show_captcha":
            raise VerificationRequiredError("小黑盒要求完成验证码验证")
        if status != "ok":
            message = payload.get("msg")
            if isinstance(message, str) and "私密内容" in message:
                raise ContentUnavailableError(message)
            raise ParseException(f"小黑盒 {path} 请求失败: {status}")
        return payload

    def _extract_link(self, payload: object) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ParseException("小黑盒帖子结果为空")
        link = payload.get("link")
        if not isinstance(link, dict):
            raise ParseException("小黑盒帖子结果缺少 link 节点")
        return link

    def _build_author(self, link: dict[str, Any]):
        user = link.get("user") or {}
        if not isinstance(user, dict):
            return None
        name = post.clean_text(str(user.get("username") or user.get("nickname") or ""))
        if not name:
            return None
        avatar = str(user.get("avatar") or "")
        desc_parts: list[str] = []
        desc = post.clean_text(str(link.get("description") or ""))
        if desc:
            desc_parts.append(desc)
        return Author(
            name,
            avatar=self.post_images.download(avatar, default_suffix=".jpg")
            if post.is_image_url(avatar)
            else None,
            description=" · ".join(desc_parts),
        )

    def _build_video_content(self, link: dict[str, Any]):
        if not link.get("has_video"):
            return None
        video_url = str(link.get("video_url") or "").strip()
        # 非 HTTPS 直链会被媒体下载器直接拒绝，提前当作无视频处理。
        if not is_trusted_https_url(video_url, ("max-c.com",)):
            return None
        return self._build_video_content_from_url(video_url, None)

    def _build_video_content_from_url(
        self, video_url: str, cover_url: str | None = None
    ):
        parsed = urlparse(video_url)
        path = (parsed.path or "").lower()
        is_playlist = path.endswith(".m3u8")
        if is_playlist:
            source = MediaSource(
                partial(self._download_playlist, video_url),
                url=video_url,
            )
        else:
            source = self.downloader.download(video_url, default_suffix=".mp4")
        return VideoContent(
            source,
            cover=self.downloader.download(cover_url, default_suffix=".jpg")
            if cover_url
            else None,
        )

    async def _download_playlist(self, video_url: str) -> Path:
        """Download an HLS playlist when its media source is loaded."""
        path = await self.ytdlp.download_video_relaxed(video_url)
        if path is None:
            raise DownloadException("yt-dlp 视频下载失败")
        return path
