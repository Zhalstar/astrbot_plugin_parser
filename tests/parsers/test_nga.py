"""Test NGA thread parsing and board search."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import CookieJar
from yarl import URL

from data.plugins.astrbot_plugin_parser.core.exception import ContentUnavailableError
from data.plugins.astrbot_plugin_parser.core.models import ImageContent
from data.plugins.astrbot_plugin_parser.core.parsers.nga import NGAParser
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    CASES,
    body_text,
    contents_of_type,
    download_calls,
)


@pytest.mark.asyncio
async def test_thread_extracts_author_and_expands_relative_images(
    make_parser, http, response, downloader
):
    parser = make_parser(NGAParser)
    http.get.side_effect = [
        response(
            html="""
            <h1 id="postsubject0">Thread title</h1>
            <a id="postauthor0" href="nuke.php?func=ucp&amp;uid=7">7</a>
            <script>commonui.userInfo.setAll({"7": {"username": "Alice"}})</script>
            <div id="postcontent0">[b]Thread body[/b][img]./2026/photo.jpg[/img]</div>
            """
        )
    ]

    case = CASES["nga"]["thread"]
    result = await parser.parse(*parser.search_url(case.url))

    thread_id = parse_qs(urlsplit(case.url).query)["tid"][0]
    assert result.url == f"https://bbs.nga.cn/read.php?tid={thread_id}"
    assert result.title == "Thread title"
    assert result.author and result.author.name == "Alice"
    assert body_text(result) == "Thread body"
    assert len(contents_of_type(result, ImageContent)) == 1
    assert download_calls(downloader, ".jpg")[-1].args == (
        "https://img.nga.cn/attachments/2026/photo.jpg",
    )


@pytest.mark.asyncio
async def test_thread_reads_replies_and_nested_comments_from_linked_page(
    make_parser, http, response
):
    parser = make_parser(NGAParser)
    parser.cfg.collection.max_comments = 1
    main_text = "首帖" * 260
    reply_text = "正文" * 260
    payload = {
        "data": {
            "__T": {"replies": 21},
            "__U": {"7": {"username": "楼主"}, "8": {"username": "回复者"}},
            "__R": {
                "0": {
                    "lou": 20,
                    "authorid": 7,
                    "content": f"[b]第二页[/b]<br />{reply_text}",
                    "alterinfo": "literal\ttab",
                    "comment": [
                        {"authorid": 8, "content": "楼中楼"},
                        {"authorid": 7, "content": "另一条楼中楼"},
                    ],
                },
                "1": {"lou": 21, "authorid": 8, "content": "超出展示限制"},
            },
        }
    }
    http.get.side_effect = [
        response(
            html=f'<h1 id="postsubject0">主题</h1><div id="postcontent0">{main_text}</div>'
        ),
        response(html=json.dumps(payload, ensure_ascii=False).replace(r"\t", "\t")),
    ]

    result = await parser.parse(*parser.search_url(CASES["nga"]["thread"].url))

    assert body_text(result) == main_text
    assert result.comment_count == 21
    assert [(reply.author, reply.text) for reply in result.comments] == [
        ("楼主", f"第二页\n{reply_text}"),
        ("回复者", "超出展示限制"),
    ]
    assert [(reply.author, reply.text) for reply in result.comments[0].replies] == [
        ("回复者", "楼中楼"),
        ("楼主", "另一条楼中楼"),
    ]
    assert URL(http.get.call_args.args[0]).query["page"] == "2"
    thread = result.comment_thread
    assert thread.state == "more" and thread.next_position == 3
    http.get.side_effect = [response(html='{"data":{"__R":[]}}')]
    last = await parser.get_comment_page(thread, thread.next_position)
    assert URL(http.get.call_args.args[0]).query["page"] == "3"
    assert last.items == () and last.next_position is None


@pytest.mark.asyncio
async def test_thread_keeps_main_post_when_comments_are_unavailable(
    make_parser, http, response
):
    parser = make_parser(NGAParser)
    parser.cfg.collection.max_comments = 3
    http.get.side_effect = [
        response(
            html='<h1 id="postsubject0">主题</h1><div id="postcontent0">首帖</div>'
        ),
        response(html='{"error":{"0":"permission denied"}}'),
    ]

    result = await parser.parse(*parser.search_url(CASES["nga"]["bbs_domain"].url))

    assert result.title == "主题"
    assert body_text(result) == "首帖"
    assert not result.comments


@pytest.mark.asyncio
async def test_comment_avatars_use_embedded_or_deferred_guest_lookup(
    make_parser, http, response, downloader
):
    parser = make_parser(NGAParser)
    parser.cfg.collection.max_comments = 4
    embedded = "https://img4.nga.cn/avatars/embedded.png"
    fallback = "https://img.nga.cn/avatars/lookup.jpg"
    payload = {
        "data": {
            "__U": {"7": {"avatar": f"{embedded}|.a"}},
            "__R": [
                {"lou": 1, "authorid": 7, "content": "Embedded"},
                {
                    "lou": 2,
                    "authorid": 8,
                    "content": "Lookup",
                    "comment": [{"authorid": 8, "content": "Same author"}],
                },
                {"lou": 3, "authorid": -2, "content": "Anonymous"},
                {"lou": 4, "authorid": 9, "content": "No avatar"},
            ],
        }
    }
    http.get.side_effect = [
        response(html='<h1 id="postsubject0">Thread</h1>'),
        response(html=json.dumps(payload)),
        response(html=json.dumps({"data": {"0": fallback}})),
        response(html=json.dumps({"data": {"0": ""}})),
    ]

    result = await parser.parse(*parser.search_url(CASES["nga"]["bbs_domain"].url))

    direct, lookup, anonymous, missing = result.comments
    assert http.get.call_count == 2
    assert lookup.avatar is lookup.replies[0].avatar
    assert anonymous.avatar is None

    path = downloader.download.return_value.path
    assert path is not None
    path.write_bytes(b"avatar")
    assert direct.avatar and await direct.avatar.get_path()
    assert http.get.call_count == 2
    assert lookup.avatar and await lookup.avatar.get_path()
    assert await lookup.replies[0].avatar.get_path()
    assert http.get.call_count == 3
    assert URL(http.get.call_args.args[0]).query["__act"] == "get_avatar"
    assert URL(http.get.call_args.args[0]).query["uid"] == "8"
    assert [call.args[0] for call in download_calls(downloader, ".jpg")] == [
        embedded,
        fallback,
    ]
    assert missing.avatar
    with pytest.raises(ContentUnavailableError):
        await missing.avatar.get_path()


@pytest.mark.asyncio
async def test_guest_search_filters_and_deduplicates_across_board_pages(
    make_parser, http, response
):
    parser = make_parser(NGAParser)
    http.mock_add_spec(["closed", "get", "cookie_jar"], spec_set=True)
    http.cookie_jar = CookieJar()
    first = {"tid": 100, "subject": "WOW &amp; Friends"}
    second = {"tid": 200, "subject": "New wow guide", "author": "Alice"}
    http.get.side_effect = [
        response(
            html="<script>document.cookie = 'guestJs=guest;path=/'</script>", status=403
        ),
        response(html="<title>Board</title>"),
        response(
            html=json.dumps(
                {"data": {"__T": [first, {"tid": 101, "subject": "Unrelated"}]}}
            )
        ),
        response(
            html=json.dumps(
                {
                    "data": {
                        "__T": {
                            "0": first,
                            "1": second,
                            "2": {"tid": 300, "subject": "More wow results"},
                        }
                    }
                }
            )
        ),
    ]

    results = await parser.search("fid:-7 wow", count=2)

    assert [(result.source_id, result.title) for result in results] == [
        ("100", "WOW & Friends"),
        ("200", "New wow guide"),
        ("300", "More wow results"),
    ]
    assert results[1].author.name == "Alice"
    assert parser.search_url(results[1].url)[1]["tid"] == "200"
    requests = [URL(call.args[0]).query for call in http.get.call_args_list]
    assert [query["fid"] for query in requests] == ["-7"] * 4
    assert [query.get("page") for query in requests] == [None, None, "1", "2"]
    assert "guestJs" in http.cookie_jar.filter_cookies(URL(parser.BASE_URL))
