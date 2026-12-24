"""Exercise Hupu post parsing and search."""

import json
from unittest.mock import AsyncMock, Mock, call

import pytest

from astrbot.core.message.components import Image
from data.plugins.astrbot_plugin_parser.core.exception import ContentUnavailableError
from data.plugins.astrbot_plugin_parser.core.models import (
    MarkdownContent,
    MediaSource,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import (
    HupuParser,
)
from data.plugins.astrbot_plugin_parser.core.renderer import PostCardRenderer
from data.plugins.astrbot_plugin_parser.core.sender import MessageSender
from data.plugins.astrbot_plugin_parser.core.service import ParserService
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    body_text,
    contents_of_type,
    download_calls,
)


@pytest.mark.asyncio
async def test_guest_search_returns_parseable_threads(
    make_parser, http, body_response, downloader
):
    image = "https://i3.hoopchina.com.cn/newsPost/cover.png"
    post = {
        "id": 644750642,
        "display_type": "threads",
        "title": "The <font color='red'>Lakers</font> &amp; Wolves",
        "username": "Reporter",
        "forum_name": "Basketball",
        "picture": image,
    }
    rows = [
        {"id": "abc", "title": "Invalid post ID"},
        {"id": 921, "display_type": "users", "title": "A user"},
        post,
        post,
        {"id": "456", "title": "Another post", "picture": "https://example.org/a.png"},
        {"id": 789, "title": "Beyond the result limit"},
    ]
    http.get.side_effect = [
        body_response(json.dumps({"status": "200", "data": {"result": {"data": rows}}}))
    ]
    parser = make_parser(HupuParser)

    first, second, third = await parser.search(" Lakers ", page=2, count=2)

    assert [
        parser.search_url(item.url)[1]["id"] for item in (first, second, third)
    ] == [
        "644750642",
        "456",
        "789",
    ]
    assert first.title == "The Lakers & Wolves"
    assert first.author.name == "Reporter" and first.summary == "Basketball"
    assert isinstance(first.cover.source, MediaSource)
    assert second.cover is None
    request = http.get.call_args
    assert request.args == ("https://m.hupu.com/api/v2/search2",)
    assert request.kwargs["params"] == {
        "keyword": "Lakers",
        "puid": 0,
        "type": "posts",
        "topicId": 0,
        "page": 2,
    }
    assert not any(name.lower() == "cookie" for name in request.kwargs["headers"])
    assert downloader.download.call_args_list == [
        call(image, default_suffix=".jpg", headers={"Referer": first.url})
    ]


@pytest.mark.asyncio
async def test_empty_search_page(make_parser, http, body_response):
    http.get.side_effect = [body_response('{"status":"200","data":{"result":null}}')]
    parser = make_parser(HupuParser)

    assert await parser.search("Lakers", page=70) == []


@pytest.mark.asyncio
async def test_failed_search_is_reported(make_parser, http, body_response):
    http.get.side_effect = [body_response('{"status":"503","data":null}')]
    parser = make_parser(HupuParser)

    with pytest.raises(ContentUnavailableError):
        await parser.search("Lakers")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header", "avatar_url"),
    [
        (
            "//i3.hoopchina.com.cn/user/ada.png",
            "https://i3.hoopchina.com.cn/user/ada.png",
        ),
        (None, None),
        ("https://example.com/ada.png", None),
    ],
)
async def test_mobile_hupu_uses_public_main_post(
    make_parser, http, body_response, header, avatar_url
):
    parser = make_parser(HupuParser)
    page_props = {
        "threadData": {
            "data": {
                "basicInfo": {"tid": 12345, "status": 0},
                "visibleRange": "ALL_SEE",
                "moduleConfigList": {"user": {"moduleContent": {"header": header}}},
            }
        },
        "threadInfo": {
            "t_detail": {
                "tid": 12345,
                "title": "Thread",
                "content": '<p>Main post</p><video src="//v.hupu.com/clip.mp4"></video>',
            },
            "t_author": {"username": "Ada", "header": None},
        },
        "initialRepliesData": {"content": "Do not show replies"},
    }
    state = json.dumps({"props": {"pageProps": page_props}})
    http.get.side_effect = [
        body_response(f'<script id="__NEXT_DATA__">{state}</script>')
    ]
    result = await parser.parse(*parser.search_url("https://m.hupu.com/bbs/12345.html"))

    assert result.url == "https://bbs.hupu.com/12345.html"
    assert result.author and result.author.name == "Ada"
    avatar_calls = download_calls(parser.downloader, ".jpg")
    if avatar_url:
        assert result.author.avatar is parser.downloader.download.return_value
        assert [request.args[0] for request in avatar_calls] == [avatar_url]
    else:
        assert result.author.avatar is None
        assert not avatar_calls
    assert isinstance(result.contents[0], MarkdownContent)
    assert body_text(result) == "Main post"
    assert len(contents_of_type(result, VideoContent)) == 1
    assert len(download_calls(parser.downloader, ".mp4")) == 1


@pytest.mark.asyncio
async def test_hupu_loads_followup_replies_in_score_order(
    make_parser, http, body_response
):
    parser = make_parser(HupuParser)
    parser.cfg.collection.max_comments = 1
    http.get.side_effect = [
        body_response(
            '<script id="__NEXT_DATA__">'
            + json.dumps(
                {
                    "props": {
                        "pageProps": {
                            "detail": {
                                "thread": {
                                    "tid": 12345,
                                    "title": "Thread",
                                    "content": "Main post",
                                }
                            }
                        }
                    }
                }
            )
            + "</script>"
        )
    ]
    http.request.side_effect = [
        body_response(json.dumps({"data": {"result": {"list": rows}}}))
        for rows in (
            [{"content": "A reply", "userName": "Reader", "pid": 2}],
            [],
        )
    ]
    post = await parser.parse(*parser.search_url("https://m.hupu.com/bbs/12345.html"))
    assert [reply.text for reply in post.comments] == ["A reply"]
    thread = post.comment_thread
    assert thread.state == "more" and thread.next_position == 2
    last = await parser.get_comment_page(thread, thread.next_position)
    assert last.items == () and last.next_position is None
    first, followup = (call.kwargs["params"] for call in http.request.call_args_list)
    assert (first["page"], followup["page"], followup["order"]) == ("1", "2", "score")
    assert first["sign"] != followup["sign"]


@pytest.mark.asyncio
async def test_hupu_text_post_sends_preview_card(
    make_parser, http, body_response, plugin_dir
):
    parser = make_parser(HupuParser)
    config = parser.cfg
    config.font_path = plugin_dir / "resources" / "HYSongYunLangHeiW-1.ttf"
    config.logo_dir = plugin_dir / "views" / "parser" / "logos"
    thread = {"tid": 644733506, "title": "Thread", "content": "<p>Main post</p>"}
    state = json.dumps({"props": {"pageProps": {"detail": {"thread": thread}}}})
    http.get.side_effect = [
        body_response(f'<script id="__NEXT_DATA__">{state}</script>')
    ]
    result = await parser.parse(
        *parser.search_url("https://bbs.hupu.com/644733506.html")
    )
    service = ParserService(config)
    sender = MessageSender(config, service, PostCardRenderer(config, service))
    sender.renderer.load_resources()
    event = Mock(send=AsyncMock(), chain_result=lambda segments: segments)

    assert await sender.send_post(event, result)

    (delivery,) = event.send.await_args_list
    (card,) = delivery.args[0]
    assert isinstance(card, Image)
