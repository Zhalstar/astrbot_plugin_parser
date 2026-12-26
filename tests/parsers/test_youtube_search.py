"""Test YouTube keyword search."""

from unittest.mock import AsyncMock

import pytest
from data.plugins.astrbot_plugin_parser.core.exception import ParseException
from data.plugins.astrbot_plugin_parser.core.models import MediaSource
from data.plugins.astrbot_plugin_parser.core.parsers.youtube import YouTubeParser
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import download_calls

SEARCH_URL = "https://www.youtube.com/youtubei/v1/search?prettyPrint=false"
VIDEO_FILTER = "EgIQAQ%3D%3D"


def _video(video_id: str, **overrides: object) -> dict:
    video = {
        "videoId": video_id,
        "title": {"runs": [{"text": f"Video {video_id}"}]},
        "lengthText": {"simpleText": "3:10:59"},
        "viewCountText": {"simpleText": "收看次數：14,218,295 次"},
        "ownerText": {
            "runs": [
                {
                    "text": "Bro Code",
                    "navigationEndpoint": {
                        "browseEndpoint": {"browseId": "UC4SVo0Ue36XCfOyb5Lh1viQ"}
                    },
                }
            ]
        },
        "thumbnail": {
            "thumbnails": [
                {
                    "url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                    "width": 360,
                },
                {
                    "url": f"https://i.ytimg.com/vi/{video_id}/hq720.jpg",
                    "width": 720,
                },
            ]
        },
        "channelThumbnailSupportedRenderers": {
            "channelThumbnailWithLinkRenderer": {
                "thumbnail": {
                    "thumbnails": [
                        {"url": f"https://yt3.ggpht.com/{video_id}.jpg", "width": 68}
                    ]
                }
            }
        },
        "detailedMetadataSnippets": [
            {"snippetText": {"runs": [{"text": "python"}, {"text": " tutorial"}]}}
        ],
    }
    video.update(overrides)
    return {"videoRenderer": video}


def _payload(
    videos: list[dict],
    token: str | None = None,
    *,
    continuation: str | None = None,
) -> dict:
    sections = [{"itemSectionRenderer": {"contents": videos}}]
    if token is not None:
        sections.append(
            {
                "continuationItemRenderer": {
                    "continuationEndpoint": {"continuationCommand": {"token": token}}
                }
            }
        )
    if continuation == "append":
        return {
            "onResponseReceivedCommands": [
                {"appendContinuationItemsAction": {"continuationItems": sections}}
            ]
        }
    if continuation == "reload":
        return {
            "onResponseReceivedCommands": [
                {
                    "reloadContinuationItemsCommand": {
                        "continuationItems": [
                            {
                                "twoColumnSearchResultsRenderer": {
                                    "primaryContents": {
                                        "sectionListRenderer": {"contents": sections}
                                    }
                                }
                            }
                        ]
                    }
                }
            ]
        }
    return {
        "contents": {
            "twoColumnSearchResultsRenderer": {
                "primaryContents": {"sectionListRenderer": {"contents": sections}}
            }
        }
    }


@pytest.mark.asyncio
async def test_search_returns_normalized_video_candidates(
    make_parser, http, response, downloader
):
    parser = make_parser(YouTubeParser)
    first = _video(
        "ix9cRaBkVe0",
        title={"runs": [{"text": "Python Full Course "}, {"text": "for free 🐍"}]},
        lengthText={"simpleText": "12:00:00"},
    )
    second = _video(
        "second",
        title={"simpleText": "Second video"},
        lengthText={"simpleText": "0:17"},
        viewCountText={"runs": [{"text": "375"}, {"text": " 次觀看"}]},
        ownerText={
            "runs": [
                {
                    "text": "Second creator",
                    "navigationEndpoint": {"browseEndpoint": {"browseId": "UCsecond"}},
                }
            ]
        },
        thumbnail={
            "thumbnails": [
                {"url": "https://i.ytimg.com/vi/second/hq720.jpg", "width": 720},
                {"url": "https://i.ytimg.com/vi/second/hqdefault.jpg", "width": 360},
            ]
        },
        channelThumbnailSupportedRenderers=None,
        avatar={
            "decoratedAvatarViewModel": {
                "avatar": {
                    "avatarViewModel": {
                        "image": {
                            "sources": [
                                {
                                    "url": "https://yt3.ggpht.com/second-fallback.jpg",
                                    "width": 48,
                                }
                            ]
                        }
                    }
                }
            }
        },
        detailedMetadataSnippets=[{"snippetText": {"simpleText": "Second summary"}}],
    )
    http.post.side_effect = [response(_payload([first, second]))]

    posts = await parser.search("python", count=1)

    assert parser.supports_search
    assert [post.source_id for post in posts] == ["ix9cRaBkVe0", "second"]

    post = posts[0]
    assert post.platform.name == "youtube"
    assert post.contents is None
    assert post.title == "Python Full Course for free 🐍"
    assert post.url == "https://www.youtube.com/watch?v=ix9cRaBkVe0"
    assert post.summary == "python tutorial"
    assert (post.duration, post.view_count) == (43200, 14218295)
    assert (post.timestamp, post.like_count) == (None, None)
    assert isinstance(post.cover.source, MediaSource)
    assert post.author is not None
    assert (post.author.name, post.author.source_id) == (
        "Bro Code",
        "UC4SVo0Ue36XCfOyb5Lh1viQ",
    )
    assert (
        post.author.profile_url
        == "https://www.youtube.com/channel/UC4SVo0Ue36XCfOyb5Lh1viQ"
    )
    assert isinstance(post.author.avatar, MediaSource)

    post = posts[1]
    assert post.title == "Second video"
    assert post.summary == "Second summary"
    assert (post.duration, post.view_count) == (17, 375)
    assert isinstance(post.cover.source, MediaSource)
    assert post.author is not None
    assert post.author.name == "Second creator"
    assert post.author.profile_url == "https://www.youtube.com/channel/UCsecond"
    assert isinstance(post.author.avatar, MediaSource)

    keyword, match = parser.search_url(posts[0].url)
    assert keyword == "youtube"
    assert match.group(0) == "youtube.com/watch?v=ix9cRaBkVe0"

    request = http.post.call_args
    assert request.args == (SEARCH_URL,)
    assert request.kwargs["json"]["query"] == "python"
    assert request.kwargs["json"]["params"] == VIDEO_FILTER
    assert request.kwargs["json"]["context"]["client"]["hl"] == "zh-HK"
    assert request.kwargs["headers"]["Referer"] == "https://www.youtube.com/"
    assert request.kwargs["proxy"] is None

    downloads = download_calls(downloader, ".jpg")
    assert {download.args[0] for download in downloads} == {
        "https://yt3.ggpht.com/ix9cRaBkVe0.jpg",
        "https://i.ytimg.com/vi/ix9cRaBkVe0/hq720.jpg",
        "https://yt3.ggpht.com/second-fallback.jpg",
        "https://i.ytimg.com/vi/second/hq720.jpg",
    }
    assert all("hqdefault" not in download.args[0] for download in downloads)


@pytest.mark.asyncio
async def test_search_normalizes_compact_view_counts(make_parser, http, response):
    parser = make_parser(YouTubeParser)
    labels = (
        "觀看次數：1.2萬次",
        "2.5K views",
        "3M views",
        "0 次觀看",
        "1.2 位用戶正在觀看",
    )
    videos = [
        _video(f"video-{index}", viewCountText={"simpleText": label})
        for index, label in enumerate(labels)
    ]
    http.post.side_effect = [response(_payload(videos))]

    posts = await parser.search("python")

    assert [post.view_count for post in posts] == [12_000, 2_500, 3_000_000, 0, None]


@pytest.mark.asyncio
async def test_search_excludes_short_video_renderers(make_parser, http, response):
    parser = make_parser(YouTubeParser)
    videos = [
        _video(
            "short-link",
            navigationEndpoint={
                "commandMetadata": {"webCommandMetadata": {"url": "/shorts/short-link"}}
            },
        ),
        _video(
            "short-reel",
            navigationEndpoint={"reelWatchEndpoint": {"videoId": "short-reel"}},
        ),
        _video(
            "short-overlay",
            thumbnailOverlays=[
                {"thumbnailOverlayTimeStatusRenderer": {"style": "SHORTS"}}
            ],
        ),
        _video("regular", lengthText={"simpleText": "0:17"}),
    ]
    http.post.side_effect = [response(_payload(videos))]

    posts = await parser.search("python")

    assert [post.source_id for post in posts] == ["regular"]


@pytest.mark.asyncio
async def test_search_keeps_collaborator_label_unlinked(make_parser, http, response):
    parser = make_parser(YouTubeParser)
    alice = {
        "text": "Alice",
        "navigationEndpoint": {"browseEndpoint": {"browseId": "UCalice"}},
    }
    bob = {
        "text": "Bob",
        "navigationEndpoint": {"browseEndpoint": {"browseId": "UCbob"}},
    }
    videos = [
        _video("collab", ownerText={"runs": [alice, {"text": " and "}, bob]}),
        _video("others", ownerText={"runs": [alice, {"text": " and others"}]}),
    ]
    http.post.side_effect = [response(_payload(videos))]

    posts = await parser.search("python")

    assert [post.author.name for post in posts] == ["Alice and Bob", "Alice and others"]
    assert all(post.author.source_id is None for post in posts)
    assert all(post.author.profile_url is None for post in posts)


@pytest.mark.asyncio
@pytest.mark.parametrize("continuation_style", ["append", "reload"])
async def test_search_follows_continuation_to_requested_page(
    continuation_style, make_parser, http, response
):
    parser = make_parser(YouTubeParser)
    first = _payload([_video("first")], token="page-2-token")
    first["header"] = {
        "searchHeaderRenderer": {
            "chipBar": {
                "chipCloudRenderer": {
                    "chips": [
                        {
                            "chipCloudChipRenderer": {
                                "navigationEndpoint": {
                                    "continuationCommand": {"token": "chip-token"}
                                }
                            }
                        }
                    ]
                }
            }
        }
    }
    live = _video(
        "live",
        lengthText=None,
        viewCountText={"runs": [{"text": "1 位用戶正在觀看"}]},
    )
    second = _payload([live, _video("second")], continuation=continuation_style)
    http.post.side_effect = [response(first), response(second)]

    posts = await parser.search("python", page=2, count=1)

    assert [post.source_id for post in posts] == ["live", "second"]
    assert (posts[0].duration, posts[0].view_count) == (None, None)
    assert posts[1].view_count == 14218295
    calls = http.post.call_args_list
    assert len(calls) == 2
    assert calls[0].kwargs["json"]["query"] == "python"
    assert calls[0].kwargs["json"]["params"] == VIDEO_FILTER
    assert calls[1].kwargs["json"]["continuation"] == "page-2-token"
    assert "query" not in calls[1].kwargs["json"]
    assert "params" not in calls[1].kwargs["json"]


@pytest.mark.asyncio
async def test_search_handles_empty_results_and_missing_continuations(
    make_parser, http, response
):
    parser = make_parser(YouTubeParser)
    http.post.side_effect = [
        response(
            _payload(
                [
                    {
                        "didYouMeanRenderer": {
                            "correctedQuery": {"runs": [{"text": "python"}]}
                        }
                    }
                ]
            )
        )
    ]
    assert await parser.search("python") == []
    assert http.post.call_count == 1

    http.post.reset_mock()
    http.post.side_effect = [response(_payload([_video("only")]))]
    assert await parser.search("python", page=2) == []
    assert http.post.call_count == 1

    http.post.reset_mock()
    http.post.side_effect = [
        response(_payload([_video("first")], token="next")),
        response(_payload([_video("last")])),
    ]
    assert await parser.search("python", page=3) == []
    assert http.post.call_count == 2


@pytest.mark.asyncio
async def test_search_skips_request_for_non_positive_count(make_parser, http):
    parser = make_parser(YouTubeParser)

    assert await parser.search("python", count=0) == []
    http.post.assert_not_called()


@pytest.mark.asyncio
async def test_search_dedupes_and_skips_invalid_or_untrusted_videos(
    make_parser, http, response, downloader
):
    parser = make_parser(YouTubeParser)
    payload = _payload(
        [
            _video("dup", title={"simpleText": "First"}),
            _video("dup", title={"simpleText": "Duplicate"}),
            _video("bad/id"),
            {"videoRenderer": {"title": {"simpleText": "Missing id"}}},
            _video(
                "untrusted",
                ownerText={
                    "runs": [
                        {
                            "text": "Alice",
                            "navigationEndpoint": {
                                "browseEndpoint": {"browseId": "UCuntrusted"}
                            },
                        }
                    ]
                },
                thumbnail={
                    "thumbnails": [
                        {"url": "https://evil.example/cover.jpg", "width": 720}
                    ]
                },
                channelThumbnailSupportedRenderers={
                    "channelThumbnailWithLinkRenderer": {
                        "thumbnail": {
                            "thumbnails": [
                                {
                                    "url": "https://evil.example/avatar.jpg",
                                    "width": 68,
                                }
                            ]
                        }
                    }
                },
            ),
            _video(
                "partial",
                title=None,
                lengthText=None,
                viewCountText=None,
                ownerText=None,
                thumbnail=None,
                channelThumbnailSupportedRenderers=None,
                detailedMetadataSnippets=None,
            ),
        ]
    )
    http.post.side_effect = [response(payload)]

    posts = await parser.search("python")

    assert [post.source_id for post in posts] == ["dup", "untrusted", "partial"]
    assert [post.title for post in posts] == [
        "First",
        "Video untrusted",
        "YouTube 视频",
    ]
    assert posts[1].cover is None
    assert posts[1].author is not None
    assert posts[1].author.name == "Alice"
    assert posts[1].author.avatar is None
    assert posts[2].author is None
    assert posts[2].cover is None
    assert (posts[2].duration, posts[2].view_count, posts[2].summary) == (
        None,
        None,
        "",
    )

    downloads = download_calls(downloader, ".jpg")
    assert {download.args[0] for download in downloads} == {
        "https://yt3.ggpht.com/dup.jpg",
        "https://i.ytimg.com/vi/dup/hq720.jpg",
    }
    assert all("evil.example" not in download.args[0] for download in downloads)


@pytest.mark.asyncio
async def test_search_rejects_http_error(make_parser, http, response, caplog):
    parser = make_parser(YouTubeParser)
    http.post.side_effect = [response({}, status=400)]

    with pytest.raises(ParseException, match="YouTube search returned HTTP 400"):
        await parser.search("python")

    assert "YouTube search returned HTTP 400" in caplog.text


@pytest.mark.asyncio
async def test_search_rejects_invalid_json(make_parser, http, response):
    parser = make_parser(YouTubeParser)
    reply = response()
    reply.read = AsyncMock(return_value=b"{")
    http.post.side_effect = [reply]

    with pytest.raises(ParseException, match="YouTube search returned invalid JSON"):
        await parser.search("python")


@pytest.mark.asyncio
async def test_search_rejects_non_object_response(make_parser, http, response):
    parser = make_parser(YouTubeParser)
    http.post.side_effect = [response([])]

    with pytest.raises(
        ParseException, match="YouTube search returned an invalid response"
    ):
        await parser.search("python")
