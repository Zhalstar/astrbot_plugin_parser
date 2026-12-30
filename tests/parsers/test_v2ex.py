"""Exercise V2EX parser behavior."""

import json

import pytest
from aiohttp import ClientConnectionError
from data.plugins.astrbot_plugin_parser.core.models import (
    ImageContent,
    MarkdownContent,
    TextContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import (
    V2EXParser,
)
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import body_text


@pytest.mark.asyncio
@pytest.mark.parametrize(("limit", "replies"), [(0, 12), (5, 0)])
async def test_v2ex_falls_back_to_plain_topic_text(
    make_parser, http, body_response, limit, replies
):
    parser = make_parser(V2EXParser)
    parser.cfg.collection.max_comments = limit
    http.get.side_effect = [
        body_response(
            json.dumps(
                [
                    {
                        "id": 12345,
                        "title": "Topic",
                        "content": "<x>\ntext",
                        "replies": replies,
                    }
                ]
            )
        )
    ]
    result = await parser.parse(
        *parser.search_url("https://www.v2ex.com/t/12345#reply12")
    )

    assert result.title == "Topic"
    assert isinstance(result.contents[0], TextContent)
    assert body_text(result) == "<x>\ntext"
    assert result.comment_count == replies
    assert result.comments == []
    assert http.get.call_count == 1


@pytest.mark.asyncio
async def test_v2ex_preserves_rendered_quote(make_parser, http, body_response):
    parser = make_parser(V2EXParser)
    http.get.side_effect = [
        body_response(
            json.dumps(
                [
                    {
                        "id": 12345,
                        "title": "Topic",
                        "content": "Plain fallback",
                        "content_rendered": (
                            "<blockquote>Quote</blockquote>"
                            '<p><a href="/t/67890">Reply</a></p>'
                        ),
                    }
                ]
            )
        )
    ]
    result = await parser.parse(*parser.search_url("https://www.v2ex.com/t/12345"))

    (body,) = result.contents
    assert isinstance(body, MarkdownContent)
    assert body.text == "> Quote\n\n[Reply](https://www.v2ex.com/t/67890)"


@pytest.mark.asyncio
async def test_v2ex_keeps_all_public_replies_in_source_order(
    make_parser, http, body_response, downloader
):
    parser = make_parser(V2EXParser)
    parser.cfg.collection.max_comments = 1
    http.get.side_effect = [
        body_response(
            json.dumps(
                [
                    {
                        "id": 12345,
                        "title": "Topic",
                        "replies": 7,
                        "last_modified": 1_700_000_001,
                        "member": {
                            "id": 5,
                            "username": "owner",
                            "url": "https://www.v2ex.com/member/owner",
                            "tagline": "Topic author",
                            "avatar_normal": "//cdn.v2ex.com/avatar/owner.png",
                        },
                    }
                ]
            )
        ),
        body_response(
            json.dumps(
                [
                    {
                        "id": 10,
                        "member": {
                            "username": "alice",
                            "avatar_normal": "https://untrusted.example/alice.png",
                            "avatar_large": "https://cdn.v2ex.com/avatar/alice.png",
                        },
                        "created": 1_700_000_000,
                        "content_rendered": (
                            '<p>Before</p><img src="https://i.imgur.com/test.png">'
                            "<p>After</p>"
                        ),
                    },
                    {"id": 11, "content": ""},
                    {
                        "id": 12,
                        "content": "Plain <text>",
                        "member": {
                            "avatar_normal": "https://untrusted.example/user.png"
                        },
                    },
                ]
            )
        ),
    ]

    result = await parser.parse(*parser.search_url("https://www.v2ex.com/t/12345"))

    assert result.comment_count == 7
    assert result.comment_thread.state == "end"
    assert result.updated_at == 1_700_000_001
    assert result.author.avatar is not None
    assert result.author.source_id == "5"
    assert result.author.profile_url == "https://www.v2ex.com/member/owner"
    assert result.author.description == "Topic author"
    first, second = result.comments
    assert (first.source_id, first.author, first.timestamp) == (
        "10",
        "alice",
        1_700_000_000,
    )
    before, image, after = first.contents
    assert (before.text, after.text) == ("Before", "After")
    assert isinstance(image, ImageContent)
    assert (second.source_id, second.text) == ("12", "Plain <text>")
    assert first.avatar is not None
    assert second.avatar is None
    assert [call.args[0] for call in downloader.download.call_args_list] == [
        "https://cdn.v2ex.com/avatar/owner.png",
        "https://i.imgur.com/test.png",
        "https://cdn.v2ex.com/avatar/alice.png",
    ]
    assert http.get.call_args.args[0] == (
        "https://www.v2ex.com/api/replies/show.json?topic_id=12345"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [" Thanks", "谢谢"])
async def test_v2ex_links_explicit_reply_to_matching_earlier_floor(
    make_parser, http, body_response, suffix
):
    parser = make_parser(V2EXParser)
    parser.cfg.collection.max_comments = 5
    http.get.side_effect = [
        body_response(json.dumps([{"id": 12345, "title": "Topic", "replies": 5}])),
        body_response(
            json.dumps(
                [
                    {"id": 10, "content": ""},
                    {"id": 20, "member": {"username": "Alice"}, "content": "Original"},
                    {
                        "id": 30,
                        "content_rendered": f'<p>@<a href="/member/Alice">Alice</a> #2{suffix}</p>',
                    },
                    {"id": 40, "content": "@wrong #2 Thanks"},
                    {"id": 50, "content": "@Alice Thanks"},
                ]
            )
        ),
    ]

    result = await parser.parse(*parser.search_url("https://www.v2ex.com/t/12345"))

    assert [comment.source_id for comment in result.comments] == [
        "20",
        "30",
        "40",
        "50",
    ]
    assert [(comment.reply_id, comment.reply_name) for comment in result.comments] == [
        (None, ""),
        ("20", "Alice"),
        (None, ""),
        (None, ""),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("offline", [True, False])
async def test_v2ex_keeps_topic_when_replies_are_unavailable(
    make_parser, http, body_response, offline
):
    parser = make_parser(V2EXParser)
    parser.cfg.collection.max_comments = 5
    http.get.side_effect = [
        body_response(json.dumps([{"id": 12345, "title": "Topic", "replies": 2}])),
        ClientConnectionError()
        if offline
        else body_response('{"message": "Unavailable"}'),
    ]

    result = await parser.parse(*parser.search_url("https://www.v2ex.com/t/12345"))

    assert result.title == "Topic"
    assert result.comment_count == 2
    assert result.comments == []
    assert result.comment_thread.state == "retry_first"
