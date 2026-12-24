"""Test Douyin link matching and media parsing."""

import json
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import ClientError

from data.plugins.astrbot_plugin_parser.core.exception import ParseException
from data.plugins.astrbot_plugin_parser.core.models import (
    CommentThread,
    GalleryContent,
    ImageContent,
    LivePhotoContent,
    MediaSource,
    StickerContent,
    TextContent,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers.douyin import (
    DouyinParser,
    ProbedVideo,
)
from data.plugins.astrbot_plugin_parser.core.parsers.douyin.video import work_counts
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    CASES,
    contents_of_type,
    download_calls,
)


def test_public_zero_play_counts_do_not_report_zero_views():
    counts = work_counts(
        {"play_count": 0, "digg_count": 3597},
        {"play_count": "0", "collect_count": 233, "share_count": 0},
    )

    assert counts == {
        "view_count": None,
        "like_count": 3597,
        "favorite_count": 233,
        "share_count": 0,
    }


@pytest.mark.asyncio
async def test_slides_parse_comments_from_signed_web_request(
    make_parser, http, response, body_response, downloader
):
    parser = make_parser(DouyinParser, cookies="sessionid=test")
    parser.cfg.collection.max_comments = 3
    emoji_url = "https://p3-pc-sign.douyinpic.com/sticker"
    animated = "https://p26-sign.douyinpic.com/comment.gif"
    static = "https://p11-sign.douyinpic.com/comment.webp"
    http.get.side_effect = [
        response(
            {
                "aweme_details": [
                    {
                        "desc": "Photo carousel",
                        "create_time": 1700000000,
                        "author": {"nickname": "Alice"},
                    }
                ],
            }
        ),
    ]
    http.request.side_effect = [
        body_response(
            json.dumps(
                {
                    "status_code": 0,
                    "comments": [
                        {
                            "text": "A [笑哭][未知] comment[笑哭]",
                            "user": {"nickname": "Reader"},
                        },
                        {"text": "[图片表情]", "user": {"nickname": "Second"}},
                        {
                            "text": "[笑哭] [图片表情]",
                            "user": {"nickname": "Third"},
                            "sticker": {
                                "animate_url": {
                                    "url_list": [
                                        "https://example.org/invalid.gif",
                                        animated,
                                    ]
                                },
                                "static_url": {"url_list": [static]},
                            },
                            "image_list": [],
                        },
                        {
                            "text": "Past the configured limit",
                            "user": {"nickname": "Other"},
                        },
                    ],
                    "total": 12,
                    "has_more": 1,
                    "cursor": 4,
                }
            )
        ),
        body_response(
            json.dumps(
                {
                    "status_code": 0,
                    "emoji_list": [
                        {
                            "display_name": "[笑哭]",
                            "emoji_url": {"url_list": [emoji_url]},
                        },
                    ],
                }
            )
        ),
    ]
    url = CASES["douyin"]["slides"].url
    result = await parser.parse(*parser.search_url(url))

    assert result.title == "Photo carousel"
    assert [(comment.author, comment.text) for comment in result.comments] == [
        ("Reader", "A [笑哭][未知] comment[笑哭]"),
        ("Second", "[图片表情]"),
        ("Third", "[笑哭] [图片表情]"),
        ("Other", "Past the configured limit"),
    ]
    before, sticker, unknown, repeated = result.comments[0].contents
    assert isinstance(before, TextContent) and before.text == "A "
    assert isinstance(sticker, StickerContent) and sticker.alt == "[笑哭]"
    assert isinstance(unknown, TextContent) and unknown.text == "[未知] comment"
    assert repeated is sticker
    (unresolved,) = result.comments[1].contents
    assert isinstance(unresolved, TextContent) and unresolved.text == "[图片表情]"
    catalog_sticker, space, image_sticker = result.comments[2].contents
    assert isinstance(catalog_sticker, StickerContent)
    assert catalog_sticker.block is False
    assert isinstance(space, TextContent) and space.text == " "
    assert isinstance(image_sticker, StickerContent)
    assert image_sticker.alt == "[图片表情]"
    assert image_sticker.block is True
    sticker_download = next(
        request
        for request in download_calls(downloader, ".png")
        if request.args == (animated,)
    )
    assert sticker_download.kwargs["backup_urls"] == (static,)
    assert result.comment_count == 12
    assert result.comment_thread is not None
    assert result.comment_thread.state == "more"
    assert result.comment_thread.next_position == 4
    comment_request, catalog_request = http.request.call_args_list
    method, request_url = comment_request.args
    parsed = urlsplit(request_url)
    assert method == "GET"
    assert parsed.netloc == "www.douyin.com"
    assert parsed.path == "/aweme/v1/web/comment/list/"
    query = parse_qs(parsed.query)
    work_id = url.rstrip("/").rsplit("/", 1)[-1]
    assert query["aweme_id"] == [work_id]
    assert query["count"] == ["3"]
    assert query.get("a_bogus")
    headers = comment_request.kwargs["headers"]
    assert headers["Referer"] == f"https://www.douyin.com/note/{work_id}"
    assert headers["Cookie"] == "sessionid=test"
    assert "Cookie" not in catalog_request.kwargs["headers"]


@pytest.mark.asyncio
async def test_douyin_comment_page_uses_native_cursor_and_reports_empty_end(
    make_parser, http, body_response
):
    parser = make_parser(DouyinParser)
    parser.cfg.collection.max_comments = 3
    thread = CommentThread("note", "123", state="retry_first")
    http.request.side_effect = [
        body_response(
            json.dumps(
                {
                    "comments": [
                        {"text": "Hello", "user": {"nickname": "Reader"}, "cid": "7"}
                    ],
                    "cursor": 20,
                    "has_more": 1,
                }
            )
        ),
        body_response(
            json.dumps({"status_code": 0, "comments": None, "total": 0, "has_more": 0})
        ),
    ]
    first = await parser.get_comment_page(thread, None)
    assert [comment.source_id for comment in first.items] == ["7"]
    assert first.next_position == 20
    last = await parser.get_comment_page(thread, first.next_position)
    assert last.next_position is None
    assert last.items == ()
    assert not last.first_page_only
    queries = [
        parse_qs(urlsplit(call.args[1]).query) for call in http.request.call_args_list
    ]
    assert [(query["cursor"], query["count"]) for query in queries] == [
        (["0"], ["3"]),
        (["20"], ["20"]),
    ]


@pytest.mark.asyncio
async def test_comment_page_keeps_author_labels_and_embedded_replies(
    make_parser, http, body_response
):
    parser = make_parser(DouyinParser)
    parser.cfg.collection.fetch_comment_replies = False
    http.request.side_effect = None
    http.request.return_value = body_response(
        json.dumps(
            {
                "comments": [
                    {
                        "cid": "10",
                        "text": "Label without a reply preview",
                        "user": {"nickname": "Reader"},
                        "is_author_digged": True,
                        "label_list": [{"type": 21, "text": "作者回复过"}],
                        "reply_comment": None,
                        "reply_comment_total": 8,
                    },
                    {
                        "cid": "20",
                        "text": "Preview without a reply label",
                        "user": {"nickname": "Reader"},
                        "label_list": None,
                        "reply_comment_total": 3,
                        "reply_comment": [
                            {
                                "cid": "21",
                                "text": "Author reply",
                                "user": {"nickname": "Creator"},
                                "label_type": 1,
                                "label_text": "作者",
                                "reply_id": "20",
                                "reply_to_reply_id": "0",
                            },
                            {
                                "cid": "22",
                                "text": "Reply to the creator",
                                "user": {"nickname": "Reader"},
                                "reply_id": "20",
                                "reply_to_reply_id": "21",
                            },
                        ],
                    },
                    {
                        "cid": "30",
                        "text": "Reader reply only",
                        "user": {"nickname": "Reader"},
                        "user_digged": 1,
                        "reply_comment_total": 1,
                        "reply_comment": [
                            {"text": "Regular reply", "user": {"nickname": "Reader"}}
                        ],
                    },
                ],
                "has_more": 0,
            }
        )
    )

    thread = CommentThread("video", "123", state="more", next_position=20)
    page = await parser.get_comment_page(thread, 20)

    labeled, embedded, ordinary = page.items
    assert labeled.author_liked and labeled.author_replied
    assert labeled.reply_count == 8 and labeled.replies == ()
    assert not embedded.author_liked and embedded.author_replied
    assert embedded.reply_count == 3
    reply, followup = embedded.replies
    assert (reply.author, reply.text, reply.source_id, reply.reply_id) == (
        "Creator",
        "Author reply",
        "21",
        "20",
    )
    assert (followup.source_id, followup.reply_id) == ("22", "21")
    assert not ordinary.author_liked and not ordinary.author_replied
    assert ordinary.replies[0].text == "Regular reply"
    http.request.assert_called_once()


@pytest.mark.asyncio
async def test_slides_extract_static_and_animated_images(
    make_parser, http, response, downloader
):
    parser = make_parser(DouyinParser)
    photo = "https://cdn.example/photo.jpg"
    still = "https://cdn.example/still.jpg"
    animation = "https://cdn.example/animation.mp4"
    music = "https://lf9-music-east.douyinstatic.com/album.mp3"
    avatar = "https://cdn.example/avatar.jpg"
    soundtrack = MediaSource.from_url(music, AsyncMock())
    default_source = downloader.download.return_value
    downloader.download.side_effect = lambda url, **_: (
        soundtrack if url == music else default_source
    )
    http.get.side_effect = [
        response(
            {
                "aweme_details": [
                    {
                        "desc": "Photo carousel",
                        "create_time": 1700000000,
                        "music": {"play_url": {"url_list": [music]}},
                        "author": {
                            "nickname": "Alice",
                            "avatar_thumb": {"url_list": [avatar]},
                        },
                        "images": [
                            {
                                "url_list": [photo],
                                "width": 1920,
                                "height": 1080,
                                "alt": "Animated scene",
                                "video": {
                                    "play_addr": {
                                        "url_list": [
                                            animation,
                                            "https://cdn.example/mirror.mp4",
                                        ]
                                    },
                                    "cover": {"url_list": [photo]},
                                    "duration": 2000,
                                },
                            },
                            {"url_list": [still]},
                        ],
                    }
                ]
            }
        )
    ]

    url = CASES["douyin"]["slides"].url
    result = await parser.parse(*parser.search_url(url))

    assert result.title == "Photo carousel"
    assert result.author and result.author.name == "Alice"
    assert result.timestamp == 1700000000
    (gallery,) = result.contents
    assert isinstance(gallery, GalleryContent)
    clip, image = gallery.items
    assert isinstance(clip, LivePhotoContent)
    assert isinstance(image, ImageContent)
    assert clip.preview is not None
    assert clip.preview.dimensions == (1920, 1080)
    assert clip.preview.alt == "Animated scene"
    assert gallery.background_audio is soundtrack
    assert result.author.avatar is default_source
    assert clip.preview.source is image.source is default_source
    assert clip.source.url == animation
    assert [call.args[0] for call in download_calls(downloader, ".jpg")] == [
        photo,
        still,
        avatar,
    ]
    assert download_calls(downloader, ".mp4")[-1].args == (animation,)
    assert download_calls(downloader, ".mp4")[-1].kwargs["backup_urls"] == (
        "https://cdn.example/mirror.mp4",
    )
    assert download_calls(downloader, ".mp3")[-1].args == (music,)


@pytest.mark.asyncio
async def test_live_photo_gallery_preserves_original_clips_and_soundtrack(
    make_parser, http, response, downloader, tmp_path
):
    parser = make_parser(DouyinParser)
    music = "https://lf9-music-east.douyinstatic.com/album.mp3"
    first = "https://cdn.example/first.mp4"
    second = "https://cdn.example/second.mp4"
    http.get.side_effect = [
        response(
            status=302,
            headers={
                "Location": "https://www.iesdouyin.com/share/slides/7710425747160619697/"
            },
        ),
        response(
            {
                "aweme_details": [
                    {
                        "desc": "Live photo gallery",
                        "create_time": 1700000000,
                        "author": {"nickname": "Alice"},
                        "image_album_music_info": {"begin_time": 1250},
                        "music": {"play_url": {"url_list": [music]}},
                        "images": [
                            {
                                "video": {
                                    "play_addr": {"url_list": [first]},
                                    "duration": 3019,
                                }
                            },
                            {"url_list": ["https://cdn.example/still.jpg"]},
                            {
                                "video": {
                                    "play_addr": {"url_list": [second]},
                                    "duration": 3042,
                                }
                            },
                        ],
                    }
                ]
            }
        ),
    ]
    for name in ("first.mp4", "second.mp4"):
        (tmp_path / name).write_bytes(b"media")
    load_music = AsyncMock(
        side_effect=AssertionError("The parser must keep music separate")
    )
    soundtrack = MediaSource.from_url(music, load_music)
    downloader.download.side_effect = lambda url, **_: (
        soundtrack
        if url == music
        else MediaSource.from_path(tmp_path / urlsplit(url).path.rsplit("/", 1)[-1])
    )
    url = CASES["douyin"]["live_photo"].url

    result = await parser.parse(*parser.search_url(url))

    (gallery,) = result.contents
    assert isinstance(gallery, GalleryContent)
    first_clip, still, second_clip = gallery.items
    assert isinstance(first_clip, LivePhotoContent)
    assert isinstance(still, ImageContent)
    assert isinstance(second_clip, LivePhotoContent)
    assert gallery.background_start == 1.25
    assert gallery.background_audio is soundtrack
    clips = (first_clip, second_clip)
    assert [clip.duration for clip in clips] == [3.019, 3.042]
    assert [await clip.source.get_path() for clip in clips] == [
        tmp_path / "first.mp4",
        tmp_path / "second.mp4",
    ]
    assert [call.args[0] for call in download_calls(downloader, ".mp4")] == [
        first,
        second,
    ]
    load_music.assert_not_called()
    assert len(download_calls(downloader, ".mp3")) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["matched", "unrelated", "audio-unavailable"])
async def test_note_recovers_clips_without_replacing_share_images(
    make_parser, monkeypatch, http, response, body_response, downloader, tmp_path, mode
):
    parser = make_parser(DouyinParser)
    monkeypatch.setattr(parser, "ensure_ttwid", AsyncMock())
    url = CASES["douyin"]["note"].url
    work_id = urlsplit(url).path.rsplit("/", 1)[-1]
    photo = "https://cdn.example/share.jpg"
    clip = "https://cdn.example/h264.mp4"
    music_url = "https://lf9-music-east.douyinstatic.com/track.mp3"
    item = {
        "desc": "Live photo",
        "author": {"nickname": "Alice", "uid": "42", "sec_uid": "public-token"},
        "create_time": 1700000000,
        "images": [{"uri": "photo", "url_list": [photo]}],
        "statistics": {"digg_count": 4, "collect_count": 2, "play_count": 200},
        "text_extra": [{"hashtag_name": "Travel"}],
    }
    state = {"loaderData": {"note_(id)/page": {"videoInfoRes": {"item_list": [item]}}}}
    detail = {
        **item,
        "aweme_id": "1234" if mode == "unrelated" else work_id,
        "statistics": {"digg_count": 0, "share_count": 9, "play_count": 0},
        "music": {"play_url": {"url_list": [music_url]}},
        "images": [
            {
                "uri": "photo",
                "url_list": ["https://cdn.example/detail.jpg"],
                "video": {
                    "play_addr": {"url_list": ["https://cdn.example/fallback.mp4"]},
                    "play_addr_h264": {"url_list": [clip]},
                },
            }
        ],
    }
    http.get.side_effect = [
        response(html=f"<script>window._ROUTER_DATA = {json.dumps(state)}</script>"),
        body_response(json.dumps({"aweme_detail": detail})),
    ]
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"video")
    if mode == "audio-unavailable":
        downloader.download.side_effect = lambda url, **_: (
            MediaSource(
                AsyncMock(side_effect=ParseException("Audio unavailable")), url=url
            )
            if url == music_url
            else MediaSource.from_path(video_path)
        )

    match = parser.search_url(url)
    result = await parser.parse(*match)

    assert (result.like_count, result.favorite_count, result.share_count) == (
        (4, 2, None) if mode == "unrelated" else (0, 2, 9)
    )
    assert result.view_count == 200
    assert result.tags == ("Travel",)
    assert result.author.source_id == "42"
    assert result.author.profile_url == "https://www.douyin.com/user/public-token"
    assert download_calls(downloader, ".jpg")[-1].args == (photo,)
    (gallery,) = result.contents
    assert isinstance(gallery, GalleryContent)
    (media,) = gallery.items
    if mode != "unrelated":
        assert isinstance(media, LivePhotoContent)
        assert media.preview is not None
        assert media.source.url == clip
        assert download_calls(downloader, ".mp3")[-1].args == (music_url,)
        if mode == "audio-unavailable":
            assert await media.source.get_path() == video_path
    else:
        assert isinstance(media, ImageContent)
        assert not download_calls(downloader, ".mp3")


@pytest.mark.asyncio
async def test_static_gallery_retains_its_soundtrack_without_loading_it(
    make_parser, http, response, downloader
):
    parser = make_parser(DouyinParser)
    music = "https://lf9-music-east.douyinstatic.com/track.mp3"
    first = "https://cdn.example/first.jpg"
    second = "https://cdn.example/second.jpg"
    http.get.side_effect = [
        response(
            {
                "aweme_details": [
                    {
                        "desc": "Wallpaper collection",
                        "create_time": 1700000000,
                        "author": {"nickname": "Alice"},
                        "images": [{"url_list": [first]}, {"url_list": [second]}],
                        "music": {"play_url": {"url_list": [music]}},
                        "image_album_music_info": {"begin_time": 2500},
                    }
                ]
            }
        ),
        response(status=404),
    ]
    load = AsyncMock(side_effect=AssertionError("Gallery media should load on demand"))
    downloader.download.side_effect = lambda url, **_: MediaSource.from_url(url, load)

    result = await parser.parse(*parser.search_url(CASES["douyin"]["slides"].url))

    (gallery,) = result.contents
    assert isinstance(gallery, GalleryContent)
    assert [item.source.url for item in gallery.items] == [first, second]
    assert gallery.background_audio is not None
    assert gallery.background_audio.url == music
    assert gallery.background_audio.path is None
    assert gallery.background_start == 2.5
    load.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("quality", "expected"),
    [
        (None, ("primary", "mirror", "high", "vertical", "low", "unknown")),
        ("720", ("vertical", "low")),
        ("1080", ("primary", "mirror", "high", "vertical", "low")),
    ],
    ids=["existing-config", "720p", "1080p"],
)
async def test_video_uses_detail_address_with_ordered_mirrors(
    quality,
    expected,
    make_parser,
    monkeypatch,
    http,
    response,
    body_response,
    downloader,
):
    options = {"video_quality": quality} if quality else {}
    parser = make_parser(DouyinParser, **options)
    monkeypatch.setattr(parser, "ensure_ttwid", AsyncMock())
    case = CASES["douyin"]["video_short_link_issue_34"]
    work_id = "7717138960216034570"
    share_url = f"https://www.iesdouyin.com/share/video/{work_id}/"
    primary = "https://v11-weba.douyinvod.com/primary.mp4"
    mirror = "https://v95-web-sz.douyinvod.com/primary.mp4"
    high = "https://v11-weba.douyinvod.com/high.mp4"
    vertical = "https://v11-weba.douyinvod.com/vertical.mp4"
    low = "https://v11-weba.douyinvod.com/low.mp4"
    unknown = "https://v11-weba.douyinvod.com/unknown.mp4"
    item = {
        "desc": "Sample video",
        "author": {"nickname": "Alice"},
        "create_time": 1700000000,
        "statistics": {"play_count": 12000},
        "video": {
            "play_addr": {
                "url_list": [
                    "https://aweme.snssdk.com/aweme/v1/playwm/?video_id=sample"
                ]
            },
        },
    }
    state = {"loaderData": {"video_(id)/page": {"videoInfoRes": {"item_list": [item]}}}}
    detail = {
        **item,
        "aweme_id": work_id,
        "statistics": {"play_count": 0, "digg_count": 42},
        "video": {
            "duration": 26261,
            "play_addr": {"url_list": [primary, mirror], "width": 1920, "height": 1080},
            "bit_rate": [
                {
                    "bit_rate": 3000,
                    "play_addr": {"url_list": [low], "width": 640, "height": 360},
                },
                {
                    "bit_rate": 2000,
                    "play_addr": {
                        "url_list": [primary, high],
                        "width": 1920,
                        "height": 1080,
                    },
                },
                {"play_addr": {"url_list": [vertical], "width": 720, "height": 1280}},
                {"play_addr": {"url_list": [unknown], "width": 720}},
            ],
        },
    }
    http.get.side_effect = [
        response(status=302, headers={"Location": share_url}),
        response(html=f"<script>window._ROUTER_DATA = {json.dumps(state)}</script>"),
        body_response(json.dumps({"aweme_detail": detail})),
    ]

    result = await parser.parse(*parser.search_url(case.url))

    assert result.title == "Sample video"
    assert result.view_count == 12000
    assert result.like_count == 42
    (content,) = contents_of_type(result, VideoContent)
    assert content.duration == 26.261
    (download,) = download_calls(downloader, ".mp4")
    urls = {
        "primary": primary,
        "mirror": mirror,
        "high": high,
        "vertical": vertical,
        "low": low,
        "unknown": unknown,
    }
    assert (*download.args, *download.kwargs["backup_urls"]) == tuple(
        urls[name] for name in expected
    )
    if quality:
        assert download.kwargs["file_name"].startswith(f"douyin-{quality}p-")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("quality", "size"),
    [(None, 0), (None, 1_000_000), ("720", 0)],
    ids=["fallback", "probe-success", "unknown-resolution"],
)
async def test_video_uses_probe_result_or_play_address(
    quality, size, make_parser, monkeypatch, http, response, downloader
):
    parser = make_parser(DouyinParser, video_quality=quality)
    case = CASES["douyin"]["video"]
    video_id = urlsplit(case.url).path.rstrip("/").rsplit("/", 1)[-1]
    share_url = f"https://www.iesdouyin.com/share/video/{video_id}/"
    play_address = "https://aweme.snssdk.com/aweme/v1/playwm/?video_id=sample"
    cover = "https://cdn.example/cover.jpg"
    video = {
        "desc": "Sample video",
        "author": {"nickname": "Alice"},
        "create_time": 1700000000,
        "video": {
            "play_addr": {"url_list": [play_address]},
            "cover": {"url_list": [cover]},
            "duration": 26261,
        },
    }
    state = {
        "loaderData": {"video_(id)/page": {"videoInfoRes": {"item_list": [video]}}}
    }
    http.get.side_effect = [
        response(html=f"<script>window._ROUTER_DATA = {json.dumps(state)}</script>"),
        response(status=503),
    ]
    monkeypatch.setattr(parser, "ensure_ttwid", AsyncMock())
    probed_url = "https://cdn.example/probed.mp4"
    probe = (
        AsyncMock(return_value=ProbedVideo(probed_url, size, {}))
        if size
        else AsyncMock(side_effect=ParseException("Probe unavailable"))
    )
    monkeypatch.setattr(parser, "probe_video_url", probe)

    result = await parser.parse(*parser.search_url(case.url))

    assert http.get.call_args_list[0].args == (share_url,)
    assert result.title == "Sample video"
    assert result.author and result.author.name == "Alice"
    if quality:
        probe.assert_not_awaited()
        assert not contents_of_type(result, VideoContent)
        return

    probe.assert_awaited_once_with("sample", share_url)
    (content,) = contents_of_type(result, VideoContent)
    assert content.duration == 26.261
    assert content.source.size_bytes is None
    assert download_calls(downloader, ".mp4")[-1].args == (
        probed_url if size else play_address,
    )
    assert download_calls(downloader, ".jpg")[-1].args == (cover,)


def test_configured_ttwid_is_reused_for_share_page(make_parser):
    parser = make_parser(
        DouyinParser, cookies="sessionid=test; ttwid=ttwid_from_config"
    )

    assert parser._has_ttwid() is True
    headers = parser._sync_headers_for_url(
        "https://www.iesdouyin.com/share/video/1234567890123456/"
    )
    assert "ttwid=ttwid_from_config" in headers["Cookie"]


@pytest.mark.asyncio
async def test_ensure_ttwid_does_not_block_when_register_fails(make_parser):
    parser = make_parser(DouyinParser)
    parser._session.post.side_effect = ClientError("register endpoint down")

    await parser.ensure_ttwid()

    assert parser._has_ttwid() is False
