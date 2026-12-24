"""Test AcFun videos and community posts."""

import json
from unittest.mock import call
from urllib.parse import urlsplit

import pytest

from data.plugins.astrbot_plugin_parser.core.constants import COMMON_HEADER
from data.plugins.astrbot_plugin_parser.core.exception import (
    ParseException,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    GalleryContent,
    ImageContent,
    MediaSource,
    StickerContent,
    TextContent,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers.acfun import AcfunParser
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    CASES,
    body_text,
    contents_of_type,
    download_calls,
)

MOMENT = CASES["acfun"]["moment"]


@pytest.mark.asyncio
async def test_search_maps_video_results_and_uses_acfun_pagination(
    make_parser, http, response
):
    parser = make_parser(AcfunParser)
    http.get.side_effect = None
    http.get.return_value = response(
        {
            "result": 0,
            "totalNum": 2,
            "videoList": [
                {
                    "videoId": "25663087",
                    "contentId": "30405460",
                    "id": "30405460",
                    "title": "Python tutorial",
                    "userName": "Example creator",
                    "playDuration": "36:41",
                    "viewCount": 5588,
                    "viewCountInfo": "5588次播放",
                    "coverUrl": "https://cdn.example/cover.jpg",
                },
                {"title": "Missing video ID"},
                {
                    "videoId": "12345678",
                    "contentId": "22334455",
                    "title": "Second result",
                },
            ],
        }
    )

    item, second = await parser.search("python", page=2, count=1)

    assert parser.supports_search
    assert (second.source_id, second.title) == ("22334455", "Second result")
    assert item.platform.name == "acfun"
    assert item.source_id == "30405460"
    assert item.title == "Python tutorial"
    assert item.url == "https://www.acfun.cn/v/ac30405460"
    assert item.summary == ""
    assert isinstance(item.cover.source, MediaSource)
    assert download_calls(parser.downloader, ".jpg") == [
        call("https://cdn.example/cover.jpg", default_suffix=".jpg")
    ]
    assert item.author.name == "Example creator"
    assert item.duration == 2201
    assert item.view_count == 5588
    assert http.get.call_args.args == (
        "https://www.acfun.cn/rest/pc-direct/search/video",
    )
    assert http.get.call_args.kwargs["params"] == {
        "keyword": "python",
        "pCursor": 2,
    }


@pytest.mark.asyncio
async def test_search_rejects_unsuccessful_acfun_response(make_parser, http, response):
    parser = make_parser(AcfunParser)
    http.get.side_effect = None
    http.get.return_value = response({"result": 1, "videoList": []})

    with pytest.raises(ParseException, match="AcFun video search failed"):
        await parser.search("python")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"result": 0},
        {"result": 0, "videoList": None},
        {"result": 0, "videoList": {}},
    ],
)
async def test_search_rejects_malformed_video_list(
    payload, make_parser, http, response
):
    parser = make_parser(AcfunParser)
    http.get.side_effect = None
    http.get.return_value = response(payload)

    with pytest.raises(ParseException, match="invalid response"):
        await parser.search("python")


@pytest.mark.asyncio
async def test_search_accepts_empty_video_list(make_parser, http, response):
    parser = make_parser(AcfunParser)
    http.get.side_effect = None
    http.get.return_value = response({"result": 0, "videoList": []})

    assert await parser.search("python") == []


@pytest.mark.asyncio
async def test_moment_extracts_text_and_uses_each_image_once(
    make_parser, http, response, downloader
):
    parser = make_parser(AcfunParser)
    image = "https://cdn.example/photo.jpg"
    second = "https://cdn.example/second.jpg"
    http.get.side_effect = [
        response(
            {
                "moment": {
                    "text": "Community post",
                    "user": {"name": "Alice"},
                    "imgs": [
                        {"expandedUrl": image},
                        {"originUrl": image},
                        {"originUrl": second},
                    ],
                }
            }
        )
    ]

    result = await parser.parse(*parser.search_url(MOMENT.url))

    assert result.url == MOMENT.url
    assert body_text(result) == "Community post"
    assert result.author and result.author.name == "Alice"
    gallery = result.contents[-1]
    assert isinstance(gallery, GalleryContent)
    assert [type(item) for item in gallery.items] == [ImageContent, ImageContent]
    assert http.get.call_args.kwargs["params"] == {
        "momentId": urlsplit(MOMENT.url).path.rstrip("/").rsplit("/", 1)[-1]
    }
    assert [request.args[0] for request in download_calls(downloader, ".jpg")] == [
        image,
        second,
    ]
    http.request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False], ids=["available", "unavailable"])
async def test_moment_loads_optional_comments(
    available, make_parser, http, response, body_response, downloader
):
    parser = make_parser(AcfunParser)
    parser.cfg.collection.max_comments = 1
    http.get.side_effect = [response({"moment": {"text": "Community post"}})]
    payload = {
        "result": 0,
        "commentCount": 2,
        "rootComments": [
            {
                "userName": "Bob",
                "content": "First comment",
                "timestamp": 1_700_000_000_123,
                "likeCount": 5,
                "subCommentCount": 1,
                "deviceModel": " OnePlus PLU110 ",
                "isSticky": True,
                "avatarImage": "https://tx-free-imgs.acfun.cn/frame.png",
                "headUrl": [{"url": "https://tx-free-imgs2.acfun.cn/avatar.png"}],
            },
            {"userName": "Carol", "content": "Second comment"},
        ],
    }
    http.request.side_effect = [
        body_response(json.dumps(payload)) if available else response(status=503)
    ]

    result = await parser.parse(*parser.search_url(MOMENT.url))

    assert body_text(result) == "Community post"
    assert http.request.call_args.kwargs["params"] == {
        "sourceId": urlsplit(MOMENT.url).path.rsplit("/", 1)[-1],
        "sourceType": 4,
        "page": 1,
    }
    if not available:
        assert result.comments == []
        assert result.comment_count is None
        assert result.comment_thread.state == "retry_first"
        return
    assert result.comment_count == 2
    comment, second = result.comments
    assert (second.author, second.text) == ("Carol", "Second comment")
    assert (comment.author, comment.text) == ("Bob", "First comment")
    assert comment.timestamp == 1_700_000_000
    assert comment.like_count == 5
    assert comment.reply_count == 1
    assert comment.device == "OnePlus PLU110"
    assert comment.pinned
    assert comment.avatar is downloader.download.return_value
    downloader.download.assert_called_once_with(
        "https://tx-free-imgs2.acfun.cn/avatar.png",
        default_suffix=".jpg",
        backup_urls=(),
    )

    thread = result.comment_thread
    assert thread.state == "more" and thread.next_position == 2
    http.request.side_effect = [
        body_response(
            json.dumps(
                {
                    "result": 0,
                    "totalPage": 2,
                    "rootComments": [{"commentId": 3, "content": "Last comment"}],
                }
            )
        )
    ]
    last = await parser.get_comment_page(thread, thread.next_position)
    assert [(item.source_id, item.text) for item in last.items] == [
        ("3", "Last comment")
    ]
    assert last.next_position is None
    assert http.request.call_args.kwargs["params"]["page"] == 2


@pytest.mark.asyncio
async def test_moment_rejects_deleted_post(make_parser, http, response):
    parser = make_parser(AcfunParser)
    http.get.side_effect = [response({})]

    with pytest.raises(ParseException):
        await parser.parse(*parser.search_url(MOMENT.url))


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False], ids=["available", "unavailable"])
async def test_comment_stickers_preserve_order_and_unknown_text(
    available, make_parser, http, response, body_response, downloader
):
    parser = make_parser(AcfunParser)
    parser.cfg.collection.max_comments = 1
    token = "[emot=acfun,2789/]"
    unknown = "[emot=acfun,999999/]"
    heading = "Before "
    text = f"{heading}{token}{token}{unknown}"
    image_url = "https://tx-free-imgs2.acfun.cn/sticker"
    http.get.side_effect = [
        response({"moment": {"text": "Community post"}}) for _ in range(2)
    ]
    comments = json.dumps({"result": 0, "rootComments": [{"content": text}]})
    catalog = {
        "result": 0,
        "emotionPackageList": [
            {
                "emotions": [
                    {
                        "id": 2789,
                        "bigImageInfo": {
                            "thumbnailImage": {
                                "cdnUrls": [
                                    {"url": image_url.replace("https:", "http:")}
                                ]
                            }
                        },
                    }
                ]
            }
        ],
    }
    http.request.side_effect = [
        body_response(comments),
        body_response(json.dumps(catalog)) if available else response(status=503),
        body_response(comments),
    ]

    for _ in range(2):
        result = await parser.parse(*parser.search_url(MOMENT.url))
        (comment,) = result.comments
        assert comment.text == text
        if available:
            before, first, second, after = comment.contents
            assert isinstance(before, TextContent) and before.text == heading
            assert isinstance(first, StickerContent) and first.alt == token
            assert second is first
            assert isinstance(after, TextContent) and after.text == unknown
        else:
            (fallback,) = comment.contents
            assert isinstance(fallback, TextContent) and fallback.text == text

    assert [request.args[0] for request in http.request.call_args_list] == [
        "GET",
        "POST",
        "GET",
    ]
    if available:
        assert download_calls(downloader, ".png") == [
            call(image_url, default_suffix=".png"),
            call(image_url, default_suffix=".png"),
        ]
    else:
        downloader.download.assert_not_called()


@pytest.mark.asyncio
async def test_video_extracts_playlist_and_separates_preview_card(
    make_parser, http, response, body_response, tmp_path, downloader, ytdlp_downloader
):
    parser = make_parser(AcfunParser, cookies="acfun_cookie=example")
    parser.cfg.collection.max_comments = 3
    playlist = "https://cdn.example/playlist.m3u8"
    metadata = {
        "title": "Sample video",
        "description": "Video description",
        "likeCountShow": "18",
        "user": {"name": "Alice"},
        "currentVideoInfo": {
            "ksPlayJson": json.dumps(
                {
                    "adaptationSet": [
                        {
                            "representation": [
                                {"url": playlist, "width": 1280, "height": 720}
                            ]
                        }
                    ]
                }
            )
        },
    }
    # Ajaxpipe embeds the JSON in an escaped script fragment.
    script_data = json.dumps(json.dumps(metadata))[1:-1]
    http.get.side_effect = [
        response(html=f"<script>window.videoInfo = {script_data}</script>")
    ]
    http.request.side_effect = [
        body_response(
            json.dumps(
                {
                    "result": 0,
                    "commentCount": 2,
                    "rootComments": [
                        {
                            "userName": "Bob",
                            "content": "Video comment",
                            "avatarImage": "https://tx-free-imgs.acfun.cn/frame.png",
                            "headUrl": [
                                {"url": "https://tx-free-imgs2.acfun.cn/avatar.png"}
                            ],
                            "userHeadImgInfo": {
                                "thumbnailImageCdnUrl": "https://imgs.aixifan.com/avatar.png"
                            },
                        },
                        {
                            "userName": "Carol",
                            "content": "Comment with a frame only",
                            "avatarImage": "https://tx-free-imgs.acfun.cn/frame.png",
                            "deviceModel": 123,
                        },
                    ],
                }
            )
        )
    ]
    case = CASES["acfun"]["video"]
    acid = int(urlsplit(case.url).path.rstrip("/").rsplit("/ac", 1)[-1])
    destination = tmp_path / f"ac{acid}.mp4"
    destination.write_bytes(b"video")

    async def load_video():
        return destination

    download = ytdlp_downloader.download_hls_video
    download.return_value = MediaSource.from_url(playlist, load_video)
    result = await parser.parse(*parser.search_url(case.url))

    (video,) = contents_of_type(result, VideoContent)
    assert video.source.url == playlist
    assert video.dimensions == (1280, 720)
    assert await video.source.get_path() == destination
    download.assert_called_once_with(
        playlist,
        video_name=f"acfun_{acid}_remuxed.mp4",
        legacy_cache_name=f"acfun_{acid}.mp4",
    )
    assert result.title == "Sample video"
    assert result.like_count == 18
    assert contents_of_type(result, VideoContent)[0].description == "Video description"
    assert result.author and result.author.name == "Alice"
    assert result.contents == [video]
    comment, framed_comment = result.comments
    assert (comment.author, comment.text) == ("Bob", "Video comment")
    assert comment.avatar is downloader.download.return_value
    assert comment.device == ""
    assert framed_comment.avatar is None
    assert framed_comment.device == ""
    downloader.download.assert_called_once_with(
        "https://tx-free-imgs2.acfun.cn/avatar.png",
        default_suffix=".jpg",
        backup_urls=("https://imgs.aixifan.com/avatar.png",),
    )
    http.request.assert_called_once_with(
        "GET",
        "https://www.acfun.cn/rest/pc-direct/comment/list",
        params={"sourceId": str(acid), "sourceType": 3, "page": 1},
        headers=COMMON_HEADER,
        allow_redirects=False,
    )
