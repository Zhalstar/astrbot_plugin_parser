"""Test YouTube media selection."""

import json
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from yt_dlp.utils import DownloadError

from data.plugins.astrbot_plugin_parser.core.downloaders import AiohttpDownloader
from data.plugins.astrbot_plugin_parser.core.downloaders.ytdlp import (
    YtDlpDownloader,
    YtDlpVideoInfo,
)
from data.plugins.astrbot_plugin_parser.core.exception import DurationLimitException
from data.plugins.astrbot_plugin_parser.core.models import (
    GalleryContent,
    ImageContent,
    TextContent,
    VideoChapter,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers.youtube import YouTubeParser
from data.plugins.astrbot_plugin_parser.core.public_api import serialize_post
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    CASES,
    contents_of_type,
    download_calls,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duration", "width", "height", "dimensions"),
    [
        pytest.param(35, 1280, 720, (1280, 720), id="video"),
        pytest.param(35, 1280, None, None, id="missing-height"),
        pytest.param(35, 0, 720, None, id="zero-width"),
        pytest.param(61, 1280, 720, (1280, 720), id="over-download-limit"),
    ],
)
async def test_video_metadata_is_preserved_regardless_of_download_limit(
    duration,
    width,
    height,
    dimensions,
    make_parser,
    monkeypatch,
    http,
    response,
    downloader,
    ytdlp_downloader,
):
    parser = make_parser(YouTubeParser)
    cover = "https://cdn.example/cover.jpg"
    direct_url = "https://cdn.example/video.mp4"
    manual = "https://www.youtube.com/api/timedtext?lang=en&fmt=vtt"
    automatic = "https://www.youtube.com/api/timedtext?lang=en&fmt=srt"
    fetch_subtitle = AsyncMock()

    async def write_subtitle(url, path, **kwargs):
        await fetch_subtitle(url)
        path.write_text("WEBVTT\n", encoding="utf-8")
        return "text/vtt"

    parser.subtitle_downloader = AiohttpDownloader(parser.cfg)
    monkeypatch.setattr(parser.subtitle_downloader, "_download_once", write_subtitle)
    ytdlp_downloader.extract_info.return_value = YtDlpVideoInfo(
        title="Sample video",
        channel="Sample channel",
        uploader="alice",
        duration=duration,
        timestamp=1700000000,
        thumbnail=cover,
        description="Original description",
        channel_id="UCsample",
        id="abcdefghijk",
        width=width,
        height=height,
        url=direct_url,
        size=123456,
        like_count=26,
        view_count=2000,
        tags=("Nature", "Travel"),
        chapters=(VideoChapter("Intro", 0, 12),),
        subtitles={
            "en": [
                {"url": manual, "ext": "vtt", "name": "English"},
                {"url": "https://untrusted.invalid/subtitle.vtt", "ext": "vtt"},
            ]
        },
        automatic_captions={"en": [{"url": automatic, "ext": "srt"}]},
    )
    http.post.side_effect = [
        response(
            {
                "metadata": {
                    "channelMetadataRenderer": {
                        "title": "Alice",
                        "description": "Channel description",
                        "avatar": {"thumbnails": []},
                    }
                }
            }
        )
    ]
    url = CASES["youtube"]["video"].url
    if duration > parser.cfg.max_duration:
        real_downloader = YtDlpDownloader(parser.cfg)
        monkeypatch.setattr(
            real_downloader, "extract_info", ytdlp_downloader.extract_info
        )
        monkeypatch.setattr(parser.ytdlp, "download", real_downloader.download)

    result = await parser.parse(*parser.search_url(url))

    assert result.title == "Sample video"
    assert result.author and result.author.name == "Alice"
    assert result.author.source_id == "UCsample"
    assert result.author.profile_url == "https://www.youtube.com/channel/UCsample"
    assert result.timestamp == 1700000000
    assert result.duration == duration
    assert result.like_count == 26
    assert result.view_count == 2000
    assert result.tags == ("Nature", "Travel")
    assert http.post.call_args.kwargs["json"]["browseId"] == "UCsample"
    assert download_calls(downloader, ".jpg")[-1].args == (cover,)
    (video,) = contents_of_type(result, VideoContent)
    assert not contents_of_type(result, ImageContent)
    assert video.duration == duration
    assert video.dimensions == dimensions
    assert video.title == "Sample video"
    assert video.description == "Original description"
    assert video.cover is downloader.download.return_value
    assert video.source.url == direct_url
    assert video.source.size_bytes is None
    assert video.source.format is None
    assets = {}
    (payload,) = serialize_post(result, assets)["contents"]
    assert payload["chapters"] == [{"title": "Intro", "start": 0, "end": 12}]
    assert payload["subtitle_tracks"] == [
        {
            "language": "en",
            "format": "vtt",
            "url": manual,
            "automatic": False,
            "name": "English",
        },
        {
            "language": "en",
            "format": "srt",
            "url": automatic,
            "automatic": True,
            "name": "",
        },
    ]
    assert all(track.source not in assets for track in video.subtitle_tracks)
    fetch_subtitle.assert_not_awaited()
    assert (
        await video.subtitle_tracks[0].source.get_path()
    ).read_bytes().splitlines() == [b"WEBVTT"]
    fetch_subtitle.assert_awaited_once_with(manual)
    ytdlp_downloader.extract_info.assert_awaited_once()
    ytdlp_downloader.extract_raw.assert_not_awaited()
    if duration > parser.cfg.max_duration:
        with pytest.raises(DurationLimitException):
            await video.source.get_path()
    else:
        ytdlp_downloader.download.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "with_replies", "status"),
    [
        pytest.param(
            "https://www.youtube.com/shorts/abcdefghijk", True, "ok", id="with-replies"
        ),
        pytest.param("https://youtu.be/abcdefghijk", False, "ok", id="without-replies"),
        pytest.param(
            "https://www.youtube.com/watch?v=abcdefghijk",
            False,
            "failed",
            id="extractor-failure",
        ),
        pytest.param(
            "https://www.youtube.com/watch?v=abcdefghijk",
            False,
            "closed",
            id="comments-disabled",
        ),
    ],
)
async def test_video_comment_preview(
    url, with_replies, status, make_parser_config, monkeypatch
):
    parser = YouTubeParser(make_parser_config("youtube"))
    monkeypatch.setattr(parser, "_fetch_author_info", AsyncMock(return_value=None))
    parser.cfg.collection.max_comments = 2
    parser.cfg.collection.fetch_comment_replies = with_replies

    meta = {
        "id": "abcdefghijk",
        "title": "Video title",
        "channel": "Video channel",
        "uploader": "channel",
        "channel_id": "UCchannel",
        "duration": 35,
        "timestamp": 1700000000,
        "description": "Description",
        "thumbnail": "",
        "comment_count": 50,
    }
    rows = [
        {
            "id": "one",
            "parent": "root",
            "text": "First",
            "author": "Alice",
            "like_count": 7,
        },
        {"id": "two", "parent": "root", "text": "Second", "author": "Bob"},
    ]
    if with_replies:
        rows.insert(
            1, {"id": "reply", "parent": "one", "text": "Reply", "author": "Carol"}
        )
    preview = Mock(return_value={"comments": rows, "comment_count": len(rows)})
    if status == "failed":
        preview.side_effect = DownloadError("Comment extraction failed")
    elif status == "closed":
        preview.return_value = {"comments": None, "comment_count": None}

    def client(options):
        extract_info = (
            preview if options.get("getcomments") else Mock(return_value=meta)
        )
        return nullcontext(Mock(extract_info=extract_info))

    create_client = Mock(side_effect=client)
    monkeypatch.setattr(parser.ytdlp, "client", create_client)
    try:
        post = await parser.parse(*parser.search_url(url))
    finally:
        await parser.close_session()

    for call in create_client.call_args_list:
        assert "User-Agent" not in call.args[0]["http_headers"]
    preview.assert_called_once_with(
        "https://www.youtube.com/watch?v=abcdefghijk", download=False
    )
    comment_options = create_client.call_args.args[0]
    assert comment_options["extractor_args"]["youtube"] == {
        "comment_sort": ["top"],
        "max_comments": ["8", "2", "6", "3", "2"]
        if with_replies
        else ["2", "2", "0", "0", "1"],
    }
    assert post.title == "Video title"
    assert post.comment_count == 50
    assert post.comment_thread is not None
    assert len(contents_of_type(post, VideoContent)) == 1
    if status != "ok":
        assert post.comments == []
        assert post.comment_thread.state == (
            "retry_first" if status == "failed" else "end"
        )
        return

    first, second = post.comments
    assert post.comment_thread.state == "preview_only"
    assert (first.text, first.author, first.like_count, second.text) == (
        "First",
        "Alice",
        7,
        "Second",
    )
    if with_replies:
        (reply,) = first.replies
        assert (reply.text, reply.reply_id, reply.reply_name) == (
            "Reply",
            "one",
            "Alice",
        )
    else:
        assert first.replies == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "image_count",
    [
        pytest.param(0, id="text"),
        pytest.param(1, id="single-image"),
        pytest.param(2, id="gallery"),
    ],
)
async def test_community_post_parses_text_and_ordered_images(
    image_count, make_parser, http, body_response, downloader
):
    parser = make_parser(YouTubeParser)
    parser.cfg.collection.max_comments = 2
    url = CASES["youtube"]["community_post"].url
    post_id = url.rsplit("/", 1)[-1]
    images = [
        f"https://yt3.ggpht.com/image-{index}-large" for index in range(image_count)
    ]
    rows = [
        {
            "backstageImageRenderer": {
                "image": {
                    "thumbnails": [
                        {"url": image_url.replace("-large", "-small"), "width": 240},
                        {"url": image_url, "width": 640},
                    ]
                }
            }
        }
        for image_url in images
    ]
    avatar_url = "https://yt3.ggpht.com/avatar"
    post_data = {
        "postId": post_id,
        "contentText": {"runs": [{"text": "First line\n"}, {"text": "Second line"}]},
        "authorText": {"runs": [{"text": "Example channel"}]},
        "authorEndpoint": {"browseEndpoint": {"browseId": "UCexample"}},
        "authorThumbnail": {
            "thumbnails": [{"url": avatar_url.removeprefix("https:"), "width": 48}]
        },
        "voteCount": {"simpleText": "1.2K"},
        "commentCount": {"simpleText": "16"},
    }
    if image_count == 1:
        post_data["backstageAttachment"] = rows[0]
    elif image_count > 1:
        post_data["backstageAttachment"] = {"postMultiImageRenderer": {"images": rows}}
    data = {
        "contents": [
            {
                "backstagePostRenderer": {
                    "postId": "other",
                    "contentText": {"simpleText": "Other post"},
                }
            },
            {
                "backstagePostThreadRenderer": {
                    "post": {"backstagePostRenderer": post_data}
                }
            },
        ]
    }
    http.get.side_effect = [
        body_response(f"<script>var ytInitialData = {json.dumps(data)};</script>")
    ]

    post = await parser.parse(*parser.search_url(f"{url}?si=sample"))

    http.get.assert_called_once_with(
        url, headers={"Accept-Language": "en-US"}, allow_redirects=False
    )
    assert post.url == url
    assert post.source_id == post_id
    assert post.author and post.author.name == "Example channel"
    assert post.author.profile_url == "https://www.youtube.com/channel/UCexample"
    assert post.author.avatar is not None
    assert post.like_count == 1200
    assert post.approximate_counts == {"like_count": "1.2K"}
    assert post.comment_count == 16
    assert post.contents is not None
    assert isinstance(post.contents[0], TextContent)
    assert post.contents[0].text == "First line\nSecond line"
    assert len(contents_of_type(post, ImageContent)) == image_count
    assert any(isinstance(item, GalleryContent) for item in post.contents) is (
        image_count > 1
    )
    assert [call.args[0] for call in download_calls(downloader, ".jpg")] == [
        *images,
        avatar_url,
    ]
    assert post.comments == []
    assert post.comment_thread is None
    http.post.assert_not_called()


@pytest.fixture
def community_post_with_comments(body_response):
    url = CASES["youtube"]["community_post"].url
    data = {
        "contents": [
            {
                "backstagePostRenderer": {
                    "postId": url.rsplit("/", 1)[-1],
                    "contentText": {"simpleText": "Community post"},
                },
            },
            {
                "itemSectionRenderer": {
                    "sectionIdentifier": "comment-item-section",
                    "contents": [community_continuation("first-page")],
                },
            },
        ]
    }
    html = f"<script>var ytInitialData = {json.dumps(data)};</script>"
    return url, body_response(html)


def community_continuation(token):
    return {
        "continuationItemRenderer": {
            "continuationEndpoint": {"continuationCommand": {"token": token}},
        },
    }


def community_comment_page(*comment_ids, next_cursor=None, total=None):
    rows = []
    if total is not None:
        rows.append(
            {"commentsHeaderRenderer": {"commentsCount": {"simpleText": total}}}
        )
    for comment_id in comment_ids:
        rows.append(
            {
                "commentThreadRenderer": {
                    "commentViewModel": {"commentViewModel": {"commentId": comment_id}},
                    "replies": {"contents": [community_continuation("replies")]},
                },
            }
        )
    if next_cursor:
        rows.append(community_continuation(next_cursor))
    return {
        "onResponseReceivedEndpoints": [
            {
                (
                    "reloadContinuationItemsCommand"
                    if total is not None
                    else "appendContinuationItemsAction"
                ): {"continuationItems": rows},
            }
        ],
        "frameworkUpdates": {
            "entityBatchUpdate": {
                "mutations": [
                    {
                        "payload": {
                            "commentEntityPayload": {
                                "properties": {
                                    "commentId": comment_id,
                                    "content": {"content": f"Comment {comment_id}"},
                                },
                                "author": {
                                    "displayName": f"Author {comment_id}",
                                    "avatarThumbnailUrl": "//yt3.ggpht.com/comment-avatar",
                                },
                                "toolbar": {
                                    "likeCountNotliked": "7",
                                    "replyCount": "3",
                                },
                            },
                        },
                    }
                    for comment_id in reversed(comment_ids)
                ],
            },
        },
    }


@pytest.mark.asyncio
async def test_community_post_reads_comments_in_thread_order_and_paginates(
    make_parser, http, response, community_post_with_comments
):
    parser = make_parser(YouTubeParser)
    parser.cfg.collection.max_comments = 1
    url, post_response = community_post_with_comments
    http.get.side_effect = [post_response]
    http.post.side_effect = [
        response(community_comment_page("a", "b", next_cursor="next-page", total="98")),
        response(community_comment_page("c")),
    ]

    post = await parser.parse(*parser.search_url(url))

    assert post.comment_count == 98
    assert [(item.source_id, item.text) for item in post.comments] == [
        ("a", "Comment a"),
        ("b", "Comment b"),
    ]
    first = post.comments[0]
    assert (first.author, first.like_count, first.reply_count) == ("Author a", 7, 3)
    assert first.avatar is not None
    assert post.comment_thread is not None
    assert post.comment_thread.state == "more"

    page = await parser.get_comment_page(
        post.comment_thread, post.comment_thread.next_position
    )

    assert [item.text for item in page.items] == ["Comment c"]
    assert page.next_position is None
    assert [
        call.kwargs["json"]["continuation"] for call in http.post.call_args_list
    ] == ["first-page", "next-page"]


@pytest.mark.asyncio
@pytest.mark.parametrize("max_comments", [0, 2])
async def test_community_post_keeps_body_without_initial_comments(
    max_comments, make_parser, http, response, community_post_with_comments
):
    parser = make_parser(YouTubeParser)
    parser.cfg.collection.max_comments = max_comments
    url, post_response = community_post_with_comments
    http.get.side_effect = [post_response, post_response]
    http.post.side_effect = [
        response(status=503),
        response(community_comment_page("a", total="1")),
    ]

    post = await parser.parse(*parser.search_url(url))

    assert [item.text for item in contents_of_type(post, TextContent)] == [
        "Community post"
    ]
    assert post.comments == []
    if not max_comments:
        assert post.comment_thread is None
        http.post.assert_not_called()
        return

    assert post.comment_thread is not None
    assert post.comment_thread.state == "retry_first"
    page = await parser.get_comment_page(post.comment_thread, None)
    assert [item.text for item in page.items] == ["Comment a"]
