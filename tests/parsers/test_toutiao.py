"""Exercise Toutiao parser behavior."""

import base64
import json
from urllib.parse import quote

import pytest

from data.plugins.astrbot_plugin_parser.core.models import (
    ImageContent,
    MarkdownContent,
    StickerContent,
    TextContent,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import (
    ToutiaoParser,
)
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    body_text,
    contents_of_type,
    download_calls,
)


@pytest.mark.asyncio
async def test_toutiao_preserves_the_public_playback_query(
    make_parser, http, body_response
):
    parser = make_parser(ToutiaoParser)
    query = "Action=GetPlayInfo&X-Amz-Credential=a%2Fb"
    token = base64.b64encode(json.dumps({"GetPlayInfoToken": query}).encode()).decode()
    state = quote(
        json.dumps(
            {
                "articleInfo": {
                    "gid": "12345",
                    "title": "Video",
                    "playAuthTokenV2": token,
                }
            }
        )
    )
    video_url = "https://v11-x.toutiaovod.com/public/clip?signature=abc"
    variants = {
        "Result": {
            "Data": {
                "PlayInfoList": [
                    {"MainPlayUrl": "https://example.invalid/clip", "Bitrate": 100},
                    {"MainPlayUrl": video_url, "Bitrate": 50, "Format": "mp4"},
                ]
            }
        }
    }
    http.get.side_effect = [
        body_response(f"<script>{state}</script>"),
        body_response(json.dumps(variants)),
    ]
    result = await parser.parse(
        *parser.search_url("https://www.toutiao.com/video/12345/")
    )

    assert len(contents_of_type(result, VideoContent)) == 1
    assert str(http.get.call_args.args[0]) == f"https://vod.bytedanceapi.com/?{query}"
    assert download_calls(parser.downloader, ".mp4")[-1].args == (video_url,)


@pytest.mark.asyncio
async def test_toutiao_micro_post_reads_thread_base(make_parser, http, body_response):
    parser = make_parser(ToutiaoParser)
    base = {
        "groupId": "12345",
        "content": "Post",
        "user": {"info": {"name": "Ada"}},
        "largeImageList": [{"urlList": [{"url": "https://p3.toutiaoimg.com/a.jpg"}]}],
    }
    state = quote(json.dumps({"articleInfo": {"thread": {"threadBase": base}}}))
    http.get.side_effect = [body_response(f"<script>{state}</script>")]
    result = await parser.parse(*parser.search_url("https://m.toutiao.com/w/12345/"))

    assert isinstance(result.contents[0], TextContent)
    assert body_text(result) == "Post"
    assert result.author and result.author.name == "Ada"
    assert len(contents_of_type(result, ImageContent)) == 1
    http.request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_toutiao_reads_optional_public_comments(
    make_parser, http, body_response, downloader, available
):
    parser = make_parser(ToutiaoParser)
    parser.cfg.collection.max_comments = 2
    article_id = "1234567890123456789"
    url = f"https://www.toutiao.com/article/{article_id}/"
    avatar_url = "https://p3-sign.toutiaoimg.com/avatar.png?x-signature=a%2Fb%3D"
    state = quote(
        json.dumps({"articleInfo": {"gid": article_id, "content": "Article body"}})
    )
    http.get.side_effect = [body_response(f"<script>{state}</script>")]
    payload = {
        "err_no": 0,
        "total_number": 12,
        "data": [
            {"ad": {}},
            {
                "comment": {
                    "text": " First comment ",
                    "user_name": "Ada",
                    "create_time": 1700000000,
                    "digg_count": 5,
                    "reply_count": 2,
                    "user_profile_image_url": avatar_url,
                }
            },
            {
                "comment": {
                    "text": "Second comment",
                    "user_profile_image_url": "https://example.invalid/avatar.png",
                }
            },
            {"comment": {"text": "Third comment"}},
        ],
    }
    http.request.side_effect = [
        body_response(json.dumps(payload) if available else "<html>Unavailable</html>")
    ]

    result = await parser.parse(*parser.search_url(url))

    assert isinstance(result.contents[0], MarkdownContent)
    assert body_text(result) == "Article body"
    http.request.assert_called_once()
    assert http.request.call_args.args == (
        "GET",
        "https://www.toutiao.com/article/v2/tab_comments/",
    )
    params = http.request.call_args.kwargs["params"]
    assert params["group_id"] == params["item_id"] == article_id
    assert params["offset"] == 0
    assert params["count"] == 2
    if available:
        assert result.comment_count == 12
        comment, second_comment, third_comment = result.comments
        assert (comment.author, comment.text) == ("Ada", "First comment")
        assert (comment.timestamp, comment.like_count, comment.reply_count) == (
            1700000000,
            5,
            2,
        )
        assert comment.avatar is downloader.download.return_value
        downloader.download.assert_called_once_with(avatar_url, default_suffix=".jpg")
        assert (second_comment.text, second_comment.avatar) == ("Second comment", None)
        assert third_comment.text == "Third comment"
        thread = result.comment_thread
        assert thread.state == "more" and thread.next_position == 4
        http.request.side_effect = [
            body_response(
                json.dumps(
                    {
                        "err_no": 0,
                        "has_more": False,
                        "data": [{"comment": {"id": 25, "text": "Last comment"}}],
                    }
                )
            )
        ]
        last = await parser.get_comment_page(thread, thread.next_position)
        assert http.request.call_args.kwargs["params"]["offset"] == 4
        assert [(item.source_id, item.text) for item in last.items] == [
            ("25", "Last comment")
        ]
        assert last.next_position is None
    else:
        assert result.comments == []
        assert result.comment_count is None


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog_available", [True, False])
async def test_toutiao_restores_inline_comment_stickers(
    make_parser, http, body_response, response, downloader, catalog_available
):
    parser = make_parser(ToutiaoParser)
    parser.cfg.collection.max_comments = 1
    state = quote(json.dumps({"articleInfo": {"gid": "12345", "content": "Body"}}))
    text = "前缀[捂脸]中间[未知标记][捂脸]"
    comments = {"err_no": 0, "data": [{"comment": {"text": text}}]}
    catalog = {"emoji_mapping": [{"value": "[捂脸]", "code": 19}]}
    http.get.side_effect = [body_response(f"<script>{state}</script>")]
    http.request.side_effect = [
        body_response(json.dumps(comments)),
        body_response(json.dumps(catalog))
        if catalog_available
        else response(status=503),
    ]

    result = await parser.parse(
        *parser.search_url("https://m.toutiao.com/article/12345/")
    )

    (comment,) = result.comments
    assert comment.text == text
    assert http.request.call_count == 2
    if catalog_available:
        prefix, first, middle, second = comment.contents
        assert isinstance(prefix, TextContent) and prefix.text == "前缀"
        assert isinstance(middle, TextContent) and middle.text == "中间[未知标记]"
        assert isinstance(first, StickerContent) and isinstance(second, StickerContent)
        assert first.alt == second.alt == "[捂脸]"
        assert first.source is second.source
        downloader.download.assert_called_once_with(
            "https://lf-tt-sourcecdn-tos.bytegecko.com/obj/byte-gurd-source/1381/"
            "gecko/resource/ugc_emoji/emoticon/emoji_19@3x.png",
            default_suffix=".png",
        )
    else:
        (fallback,) = comment.contents
        assert isinstance(fallback, TextContent) and fallback.text == text
        downloader.download.assert_not_called()
