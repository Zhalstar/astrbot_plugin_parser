"""Exercise CSDN article parsing and search."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from data.plugins.astrbot_plugin_parser.core.exception import (
    ParseException,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    ImageContent,
    MarkdownContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import CSDNParser
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import CASES, body_text


@pytest.mark.asyncio
async def test_keep_code_and_inline_image_order(make_parser, http, body_response):
    parser = make_parser(CSDNParser)
    url = "https://blog.csdn.net/ada/article/details/12345"
    http.get.side_effect = [
        body_response(
            '<h1 id="articleContentId">Article</h1><div id="content_views">'
            "<pre>  code\n    indented</pre>"
            '<img src="//i-blog.csdnimg.cn/p.png" alt="Control &amp; output">'
            '<p><a href="/guide?lang=py&amp;mode=full">After</a> '
            '<a href="mailto:ada@example.com">Contact</a></p>'
            "</div><aside>Unrelated</aside>"
        )
    ]
    result = await parser.parse(*parser.search_url(url))

    assert result.title == "Article"
    assert body_text(result) == (
        "```\n  code\n    indented\n```\n"
        "[After](https://blog.csdn.net/guide?lang=py&mode=full) Contact"
    )
    assert [type(item) for item in result.contents] == [
        MarkdownContent,
        ImageContent,
        MarkdownContent,
    ]
    image = result.contents[1]
    assert isinstance(image, ImageContent) and image.alt == "Control & output"
    http.request.assert_not_called()


@pytest.mark.asyncio
async def test_csdn_preserves_prism_code_language_and_layout(
    make_parser, http, body_response
):
    parser = make_parser(CSDNParser)
    http.get.side_effect = [
        body_response(
            '<h1 id="articleContentId">Article</h1><div id="content_views">'
            "<p>Run <code>sample()</code>.</p>"
            '<pre><code class="prism language-python">'
            '<span class="token keyword">if</span> a &lt; b:\n'
            '    <span class="token string">print("&amp;")</span><br><br>'
            '<a class="hljs-button">Copy</a>sample()\n'
            "</code></pre><p>After</p></div>"
        )
    ]
    result = await parser.parse(*parser.search_url(CASES["csdn"]["code"].url))

    (body,) = result.contents
    assert isinstance(body, MarkdownContent)
    assert body.text == (
        'Run `sample()`.\n\n```python\nif a < b:\n    print("&")\n\nsample()\n'
        "```\n\nAfter"
    )


@pytest.mark.asyncio
async def test_preserve_table_columns_and_order(make_parser, http, body_response):
    parser = make_parser(CSDNParser)
    http.get.side_effect = [
        body_response(
            '<h1 id="articleContentId">Article</h1><div id="content_views">'
            "<p>Before</p><table><thead><tr><th>Option</th><th>Notes</th></tr></thead>"
            "<tbody><tr><td>A | B</td><td><strong>x</strong>&lt;y<br>Next</td></tr>"
            "<tr><td>Default</td><td></td></tr></tbody></table>"
            "<pre>sample()</pre><p>After</p></div>"
        )
    ]
    result = await parser.parse(*parser.search_url(CASES["csdn"]["code"].url))

    (body,) = result.contents
    assert isinstance(body, MarkdownContent)
    assert body.text == (
        "Before\n\n| Option | Notes |\n| --- | --- |\n"
        r"| A \| B | **x**\<y Next |"
        "\n| Default |  |\n\n"
        "```\nsample()\n```\n\nAfter"
    )


@pytest.mark.asyncio
async def test_csdn_search_returns_selectable_articles(
    make_parser, http, body_response
):
    parser = make_parser(CSDNParser)
    first = "https://blog.csdn.net/ada/article/details/12345"
    second = "https://blog.csdn.net/alice/article/details/23456"
    http.get.side_effect = [
        body_response(
            json.dumps(
                {
                    "result_vos": [
                        {
                            "url": "https://download.csdn.net/download/12345",
                            "title": "Download",
                        },
                        {
                            "url": "https://m.blog.csdn.net/ada/article/details/12345",
                            "title": "Mobile",
                        },
                        {
                            "url": f"{first}/?tracking=1",
                            "title": "<em>Python</em> &amp; asyncio",
                            "description": "Learn <em>asyncio</em>",
                            "author": " Ada ",
                        },
                        {"url": first, "title": "Duplicate"},
                        {"url": second, "title": "Second"},
                        {
                            "url": "https://blog.csdn.net/bob/article/details/34567",
                            "title": "Beyond the configured limit",
                        },
                    ]
                }
            )
        ),
        body_response(
            '<h1 id="articleContentId">Python &amp; asyncio</h1>'
            '<div id="content_views"><p>Article body</p></div>'
        ),
    ]

    assert parser.supports_search
    results = await parser.search("  Python asyncio  ", page=2, count=2)
    assert [(item.source_id, item.url) for item in results] == [
        ("12345", first),
        ("23456", second),
        ("34567", "https://blog.csdn.net/bob/article/details/34567"),
    ]
    assert (results[0].title, results[0].summary, results[0].author.name) == (
        "Python & asyncio",
        "Learn asyncio",
        "Ada",
    )
    request = urlsplit(http.get.call_args.args[0])
    assert (request.hostname, request.path) == ("so.csdn.net", "/api/v3/search")
    assert parse_qs(request.query) == {
        "q": ["Python asyncio"],
        "t": ["blog"],
        "p": ["2"],
        "ps": ["2"],
    }
    selected = await parser.parse(*parser.search_url(results[0].url))
    assert (selected.url, selected.title, body_text(selected)) == (
        first,
        "Python & asyncio",
        "Article body",
    )


@pytest.mark.asyncio
async def test_csdn_search_distinguishes_empty_results_from_invalid_response(
    make_parser, http, body_response
):
    parser = make_parser(CSDNParser)
    http.get.side_effect = [
        body_response('{"result_vos": []}'),
        body_response("<html>Unavailable</html>"),
    ]

    assert await parser.search("no matches") == []
    with pytest.raises(ParseException):
        await parser.search("unavailable")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 521])
async def test_csdn_reads_optional_public_comments(
    make_parser, http, body_response, downloader, status
):
    parser = make_parser(CSDNParser)
    parser.cfg.collection.max_comments = 1
    url = "https://blog.csdn.net/ada/article/details/12345"
    avatar_url = "https://profile-avatar.csdnimg.cn/ada.jpg"
    http.get.side_effect = [
        body_response(
            '<h1 id="articleContentId">Article</h1><div id="content_views">Body</div>'
        )
    ]
    comments = body_response(
        json.dumps(
            {
                "code": 200,
                "data": {
                    "count": 12,
                    "list": [
                        {"info": {"content": ""}},
                        {
                            "info": {
                                "nickName": "Ada",
                                "content": "Thanks &amp; good luck!",
                                "digg": 5,
                                "avatar": avatar_url,
                            }
                        },
                        {"info": {"content": "Beyond the configured limit"}},
                    ],
                },
            }
        )
    )
    comments.status = status
    http.request.side_effect = [comments]

    result = await parser.parse(*parser.search_url(url))

    assert body_text(result) == "Body"
    http.request.assert_called_once_with(
        "POST",
        "https://blog.csdn.net/phoenix/web/v1/comment/list/12345",
        allow_redirects=False,
        params={"page": 1, "size": 1, "fold": "unfold", "commentId": ""},
        headers={"Referer": url},
    )
    if status == 200:
        assert result.comment_count == 12
        comment, second = result.comments
        assert second.text == "Beyond the configured limit"
        assert (comment.author, comment.text, comment.like_count) == (
            "Ada",
            "Thanks & good luck!",
            5,
        )
        assert comment.avatar is downloader.download.return_value
        thread = result.comment_thread
        assert thread.state == "more" and thread.next_position == 2
        http.request.side_effect = [
            body_response('{"code": 200, "data": {"list": []}}')
        ]
        last = await parser.get_comment_page(thread, thread.next_position)
        assert last.items == () and last.next_position is None
        assert http.request.call_args.kwargs["params"]["page"] == 2
        assert http.request.call_args.kwargs["params"]["size"] == 1
        assert http.request.call_args.kwargs["headers"]["Referer"] == url
        downloader.download.assert_called_once_with(avatar_url, default_suffix=".jpg")
    else:
        assert result.comments == []
        assert result.comment_count is None
