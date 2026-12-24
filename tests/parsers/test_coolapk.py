"""Exercise public Coolapk posts and their replies."""

import json
from urllib.parse import quote

import pytest

from data.plugins.astrbot_plugin_parser.core.exception import ContentUnavailableError
from data.plugins.astrbot_plugin_parser.core.models import (
    GalleryContent,
    ImageContent,
    MarkdownContent,
    MediaSource,
    StickerContent,
    TextContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import CoolapkParser
from data.plugins.astrbot_plugin_parser.core.utils.chat import reply_display_name
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import CASES

_URL = CASES["coolapk"]["feed"].url
_POST_ID = _URL.rsplit("/", 1)[-1]


def _page(**props):
    data = json.dumps({"props": {"pageProps": props}}, ensure_ascii=False)
    return f'<script id="__NEXT_DATA__" type="application/json">{data}</script>'


@pytest.mark.asyncio
async def test_coolapk_preserves_body_and_attachment_order(
    make_parser, http, body_response, downloader, tmp_path
):
    parser = make_parser(CoolapkParser)
    downloader.download.side_effect = lambda url, **_: MediaSource(
        url=url, path=tmp_path / "image.jpg"
    )
    inline = "https://image.coolapk.com/feed/inline.jpg"
    first = "https://image.coolapk.com/feed/first.jpg"
    second = "https://image.coolapk.com/feed/second.jpg"
    avatar = "https://avatar.coolapk.com/u/example.jpg"
    http.get.side_effect = [
        body_response(
            _page(
                id=_POST_ID,
                feed={
                    "message_title": "标题",
                    "message": (
                        f'<p>前文<img src="{inline}" alt="插图">'
                        '<a href="/t/Android">后文</a></p>'
                    ),
                    "picArr": [
                        inline,
                        first,
                        "https://image.coolapk.com.example.com/foreign.jpg",
                        second,
                    ],
                    "username": "作者",
                    "userAvatar": avatar,
                    "dateline": "1750000000",
                },
            )
        )
    ]
    shared = f"分享动态 https://m.coolapk.com/feed/{_POST_ID}?s=share"
    result = await parser.parse(*parser.search_url(shared))

    assert result.url == _URL
    assert result.title == "标题"
    assert result.author is not None and result.author.name == "作者"
    assert result.author.avatar is not None and result.author.avatar.url == avatar
    assert result.timestamp == 1750000000
    assert result.comment_count is None
    assert result.comments == []
    before, image, after, gallery = result.contents
    assert isinstance(before, MarkdownContent) and before.text == "前文"
    assert isinstance(image, ImageContent) and image.alt == "插图"
    assert isinstance(after, MarkdownContent)
    assert after.text == "[后文](https://www.coolapk.com/t/Android)"
    assert isinstance(gallery, GalleryContent)
    assert [item.source.url for item in gallery.items] == [first, second]
    http.get.assert_called_once()


@pytest.mark.asyncio
async def test_coolapk_keeps_full_reply_page_when_enabled(
    make_parser, http, body_response
):
    parser = make_parser(CoolapkParser)
    parser.cfg.collection.max_comments = 1
    parser.cfg.collection.fetch_comment_replies = False
    http.get.side_effect = [
        body_response(_page(id=_POST_ID, feed={"message": "正文", "replynum": 42})),
        body_response(
            _page(
                replies=[
                    {
                        "id": 12,
                        "username": "读者",
                        "message": "第一条[强]",
                        "replynum": 3,
                        "replyRows": [
                            {
                                "username": "作者",
                                "rusername": "读者",
                                "ruid": 100,
                                "message": "回复",
                            },
                            {
                                "username": "访客",
                                "rusername": "作者",
                                "ruid": 200,
                                "message": "接着回复",
                            },
                        ],
                    },
                    {"id": "13", "username": "访客", "message": "第二条"},
                    {"id": 14, "message": ""},
                ]
            )
        ),
    ]
    result = await parser.parse(*parser.search_url(CASES["coolapk"]["public_page"].url))

    assert result.comment_count == 42
    first, second = result.comments
    assert (first.source_id, first.text, first.reply_count) == ("12", "第一条[强]", 3)
    assert (second.source_id, second.text) == ("13", "第二条")
    assert not first.author_replied
    reply, followup = first.replies
    assert (reply.author, reply.reply_name, reply.text) == ("作者", "读者", "回复")
    assert reply.reply_id == first.source_id
    assert reply_display_name(reply, first) == ""
    assert followup.reply_id is None
    assert reply_display_name(followup, first) == "作者"
    assert [request.args[0] for request in http.get.call_args_list] == [
        f"https://www.coolapk1s.com/feed/{_POST_ID}",
        f"https://www.coolapk1s.com/reply/{_POST_ID}",
    ]


@pytest.mark.asyncio
async def test_coolapk_comment_page_failure_keeps_the_post(
    make_parser, http, body_response
):
    parser = make_parser(CoolapkParser)
    parser.cfg.collection.max_comments = 3
    http.get.side_effect = [
        body_response(_page(id=_POST_ID, feed={"message": "正文", "replynum": 4})),
        body_response('<script id="__NEXT_DATA__">{broken}</script>'),
    ]
    result = await parser.parse(*parser.search_url(_URL))

    assert result.contents[0].text == "正文"
    assert result.comment_count == 4
    assert result.comments == []


@pytest.mark.asyncio
async def test_coolapk_restores_stickers_and_available_reply_avatars(
    make_parser, http, body_response, downloader, tmp_path
):
    parser = make_parser(CoolapkParser)
    parser.cfg.collection.max_comments = 3
    downloader.download.side_effect = lambda url, **_: MediaSource(
        url=url, path=tmp_path / "image.png"
    )
    author_avatar = "https://avatar.coolapk.com/u/author.jpg"
    reply_avatar = "https://avatar.coolapk.com/u/reader.jpg"
    sticker_url = "https://static.coolapk.com/emoticons/v9/coolapk_emotion_27_qiang.png"
    untrusted_url = "https://example.org/emoticons/v9/coolapk_emotion_27_qiang.png"
    reply_html = _page(
        replies=[
            {
                "message": "前文[强]后文[自定义]",
                "replyRows": [
                    {"message": "[强]原帖作者", "isFeedAuthor": 1},
                    {"message": "有头像", "userAvatar": reply_avatar},
                    {"message": "无头像", "isFeedAuthor": 0},
                ],
            }
        ]
    ) + (
        '<img alt="[强]" src="https://image.coolapk1s.com/proxy?url='
        f'{quote(sticker_url.replace("https:", "http:"), safe="")}">'
        '<img alt="[自定义]" src="https://image.coolapk1s.com/proxy?url='
        f'{quote(untrusted_url, safe="")}">'
    )
    http.get.side_effect = [
        body_response(
            _page(
                id=_POST_ID,
                feed={
                    "message": "正文",
                    "username": "作者",
                    "userAvatar": author_avatar,
                },
            )
        ),
        body_response(reply_html),
    ]

    result = await parser.parse(*parser.search_url(_URL))

    (comment,) = result.comments
    assert comment.author_replied
    before, sticker, after = comment.contents
    assert isinstance(before, TextContent) and before.text == "前文"
    assert isinstance(sticker, StickerContent) and sticker.alt == "[强]"
    assert sticker.source.url == sticker_url
    assert isinstance(after, TextContent) and after.text == "后文[自定义]"
    author_reply, reader_reply, anonymous_reply = comment.replies
    assert author_reply.contents[0] is sticker
    assert result.author is not None and result.author.avatar is not None
    assert author_reply.avatar is result.author.avatar
    assert reader_reply.avatar is not None and reader_reply.avatar.url == reply_avatar
    assert anonymous_reply.avatar is None
    assert untrusted_url not in [
        request.args[0] for request in downloader.download.call_args_list
    ]


@pytest.mark.asyncio
async def test_coolapk_rejects_a_page_for_another_feed(
    make_parser, http, body_response
):
    parser = make_parser(CoolapkParser)
    http.get.side_effect = [
        body_response(_page(id="123", feed={"message": "其他动态"})),
    ]

    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(_URL))
