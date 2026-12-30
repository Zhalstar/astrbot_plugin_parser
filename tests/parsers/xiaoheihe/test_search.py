"""Offline regressions for Xiaoheihe community and game search."""

import json

import pytest
from aiohttp import ClientConnectionError
from data.plugins.astrbot_plugin_parser.core.exception import (
    LoginRequiredError,
    ParseException,
    VerificationRequiredError,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    ImageContent,
    MediaSource,
    TextContent,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers.xiaoheihe import XiaoheiheParser
from data.plugins.astrbot_plugin_parser.core.service import ParserService

_LOGIN = "pkey=sample; heybox_id=12345; x_xhh_tokenid=Bsample-device"
_POST = {
    "type": "link",
    "info": {
        "linkid": "123",
        "title": "中文 &amp; English",
        "user": {"username": "作者"},
        "view_num": "1234",
        "comment_num": 0,
        "up": 52,
        "thumb": "https://imgheybox.max-c.com/bbs/thumb.jpg",
    },
}
_GAME = {
    "type": "game",
    "info": {
        "steam_appid": 123,
        "appid": 789,
        "game_type": "pc",
        "name": "游戏",
        "name_en": "Game",
        "image": "https://heyboxbj.max-c.com/games/cover.jpg",
    },
}


_GAME_SHELL = (
    '<div id="app"></div><script src="/@heybox-spa/website/app/index.js"></script>'
)


def _page(*items):
    return {"status": "ok", "result": {"items": list(items)}}


@pytest.mark.asyncio
async def test_signed_in_search_preserves_combined_order_and_native_paging(
    make_parser, http, response, downloader
):
    parser = make_parser(XiaoheiheParser, cookies=_LOGIN)
    games = {
        "type": "new_game_list",
        "info": {
            "game_list": [
                _GAME["info"],
                {"id": "abc", "name": "另一个游戏", "game_type": "switch"},
            ]
        },
    }
    http.get.side_effect = [
        response(
            _page(
                games,
                {"type": "space"},
                _POST,
                _GAME,
                {"type": "link", "info": {"linkid": "abc", "title": "另一个帖子"}},
            )
        ),
        response(_page({"type": "link", "info": {"linkid": 456, "title": "下页帖子"}})),
    ]
    assert parser.supports_search
    posts = await parser.search("  游戏  ", count=3)
    assert [p.title for p in posts] == [
        "游戏（Game）",
        "另一个游戏",
        "中文 & English",
        "另一个帖子",
    ]
    assert [p.source_id for p in posts] == ["123", "abc", "123", "abc"]
    assert all(p.platform == parser.platform and p.contents is None for p in posts)
    assert all(parser.search_url(p.url) for p in posts)
    assert posts[2].author.name == "作者"
    assert (posts[2].view_count, posts[2].comment_count, posts[2].like_count) == (
        1234,
        0,
        52,
    )
    assert isinstance(posts[0].cover.source, MediaSource)
    assert isinstance(posts[2].cover.source, MediaSource)
    downloader.download.assert_any_call(_GAME["info"]["image"], default_suffix=".jpg")
    assert posts[0].url == "https://www.xiaoheihe.cn/app/topic/game/pc/123"
    assert posts[1].url.endswith("/app/topic/game/switch/abc")
    (next_post,) = await parser.search("游戏", page=2, count=3)
    assert next_post.source_id == "456"
    assert http.get.call_count == 2
    for request, offset in zip(http.get.call_args_list, (0, 30), strict=True):
        assert request.args == (
            "https://api.xiaoheihe.cn/bbs/app/api/general/search/v1",
        )
        params = request.kwargs["params"]
        assert (params["q"], params["search_type"]) == ("游戏", "general")
        assert (params["limit"], params["offset"]) == (30, offset)
        assert (params["web_version"], params["x_client_version"]) == ("3.0", "")
        assert request.kwargs["allow_redirects"] is False
        assert request.kwargs["headers"]["cookie"] == _LOGIN
    http.post.assert_not_called()


@pytest.mark.asyncio
async def test_selected_post_and_game_use_existing_detail_handlers(
    make_parser, http, response
):
    parser = make_parser(XiaoheiheParser, cookies=_LOGIN)
    service = ParserService(parser.cfg)
    service._parsers[parser.platform.name] = parser
    game = {"appid": "sample", "name": "游戏详情", "score": "8.3"}
    state = json.dumps([game])
    http.get.side_effect = [
        response(_page(_POST, {"type": "game", "info": game})),
        response(
            {
                "status": "ok",
                "result": {
                    "link": {
                        "title": "帖子详情",
                        "text": json.dumps([{"text": "正文"}]),
                    }
                },
            }
        ),
        response(html=f'<script id="__NUXT_DATA__">{state}</script>'),
    ]
    post, game_post = await service.search("xiaoheihe", "游戏", page=1, count=10)
    http.get.assert_called_once()
    detail = await service.parse_search_result(post)
    assert detail.title == "帖子详情" and detail.contents[0].text == "正文"
    assert detail.extra["source_kind"] == "xiaoheihe_link_tree"
    assert http.get.call_args.kwargs["params"]["link_id"] == "123"
    game_detail = await service.parse_search_result(game_post)
    assert game_detail.title == "游戏详情"
    assert game_detail.extra["source_kind"] == "xiaoheihe_game_page"
    assert http.get.call_args.args == (
        "https://www.xiaoheihe.cn/app/topic/game/pc/sample",
    )


@pytest.mark.asyncio
async def test_selected_game_loads_spa_detail_and_distinguishes_trailers(
    make_parser, http, response
):
    parser = make_parser(XiaoheiheParser, cookies=_LOGIN)
    service = ParserService(parser.cfg)
    service._parsers[parser.platform.name] = parser
    screenshot = "https://heyboxbj.max-c.com/gameimg/screenshot.jpg"
    trailer = "https://video.akamai.steamstatic.com/steam_item_assets/trailer.m3u8"
    movie = {"type": "movie", "url": trailer, "thumbnail": screenshot}
    detail = {
        "steam_appid": 123,
        "name": "游戏详情",
        "score": "9.1",
        "screenshots": [
            {"type": "image", "url": screenshot},
            movie,
            movie,
            {"type": "movie", "url": "https://example.invalid/steam_item_assets/a.mp4"},
        ],
    }
    http.get.side_effect = [
        response(_page(_GAME)),
        response(html=_GAME_SHELL),
        response({"status": "ok", "result": detail}),
        response({"status": "ok", "result": {"about_the_game": "<p>游戏介绍</p>"}}),
    ]
    (candidate,) = await service.search("xiaoheihe", "游戏")
    http.get.assert_called_once()
    result = await service.parse_search_result(candidate)
    request = http.get.call_args_list[2]
    assert request.args == ("https://api.xiaoheihe.cn/game/get_game_detail/",)
    assert request.kwargs["params"]["steam_appid"] == "123"
    assert request.kwargs["headers"]["cookie"] == _LOGIN
    assert request.kwargs["allow_redirects"] is False
    assert result.title == "游戏详情" and result.source_id == "123"
    assert result.extra["body_image_urls"] == [screenshot]
    assert result.extra["video_urls"] == [trailer]
    image, video, description = result.contents
    assert isinstance(image, ImageContent)
    assert isinstance(video, VideoContent) and video.cover is not None
    assert isinstance(description, TextContent) and "游戏介绍" in description.text


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["mobile", "console"])
async def test_non_pc_game_uses_its_own_intro_without_steam_lookup(
    make_parser, http, response, platform
):
    parser = make_parser(XiaoheiheParser)
    http.get.side_effect = [
        response(html=_GAME_SHELL),
        response(
            {
                "status": "ok",
                "result": {"appid": 456, "name": "示例", "about_the_game": "平台简介"},
            }
        ),
    ]
    url = f"https://www.xiaoheihe.cn/app/topic/game/{platform}/456"
    result = await parser.parse(*parser.search_url(url))
    assert http.get.call_count == 2
    request = http.get.call_args
    assert request.args == (
        f"https://api.xiaoheihe.cn/game/{platform}/get_game_detail/",
    )
    assert request.kwargs["params"]["appid"] == "456"
    assert request.kwargs["params"]["platf"] == platform
    assert result.extra["steam_appid"] is None
    assert result.contents[0].text == "平台简介"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "error"),
    [
        (
            {"status": "ok", "result": {"appid": 123, "steam_appid": 999}},
            ParseException,
        ),
        ({"status": "show_captcha"}, VerificationRequiredError),
    ],
)
async def test_invalid_game_detail_stops_before_requesting_intro(
    make_parser, http, response, payload, error
):
    parser = make_parser(XiaoheiheParser)
    http.get.side_effect = [response(html=_GAME_SHELL), response(payload)]
    with pytest.raises(error):
        await parser.parse(
            *parser.search_url("https://www.xiaoheihe.cn/app/topic/game/pc/123")
        )
    assert http.get.call_count == 2


@pytest.mark.asyncio
async def test_search_ignores_unrelated_invalid_and_duplicate_entries(
    make_parser, http, response, downloader
):
    parser = make_parser(XiaoheiheParser, cookies=_LOGIN)
    game = {
        "type": "game",
        "info": {
            "appid": "abc",
            "name": "保留",
            "image": "https://cdn.max-c.com.invalid/p.jpg",
        },
    }
    http.get.side_effect = [
        response(
            _page(
                None,
                {"type": "user"},
                {"type": "link", "info": {"linkid": "../x"}},
                {"type": "header"},
                {"type": "game", "info": {"appid": True}},
                {"type": "game", "info": {"appid": 1, "game_type": "../bad"}},
                game,
                game,
            )
        ),
        response(_page()),
    ]
    (candidate,) = await parser.search("搜索")
    assert candidate.title == "保留" and candidate.cover is None
    downloader.download.assert_not_called()
    assert await parser.search("搜索", page=2) == []


@pytest.mark.asyncio
async def test_guest_search_uses_public_combined_endpoint(make_parser, http, response):
    parser = make_parser(XiaoheiheParser)
    assert await parser.search("  ") == []
    assert await parser.search("游戏", count=0) == []
    assert await parser.search("游戏", page=0) == []
    http.get.side_effect = [
        response(
            _page(
                {
                    "type": "link",
                    "info": {
                        "linkid": 321,
                        "description": "<em>游戏</em> &amp; 社区",
                        "create_at": 1700000000,
                        "thumbs": ["https://invalid.example/sample.jpg"],
                        "imgs": ["https://imgheybox.max-c.com/bbs/sample.jpg"],
                    },
                },
                {"type": "filter_tag"},
                {"type": "game", "info": {"appid": 321, "name": "单条游戏"}},
                {
                    "type": "new_game_list",
                    "info": {
                        "game_list": [
                            {
                                "steam_appid": "123",
                                "game_type": "pc",
                                "name": "游戏",
                                "image": "",
                            }
                        ]
                    },
                },
            )
        )
    ]
    results = await parser.search("游戏", page=3, count=10)
    assert [item.source_id for item in results] == ["321", "321", "123"]
    assert results[0].title == "游戏 & 社区"
    assert results[0].timestamp == 1700000000
    assert isinstance(results[0].cover.source, MediaSource)
    assert all(parser.search_url(item.url) for item in results)
    http.get.assert_called_once()
    request = http.get.call_args
    assert request.args == ("https://api.xiaoheihe.cn/bbs/app/api/general/search/v1",)
    assert request.kwargs["params"]["search_type"] == "general"
    assert (request.kwargs["params"]["offset"], request.kwargs["params"]["limit"]) == (
        60,
        30,
    )
    assert not request.kwargs.get("cookies")
    assert not any(k.lower() == "cookie" for k in request.kwargs["headers"])
    assert "heybox_id" not in request.kwargs["params"]
    assert request.kwargs["allow_redirects"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"status": "login"}, LoginRequiredError),
        ({"status": "show_captcha"}, VerificationRequiredError),
        ({"status": "ok", "result": {"items": {}}}, ParseException),
        ({"status": "failed"}, ParseException),
    ],
)
@pytest.mark.parametrize("cookies", ["", _LOGIN], ids=["guest", "signed-in"])
async def test_search_stops_on_rejected_or_invalid_response(
    make_parser, http, response, payload, error, cookies
):
    parser = make_parser(XiaoheiheParser, cookies=cookies)
    http.get.side_effect = [response(payload)]
    with pytest.raises(error):
        await parser.search("示例")
    http.get.assert_called_once()


@pytest.mark.asyncio
async def test_guest_search_rejects_http_error_even_with_json(
    make_parser, http, response
):
    parser = make_parser(XiaoheiheParser)
    http.get.side_effect = [response(_page(_POST), status=503)]
    with pytest.raises(ParseException, match="503"):
        await parser.search("示例")
    http.get.assert_called_once()


@pytest.mark.asyncio
async def test_search_reports_connection_error_without_retry(make_parser, http):
    parser = make_parser(XiaoheiheParser, cookies=_LOGIN)
    http.get.side_effect = ClientConnectionError()
    with pytest.raises(ParseException) as failure:
        await parser.search("示例")
    assert isinstance(failure.value.__cause__, ClientConnectionError)
    http.get.assert_called_once()
