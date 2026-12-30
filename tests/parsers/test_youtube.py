"""Test YouTube media selection."""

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
    ImageContent,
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
