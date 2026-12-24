"""Exercise public Douban previews without contacting Douban."""

import json
from unittest.mock import call

import pytest

from data.plugins.astrbot_plugin_parser.core.exception import (
    ContentUnavailableError,
    ParseException,
    VerificationRequiredError,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    GalleryContent,
    ImageContent,
    MarkdownContent,
    MediaSource,
    TextContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import DoubanParser
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    CASES,
    body_text,
    contents_of_type,
    download_calls,
)


@pytest.mark.asyncio
async def test_search_normalizes_both_subject_types_and_defers_covers(
    make_parser, http, body_response, downloader
):
    parser = make_parser(DoubanParser)
    cover = "https://img3.doubanio.com/cover.jpg"
    movie = {
        "id": "1084336",
        "title": " 小王子 ",
        "year": "2015",
        "sub_title": "Le Petit Prince",
        "img": cover,
        "url": "https://example.invalid/untrusted",
    }
    book = {
        "id": "1084336",
        "title": "小王子",
        "year": "2003",
        "author_name": "安东尼·德·圣-埃克苏佩里",
        "pic": "https://doubanio.com.example.invalid/cover.jpg",
    }
    http.get.side_effect = [
        body_response(json.dumps([movie, movie, None, {**movie, "id": "../1"}])),
        body_response(json.dumps([book, {**book, "title": "  "}])),
    ]

    assert parser.supports_search
    film, novel = await parser.search(" 小王子 ")

    assert film.source_id == "movie:1084336"
    assert novel.source_id == "book:1084336"
    assert film.platform.name == novel.platform.name == "douban"
    assert film.title == novel.title == "小王子"
    assert film.summary == "电影 · 2015"
    assert novel.summary == "图书 · 2003"
    assert film.author.name == movie["sub_title"]
    assert novel.author.name == book["author_name"]
    assert isinstance(film.cover.source, MediaSource)
    assert novel.cover is None
    assert film.url == "https://movie.douban.com/subject/1084336/"
    assert novel.url == "https://book.douban.com/subject/1084336/"
    for item in (film, novel):
        assert parser.search_url(item.url)[1][3] == "1084336"
    assert download_calls(downloader, ".jpg") == [
        call(cover, default_suffix=".jpg", headers={"Referer": film.url})
    ]
    assert [request.args[0] for request in http.get.call_args_list] == [
        "https://movie.douban.com/j/subject_suggest?q=%E5%B0%8F%E7%8E%8B%E5%AD%90",
        "https://book.douban.com/j/subject_suggest?q=%E5%B0%8F%E7%8E%8B%E5%AD%90",
    ]


@pytest.mark.asyncio
async def test_search_preserves_complete_unpaginated_suggestions(
    make_parser, http, body_response
):
    parser = make_parser(DoubanParser)
    movies = [{"id": str(n), "title": f"Movie {n}"} for n in (1, 2, 3)]
    books = [{"id": str(n), "title": f"Book {n}"} for n in (1, 2)]
    http.get.side_effect = lambda url, **kwargs: body_response(
        json.dumps(movies if "movie.douban.com" in url else books)
    )

    first = await parser.search("sample", count=2)
    assert [item.source_id for item in first] == [
        "movie:1",
        "book:1",
        "movie:2",
        "book:2",
        "movie:3",
    ]
    assert http.get.call_count == 2
    http.get.reset_mock()
    assert await parser.search("sample", page=2, count=2) == []
    assert await parser.search("  ") == []
    assert await parser.search("sample", count=0) == []
    http.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("movie_body", "book_body", "expected"),
    [
        ('[{"id":"1","title":"Movie"}]', "<html>denied</html>", ["movie:1"]),
        ('{"msg":"blocked"}', '[{"id":"1","title":"Book"}]', ["book:1"]),
        ("[]", "[]", []),
        ("<html>denied</html>", '{"msg":"blocked"}', None),
    ],
)
async def test_search_preserves_available_results_and_rejects_failed_responses(
    make_parser, http, body_response, movie_body, book_body, expected
):
    parser = make_parser(DoubanParser)
    http.get.side_effect = [body_response(movie_body), body_response(book_body)]

    if expected is None:
        with pytest.raises(ParseException):
            await parser.search("sample")
    else:
        assert [item.source_id for item in await parser.search("sample")] == expected


@pytest.mark.asyncio
async def test_movie_keeps_canonical_url_and_orders_summary_before_cover(
    make_parser, http, response, body_response, downloader
):
    parser = make_parser(DoubanParser)
    url = CASES["douban"]["movie"].url
    cover = "https://img.doubanio.com/cover.jpg"
    http.get.side_effect = [
        response(status=302, headers={"Location": url}),
        body_response(
            '<h1>Sample movie</h1><div id="info">'
            '<a rel="v:directedBy">Sample director</a><br>2024</div>'
            '<span class="rating_num">8.5</span>'
            '<meta itemprop="bestRating" content="10">'
            '<span property="v:votes">1234</span>'
            '<div id="link-report"><span class="all">Full synopsis</span></div>'
            f'<div id="mainpic"><img src="{cover}"></div>'
        ),
    ]

    result = await parser.parse(*parser.search_url(url))

    assert result.url == url
    assert result.title == "Sample movie"
    assert result.author is not None and result.author.name == "Sample director"
    assert body_text(result).splitlines() == [
        "Sample director",
        "2024",
        "豆瓣评分 8.5",
        "",
        "Full synopsis",
    ]
    assert result.extra["platform_metrics"] == {
        "rating": {"value": 8.5, "scale": 10, "vote_count": 1234}
    }
    description, image = result.contents
    assert isinstance(description, TextContent)
    assert isinstance(image, ImageContent)
    assert description.text.endswith("Full synopsis")
    assert download_calls(downloader, ".jpg") == [
        call(cover, headers={"Referer": url}, default_suffix=".jpg")
    ]
    assert all(
        call.kwargs["allow_redirects"] is False for call in http.get.call_args_list
    )


@pytest.mark.asyncio
async def test_mobile_book_uses_description_and_skips_untrusted_cover(
    make_parser, http, body_response, downloader
):
    parser = make_parser(DoubanParser)
    url = CASES["douban"]["book"].url
    http.get.side_effect = [
        body_response(
            '<h1 class="sub-title">Sample book</h1><div class="sub-info">'
            '<p class="sub-original-title">Original title</p>'
            '<p class="sub-meta">Sample publisher</p></div>'
            '<meta itemprop="ratingValue" content="0.0">'
            '<meta property="og:description" content="Book synopsis">'
            '<meta property="og:image" content="https://example.invalid/cover.jpg">'
        )
    ]

    result = await parser.parse(*parser.search_url(url))

    assert result.url == url
    assert result.title == "Sample book"
    assert result.author is None
    assert body_text(result).splitlines() == [
        "Original title",
        "Sample publisher",
        "Book synopsis",
    ]
    assert not contents_of_type(result, ImageContent)
    assert not download_calls(downloader, ".jpg")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("https://sec.douban.com/verify", VerificationRequiredError),
        ("/movie/subject/123456/", ContentUnavailableError),
        ("https://example.invalid/movie/subject/1292052/", ContentUnavailableError),
    ],
)
async def test_subject_redirect_must_stay_on_same_item(
    make_parser, http, response, body_response, location, expected
):
    parser = make_parser(DoubanParser)
    url = CASES["douban"]["movie"].url
    http.get.side_effect = [
        response(status=302, headers={"Location": location}),
        body_response('<h1>Different page</h1><div id="info">Details</div>'),
    ]

    with pytest.raises(expected):
        await parser.parse(*parser.search_url(url))

    assert http.get.call_count == (1 if "example.invalid" in location else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sample", "topic_id", "layout", "expected_types"),
    [
        (
            "desktop_group_topic",
            "490753319",
            "horizontal",
            [MarkdownContent, GalleryContent],
        ),
        (
            "mobile_group_topic",
            "472573751",
            "vertical",
            [MarkdownContent, ImageContent, MarkdownContent],
        ),
    ],
)
async def test_group_topic_preserves_body_photo_order(
    make_parser,
    http,
    body_response,
    downloader,
    sample,
    topic_id,
    layout,
    expected_types,
):
    parser = make_parser(DoubanParser)
    url = CASES["douban"][sample].url
    share_url = f"https://www.douban.com/group/topic/{topic_id}/?_spm_id=sample"
    image = "https://img.doubanio.com/post.jpg"
    external = "https://example.invalid/post.jpg"
    html = "<p>First paragraph</p>"
    if layout == "vertical":
        html += f'<img data-src="{image}"><p>After the photo</p>'
    html += f'<img src="{external}">'
    http.get.side_effect = [
        body_response(
            json.dumps(
                {
                    "id": topic_id,
                    "title": "Sample topic",
                    "author": {"name": "Sample author"},
                    "url": share_url,
                    "content": html,
                    "image_layout": layout,
                    "create_time": "2026-06-14 10:48:29",
                    "photos": [{"image": {"large": {"url": image}}}],
                }
            )
        )
    ]

    result = await parser.parse(*parser.search_url(url))

    assert result.url == share_url
    assert result.title == "Sample topic"
    assert result.author and result.author.name == "Sample author"
    assert result.timestamp == 1781405309
    assert [type(item) for item in result.contents] == expected_types
    if layout == "horizontal":
        gallery = result.contents[-1]
        assert isinstance(gallery, GalleryContent)
        (item,) = gallery.items
        assert isinstance(item, ImageContent)
    assert body_text(result).splitlines()[0] == "First paragraph"
    assert download_calls(downloader, ".jpg") == [
        call(image, default_suffix=".jpg", headers={"Referer": share_url})
    ]


@pytest.mark.asyncio
async def test_douban_topic_offset_counts_only_ordinary_rows(
    make_parser, http, body_response
):
    parser = make_parser(DoubanParser)
    parser.cfg.collection.max_comments = 1
    http.get.side_effect = [
        body_response('{"id":"123", "title":"Topic", "content":"<p>Body</p>"}')
    ]
    popular = {"id": "1", "text": "Popular", "author": {"name": "Ada"}}
    ordinary = {"id": "2", "text": "Ordinary", "author": {"name": "Bob"}}
    http.request.side_effect = [
        body_response(
            json.dumps({"popular_comments": [popular], "comments": [ordinary]})
        ),
        body_response(json.dumps({"popular_comments": [popular], "comments": []})),
    ]

    post = await parser.parse(
        *parser.search_url("https://www.douban.com/group/topic/123/")
    )

    assert [comment.text for comment in post.comments] == ["Popular", "Ordinary"]
    thread = post.comment_thread
    assert thread.state == "more" and thread.next_position == 1
    last = await parser.get_comment_page(thread, thread.next_position)
    assert http.request.call_args.kwargs["params"] == {"count": "1", "start": "1"}
    assert last.items == () and last.next_position is None


@pytest.mark.asyncio
async def test_group_topic_rejects_mismatched_api_result(
    make_parser, http, body_response
):
    parser = make_parser(DoubanParser)
    url = CASES["douban"]["desktop_group_topic"].url
    http.get.side_effect = [body_response('{"id":"123","title":"Unrelated topic"}')]

    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(url))
