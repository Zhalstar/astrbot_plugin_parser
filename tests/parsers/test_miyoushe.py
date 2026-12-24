"""Test public Miyoushe post parsing and search."""

import json
from unittest.mock import AsyncMock, call

import pytest

from data.plugins.astrbot_plugin_parser.core.exception import ContentUnavailableError
from data.plugins.astrbot_plugin_parser.core.models import (
    GalleryContent,
    ImageContent,
    MarkdownContent,
    MediaSource,
    StickerContent,
    TextContent,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import MiyousheParser
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    CASES,
    body_text,
    contents_of_type,
    download_calls,
)


@pytest.mark.asyncio
async def test_guest_search_returns_parseable_posts_from_multiple_games(
    make_parser, http, body_response, downloader
):
    image = "https://upload-bbs.miyoushe.com/preview.jpg"
    genshin = {
        "post": {
            "post_id": "123",
            "game_id": 2,
            "subject": "Genshin guide",
            "cover": "https://example.invalid/cover.jpg",
            "images": [image],
        },
        "user": {"nickname": "Author"},
    }
    honkai = {"post": {"post_id": "456", "game_id": 6, "subject": "Honkai guide"}}
    rows = [
        {"post": {"post_id": "not-a-post", "game_id": 2, "subject": "Invalid ID"}},
        genshin,
        genshin,
        honkai,
        {"post": {"post_id": "789", "game_id": 8, "subject": "Another guide"}},
    ]
    http.get.side_effect = [
        body_response(json.dumps({"retcode": 0, "data": {"posts": rows}}))
    ]
    parser = make_parser(MiyousheParser)

    results = await parser.search(" guide ", page=2, count=2)

    assert [result.url for result in results] == [
        "https://www.miyoushe.com/ys/article/123",
        "https://www.miyoushe.com/sr/article/456",
        "https://www.miyoushe.com/zzz/article/789",
    ]
    assert [parser.search_url(result.url)[1]["id"] for result in results] == [
        result.source_id for result in results
    ]
    assert results[0].title == "Genshin guide"
    assert results[0].author.name == "Author"
    assert isinstance(results[0].cover.source, MediaSource)
    assert results[1].cover is None
    assert download_calls(downloader, ".jpg") == [
        call(image, headers={"Referer": results[0].url}, default_suffix=".jpg")
    ]
    request = http.get.call_args
    assert request.args == ("https://bbs-api.miyoushe.com/post/wapi/searchPosts",)
    assert request.kwargs["params"] == {"keyword": "guide", "size": 2, "last_id": 2}
    assert "cookie" not in {name.lower() for name in request.kwargs["headers"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "status"),
    [
        ('{"retcode":-100,"data":null}', 200),
        ('{"retcode":0,"data":{}}', 200),
        ('{"retcode":0,"data":{"posts":[]}}', 503),
    ],
)
async def test_search_reports_upstream_failure(
    make_parser, http, body_response, body, status
):
    response = body_response(body)
    response.status = status
    http.get.side_effect = [response]
    parser = make_parser(MiyousheParser)

    with pytest.raises(ContentUnavailableError):
        await parser.search("guide")


@pytest.mark.asyncio
async def test_public_post_preserves_inline_images_and_adds_videos(
    make_parser, http, body_response, downloader
):
    url = CASES["miyoushe"]["image_post"].url
    image = "https://upload-bbs.miyoushe.com/inline.jpg"
    video = "https://prod-vod-sign.miyoushe.com/video?auth_key=preview"
    mirror = "https://prod-vod-sign.miyoushe.com/video-hd?auth_key=preview"
    load_image = AsyncMock()
    downloader.download.side_effect = lambda url, **_: MediaSource.from_url(
        url, load_image
    )
    detail = {
        "post": {
            "post_id": url.rsplit("/", 1)[1],
            "subject": "Example",
            "content": f'<p>Before</p><img src="{image}"><p>After</p>',
            "images": [image, "https://example.invalid/image.jpg"],
            "created_at": 1700000000,
        },
        "user": {"nickname": "Author"},
        "vod_list": [
            {
                "duration": 10500,
                "resolutions": [
                    {"format": "MP4", "url": video},
                    {"format": "MP4", "url": mirror},
                ],
            }
        ],
    }
    http.get.side_effect = [
        body_response(json.dumps({"retcode": 0, "data": {"post": detail}}))
    ]

    parser = make_parser(MiyousheParser)
    result = await parser.parse(*parser.search_url(url))

    assert result.title == "Example"
    assert body_text(result) == "Before\nAfter"
    assert result.author and result.author.name == "Author"
    assert result.timestamp == 1700000000
    assert list(map(type, result.contents)) == [
        MarkdownContent,
        ImageContent,
        MarkdownContent,
        VideoContent,
    ]
    assert contents_of_type(result, VideoContent)[0].duration == 10.5
    assert download_calls(downloader, ".jpg") == [
        call(image, headers={"Referer": url}, default_suffix=".jpg")
    ]
    assert download_calls(downloader, ".mp4")[-1].args == (video,)
    assert download_calls(downloader, ".mp4")[-1].kwargs["backup_urls"] == (mirror,)
    assert http.get.call_args.kwargs["params"] == {"post_id": detail["post"]["post_id"]}
    load_image.assert_not_awaited()


@pytest.mark.asyncio
async def test_image_post_preserves_its_gallery(
    make_parser, http, body_response, downloader
):
    url = CASES["miyoushe"]["image_post"].url
    images = [f"https://upload-bbs.miyoushe.com/{name}.jpg" for name in ("one", "two")]
    post = {
        "post_id": url.rsplit("/", 1)[1],
        "content": json.dumps({"describe": "An album"}),
        "images": images,
    }
    http.get.side_effect = [
        body_response(json.dumps({"retcode": 0, "data": {"post": {"post": post}}}))
    ]
    parser = make_parser(MiyousheParser)

    result = await parser.parse(*parser.search_url(url))

    description, album = result.contents
    assert isinstance(description, TextContent) and description.text == "An album"
    assert isinstance(album, GalleryContent)
    assert [type(item) for item in album.items] == [ImageContent, ImageContent]
    assert [request.args[0] for request in download_calls(downloader, ".jpg")] == images


@pytest.mark.asyncio
async def test_public_post_omits_linked_image_overlays(
    make_parser, http, body_response
):
    url = CASES["miyoushe"]["image_post"].url
    first = "https://upload-bbs.miyoushe.com/first.png"
    second = "https://upload-bbs.miyoushe.com/second.png"
    overlay = (
        '<div class="ql-image-mask"><div class="ql-image-link">超链图片</div></div>'
    )
    post = {
        "post_id": url.rsplit("/", 1)[1],
        "content": (
            "<p>Before</p>"
            f'<div class="ql-image"><div class="ql-image-box"><img src="{first}">'
            f"</div>{overlay}</div>"
            "<p>超链图片</p>"
            f'<div class="ql-image"><div class="ql-image-box"><img src="{second}">'
            f"</div>{overlay}</div>"
            "<p>After</p>"
        ),
    }
    http.get.side_effect = [
        body_response(json.dumps({"retcode": 0, "data": {"post": {"post": post}}}))
    ]
    parser = make_parser(MiyousheParser)

    result = await parser.parse(*parser.search_url(url))

    assert body_text(result) == "Before\n超链图片\nAfter"
    assert list(map(type, result.contents)) == [
        MarkdownContent,
        ImageContent,
        MarkdownContent,
        ImageContent,
        MarkdownContent,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 403])
async def test_post_preview_survives_optional_comment_request(
    make_parser, http, body_response, status
):
    url = CASES["miyoushe"]["image_post"].url
    post_id = url.rsplit("/", 1)[1]
    post = {"post_id": post_id, "subject": "Example", "content": "Main post"}
    stat = {"like_num": 5, "bookmark_num": 0, "forward_num": 16}
    http.get.side_effect = [
        body_response(
            json.dumps({"retcode": 0, "data": {"post": {"post": post, "stat": stat}}})
        )
    ]
    reply = {
        "reply": {
            "struct_content": '[{"insert":"Example reply"}]',
            "created_at": 1700000000,
        },
        "user": {"nickname": "Reader"},
        "stat": {"like_num": 2},
    }
    another = {**reply, "reply": {"struct_content": '[{"insert":"Another reply"}]'}}
    comment_response = body_response(
        json.dumps(
            {
                "retcode": 0,
                "data": {
                    "list": [reply, another],
                    "total_reply_num": 2,
                    "is_last": False,
                    "last_id": "19",
                },
            }
        )
    )
    comment_response.status = status
    http.request.side_effect = [comment_response]
    parser = make_parser(MiyousheParser)
    parser.cfg.collection.max_comments = 1
    result = await parser.parse(*parser.search_url(url))
    assert body_text(result) == "Main post"
    assert (result.like_count, result.favorite_count, result.share_count) == (5, 0, 16)
    assert [comment.text for comment in result.comments] == (
        ["Example reply", "Another reply"] if status == 200 else []
    )
    assert result.comment_count == (2 if status == 200 else None)
    assert http.request.call_args.kwargs["params"]["size"] == "1"
    thread = result.comment_thread
    if status != 200:
        assert thread.state == "retry_first"
        return
    assert thread.state == "more" and thread.next_position == "19"
    http.request.side_effect = [
        body_response('{"retcode":0,"data":{"list":[],"is_last":true}}')
    ]
    last = await parser.get_comment_page(thread, thread.next_position)
    assert http.request.call_args.kwargs["params"]["last_id"] == "19"
    assert last.items == () and last.next_position is None


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog_status", [200, 503])
async def test_comment_stickers_preserve_order_and_fallback(
    make_parser, http, body_response, downloader, catalog_status
):
    url = "https://www.miyoushe.com/ys/article/58855369"
    first = "_(芙宁娜-好无聊)"
    second = "_(玛拉妮-观察)"
    unknown = "_(未知表情)"
    first_icon = "https://bbs-static.miyoushe.com/furina.png"
    second_icon = "https://bbs-static.miyoushe.com/mualani.png"
    post = {"post_id": "58855369", "content": "Post"}
    parent = {
        "reply": {
            "struct_content": json.dumps([{"insert": f"Before{first}{unknown}"}])
        },
        "user": {},
        "stat": {},
        "sub_replies": [
            {
                "reply": {
                    "struct_content": json.dumps([{"insert": f"{second}{first}After"}])
                },
                "user": {},
                "stat": {},
            }
        ],
    }
    catalog = {
        "retcode": 0,
        "data": {
            "list": [
                {"list": [{"name": first[2:-1], "icon": first_icon}]},
                {"list": [{"name": second[2:-1], "icon": second_icon}]},
            ]
        },
    }
    http.get.side_effect = [
        body_response(json.dumps({"retcode": 0, "data": {"post": {"post": post}}}))
    ]
    catalog_response = body_response(json.dumps(catalog))
    catalog_response.status = catalog_status
    http.request.side_effect = [
        body_response(json.dumps({"retcode": 0, "data": {"list": [parent]}})),
        catalog_response,
    ]
    downloader.download.side_effect = lambda url, **_: MediaSource.from_url(
        url, AsyncMock()
    )
    parser = make_parser(MiyousheParser)
    parser.cfg.collection.max_comments = 1

    result = await parser.parse(*parser.search_url(url))

    (comment,) = result.comments
    (reply,) = comment.replies
    assert comment.text == f"Before{first}{unknown}"
    assert reply.text == f"{second}{first}After"
    if catalog_status != 200:
        (comment_text,) = comment.contents
        (reply_text,) = reply.contents
        assert (
            isinstance(comment_text, TextContent) and comment_text.text == comment.text
        )
        assert isinstance(reply_text, TextContent) and reply_text.text == reply.text
        downloader.download.assert_not_called()
        return

    before, first_sticker, unknown_text = comment.contents
    assert isinstance(before, TextContent) and before.text == "Before"
    assert isinstance(first_sticker, StickerContent) and first_sticker.block is False
    assert first_sticker.source.url == first_icon
    assert isinstance(unknown_text, TextContent) and unknown_text.text == unknown
    second_sticker, repeated, after = reply.contents
    assert (
        isinstance(second_sticker, StickerContent)
        and second_sticker.source.url == second_icon
    )
    assert (
        isinstance(repeated, StickerContent) and repeated.source is first_sticker.source
    )
    assert isinstance(after, TextContent) and after.text == "After"


@pytest.mark.asyncio
async def test_rejects_a_response_for_a_different_post(
    make_parser, http, body_response
):
    url = CASES["miyoushe"]["image_post"].url
    http.get.side_effect = [
        body_response(
            '{"retcode":0,"data":{"post":{"post":{"post_id":"1","subject":"Other post"}}}}'
        )
    ]
    parser = make_parser(MiyousheParser)
    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(url))


@pytest.mark.asyncio
@pytest.mark.parametrize("region", ["cn_gf01", "cn_qd01"])
async def test_ugc_level_checks_region_and_loads_published_media(
    make_parser, http, body_response, downloader, region
):
    url = CASES["miyoushe"]["ugc_level"].url
    level_id = "28498621183"
    image = "https://ugc-upload.mihoyo.com/pictures/preview.png"
    video = "https://prod-vod-sign.miyoushe.com/video.mp4"
    info = {
        "level_id": level_id,
        "region": region,
        "level_name": "Star Realm",
        "level_intro": "About the level",
        "desc": "About the level",
        "images": [{"url": image}],
        "video_info": {"video_url": video, "video_cover": image},
    }
    http.post.side_effect = [
        body_response(
            json.dumps(
                {
                    "retcode": 0,
                    "data": {
                        "resp_map": {
                            "level_detail": {
                                "data": {"level_detail_response": {"level_info": info}}
                            },
                            "developer_info": {
                                "data": {
                                    "developer_news_response": {
                                        "developer": {
                                            "mys_user_info": {"nickname": "Creator"}
                                        }
                                    }
                                }
                            },
                        }
                    },
                }
            )
        )
    ]
    parser = make_parser(MiyousheParser)
    if region != "cn_gf01":
        with pytest.raises(ContentUnavailableError):
            await parser.parse(*parser.search_url(url))
        return
    result = await parser.parse(*parser.search_url(url))

    assert result.url == url
    assert result.title == "Star Realm" and body_text(result) == "About the level"
    assert result.author and result.author.name == "Creator"
    assert list(map(type, result.contents)) == [TextContent, ImageContent, VideoContent]
    assert download_calls(downloader, ".mp4")[-1].args == (video,)
    assert http.post.call_args.kwargs["json"]["level_id"] == int(level_id)
