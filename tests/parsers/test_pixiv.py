"""Test Pixiv artwork search, work parsing, and comments."""

from datetime import datetime
from unittest.mock import AsyncMock, Mock, call
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest
from PIL import Image as PILImage

from astrbot.core.message.components import Image
from data.plugins.astrbot_plugin_parser.core.exception import ParseException
from data.plugins.astrbot_plugin_parser.core.models import (
    GalleryContent,
    ImageContent,
    MediaSource,
    StickerContent,
    TextContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import PixivParser
from data.plugins.astrbot_plugin_parser.core.public_api import serialize_post
from data.plugins.astrbot_plugin_parser.core.renderer import PostCardRenderer
from data.plugins.astrbot_plugin_parser.core.sender import MessageSender
from data.plugins.astrbot_plugin_parser.core.service import ParserService
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import (
    CASES,
    download_calls,
)


@pytest.mark.asyncio
async def test_search_returns_safe_artworks_with_parseable_urls(
    make_parser, downloader
):
    parser = make_parser(PixivParser)
    keyword = "初音ミク / 雪"
    thumbnail = "https://i.pximg.net/pixiv-cover.jpg"
    artwork = {
        "id": "123",
        "title": "Sample artwork",
        "userName": "Alice",
        "url": thumbnail,
        "xRestrict": 0,
    }
    other = {**artwork, "id": "124", "url": "https://example.invalid/cover.jpg"}

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.split(b"?")[0].decode() == (
            f"/ajax/search/artworks/{quote(keyword, safe='')}"
        )
        assert request.url.params["word"] == keyword
        assert request.url.params["p"] == "2"
        assert request.url.params["mode"] == "safe"
        assert request.url.params["s_mode"] == "s_tag"
        return httpx.Response(
            200,
            json={
                "error": False,
                "body": {
                    "illustManga": {
                        "data": [
                            {**artwork, "id": "111", "xRestrict": 1},
                            {**artwork, "id": "112", "xRestrict": 2},
                            {**artwork, "id": "113", "xRestrict": None},
                            {**artwork, "id": "../123"},
                            artwork,
                            other,
                            {**artwork, "id": "125", "url": None},
                        ]
                    }
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        parser.api._client = client
        results = await parser.search(f" {keyword} ", page=2, count=2)

    assert parser.supports_search
    assert [result.source_id for result in results] == ["123", "124", "125"]
    first, second, third = results
    assert first.platform.name == "pixiv"
    assert first.url == "https://www.pixiv.net/artworks/123"
    assert parser.search_url(first.url)[1]["pid"] == first.source_id
    assert first.title == artwork["title"]
    assert first.author.name == artwork["userName"]
    assert first.summary == ""
    assert isinstance(first.cover.source, MediaSource)
    assert second.cover is None
    assert third.cover is None
    assert download_calls(downloader, ".jpg") == [
        call(thumbnail, default_suffix=".jpg")
    ]


@pytest.mark.asyncio
async def test_search_accepts_empty_pixiv_result_page(make_parser):
    parser = make_parser(PixivParser)
    response = httpx.Response(200, json={"body": {"illustManga": {"data": []}}})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as client:
        parser.api._client = client
        assert await parser.search("no matching tag") == []


@pytest.mark.asyncio
async def test_search_reports_invalid_pixiv_result_page(make_parser):
    parser = make_parser(PixivParser)
    response = httpx.Response(200, json={"body": {"illustManga": {"data": None}}})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as client:
        parser.api._client = client
        with pytest.raises(ParseException, match="Pixiv API"):
            await parser.search("example")


@pytest.mark.asyncio
async def test_novel_retains_original_text_in_post_and_public_api(
    make_parser, monkeypatch, tmp_path
):
    parser = make_parser(PixivParser)
    original = (
        "Chapter one[newpage][[jumpuri: Source > https://example.invalid/]]"
        "[[rb: 漢字 > かんじ]][[jump:1]]\nChapter two"
    )
    get_novel = AsyncMock(
        return_value={
            "xRestrict": 0,
            "commentCount": 0,
            "title": "Sample novel",
            "likeCount": 21,
            "bookmarkCount": 0,
            "userId": "7",
            "content": original,
        }
    )
    monkeypatch.setattr(parser.api, "get_novel_detail", get_novel)
    monkeypatch.setattr(
        parser.api, "get_user_detail", AsyncMock(return_value={"name": "Alice"})
    )
    case = CASES["pixiv"]["novel"]
    url = case.url
    novel_id = parse_qs(urlsplit(url).query)["id"][0]

    result = await parser.parse(*parser.search_url(url))

    get_novel.assert_awaited_once_with(novel_id)
    assert result.url == url
    assert result.title == "Sample novel"
    assert result.author and result.author.name == "Alice"
    (novel,) = result.contents
    assert isinstance(novel, TextContent)
    assert novel.text == original
    response = serialize_post(result, {})
    assert response["text"] == original
    assert (response["like_count"], response["favorite_count"]) == (21, 0)
    assert response["contents"] == [{"kind": "text", "text": original}]
    assert not list(tmp_path.glob("*.txt"))


@pytest.mark.asyncio
@pytest.mark.parametrize("page_count", [1, 2])
async def test_illustration_sends_original_images_after_card(
    make_parser, monkeypatch, downloader, plugin_dir, tmp_path, page_count
):
    parser = make_parser(PixivParser)
    parser.cfg.font_path = plugin_dir / "resources" / "HYSongYunLangHeiW-1.ttf"
    parser.cfg.logo_dir = plugin_dir / "views" / "parser" / "logos"
    cover = "https://i.pximg.net/cover.jpg"
    originals = [
        f"https://i.pximg.net/original-{page}.jpg" for page in range(page_count)
    ]
    image_paths = {
        url: tmp_path / url.rsplit("/", 1)[-1] for url in (cover, *originals)
    }
    for path in image_paths.values():
        PILImage.new("RGB", (32, 24), "green").save(path)
    downloader.download.side_effect = lambda url, **_: MediaSource.from_path(
        image_paths[url]
    )
    monkeypatch.setattr(
        parser.api,
        "get_illust_detail",
        AsyncMock(
            return_value={
                "xRestrict": 0,
                "commentCount": 0,
                "pageCount": page_count,
                "title": "Sample illustration",
                "description": "Some scenery",
                "likeCount": 0,
                "bookmarkCount": 112,
                "viewCount": 504,
                "tags": {"tags": [{"tag": "風景", "translation": {"en": "landscape"}}]},
                "userId": "7",
                "urls": {"regular": cover},
            }
        ),
    )
    monkeypatch.setattr(
        parser.api, "get_user_detail", AsyncMock(return_value={"name": "Alice"})
    )
    get_pages = AsyncMock(
        return_value=[
            {"urls": {"original": original}, "width": 640, "height": 480}
            for original in originals
        ]
    )
    monkeypatch.setattr(parser.api, "get_pages", get_pages)
    url = CASES["pixiv"]["illustration"].url

    result = await parser.parse(*parser.search_url(url))

    get_pages.assert_awaited_once_with(urlsplit(url).path.rsplit("/", 1)[-1])
    assert result.title == "Sample illustration"
    assert (result.like_count, result.favorite_count) == (0, 112)
    assert result.view_count == 504
    assert result.author and result.author.name == "Alice"
    assert result.author.source_id == "7"
    assert result.author.profile_url == "https://www.pixiv.net/users/7"
    assert result.tags == ("風景",)
    assert isinstance(result.cover, ImageContent)
    text, gallery = result.contents
    assert isinstance(text, TextContent)
    assert "Some scenery\n" in text.text and "landscape" in text.text
    assert isinstance(gallery, GalleryContent)
    assert [item.dimensions for item in gallery.items] == [(640, 480)] * page_count
    assert [request.args[0] for request in download_calls(downloader, ".jpg")] == [
        cover,
        *originals,
    ]

    service = ParserService(parser.cfg)
    sender = MessageSender(parser.cfg, service, PostCardRenderer(parser.cfg, service))
    event = Mock(send=AsyncMock(), chain_result=lambda segments: segments)

    assert await sender.send_post(event, result)

    (card,), *attachments = [call.args[0] for call in event.send.await_args_list]
    assert isinstance(card, Image)
    assert card.file not in {path.as_uri() for path in image_paths.values()}
    assert all(isinstance(attachment, Image) for (attachment,) in attachments)
    assert [attachment.file for (attachment,) in attachments] == [
        image_paths[url].as_uri() for url in originals
    ]


@pytest.mark.asyncio
async def test_manga_retains_every_original_page(make_parser, monkeypatch, downloader):
    parser = make_parser(PixivParser, max_page=1)
    cover = "https://i.pximg.net/manga-cover.jpg"
    originals = [f"https://i.pximg.net/page-{index}.jpg" for index in range(3)]
    load = AsyncMock()
    downloader.download.side_effect = lambda url, **_: MediaSource.from_url(url, load)
    monkeypatch.setattr(
        parser.api,
        "get_illust_detail",
        AsyncMock(
            return_value={
                "xRestrict": 0,
                "commentCount": 0,
                "illustType": 1,
                "pageCount": len(originals),
                "title": "Sample manga",
                "userId": "7",
                "urls": {"regular": cover},
            }
        ),
    )
    monkeypatch.setattr(
        parser.api, "get_user_detail", AsyncMock(return_value={"name": "Alice"})
    )
    get_pages = AsyncMock(
        return_value=[
            {"urls": {"original": original}, "width": 640, "height": 800}
            for original in originals
        ]
    )
    monkeypatch.setattr(parser.api, "get_pages", get_pages)

    result = await parser.parse(*parser.search_url("pixivid 123"))

    assert result.title == "Sample manga"
    assert result.cover is not None and result.cover.source.url == cover
    get_pages.assert_awaited_once_with("123")
    (gallery,) = result.contents
    assert isinstance(gallery, GalleryContent)
    assert [(image.source.url, image.dimensions) for image in gallery.items] == [
        (original, (640, 800)) for original in originals
    ]
    response = serialize_post(result, {})
    assert [item["media"]["url"] for item in response["contents"]] == originals
    load.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", [1, 2, None], ids=["r18", "r18g", "unknown"])
async def test_restricted_illustration_skips_media(
    restriction, make_parser, monkeypatch, downloader
):
    parser = make_parser(PixivParser)
    monkeypatch.setattr(
        parser.api,
        "get_illust_detail",
        AsyncMock(return_value={"xRestrict": restriction, "commentCount": 5}),
    )
    get_pages = AsyncMock()
    monkeypatch.setattr(parser.api, "get_pages", get_pages)
    get_comments = AsyncMock()
    monkeypatch.setattr(parser.api, "get_comments", get_comments)

    url = CASES["pixiv"]["illustration"].url
    result = await parser.parse(*parser.search_url(url))

    assert not result.contents
    assert "R18" in result.extra["info"]
    get_pages.assert_not_awaited()
    get_comments.assert_not_awaited()
    assert not download_calls(downloader, ".jpg")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("work", "fetch_replies"),
    [("illustration", True), ("manga", True), ("novel", True), ("novel", False)],
)
async def test_parse_attaches_comment_threads(
    work, fetch_replies, make_parser, downloader
):
    parser = make_parser(PixivParser)
    parser.cfg.collection.max_comments = 2
    parser.cfg.collection.fetch_comment_replies = fetch_replies
    is_novel = work == "novel"
    kind = "novels" if is_novel else "illusts"
    identifier = "novel_id" if is_novel else "illust_id"
    detail_path = "/ajax/novel/123" if is_novel else "/ajax/illust/123"
    url = (
        "https://www.pixiv.net/novel/show.php?id=123"
        if is_novel
        else "https://www.pixiv.net/artworks/123"
    )
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        match request.url.path:
            case path if path == detail_path:
                body = {
                    "xRestrict": 0,
                    "title": "Sample work",
                    "userId": "7",
                    "illustType": 1 if work == "manga" else 0,
                    "pageCount": 2,
                    "content": "A chapter",
                    "commentOff": 0,
                    "commentCount": 10,
                }
            case "/ajax/user/7":
                body = {"name": "Creator"}
            case "/ajax/illust/123/pages" if not is_novel:
                body = [{"urls": {"original": "https://i.pximg.net/page.jpg"}}]
            case path if path == f"/ajax/{kind}/comments/roots":
                if request.url.params["offset"] == "3":
                    assert request.url.params[identifier] == "123"
                    assert request.url.params["limit"] == "2"
                    return httpx.Response(
                        200,
                        json={
                            "error": False,
                            "body": {
                                "comments": [
                                    {
                                        "id": "4",
                                        "comment": "Last comment",
                                        "hasReplies": True,
                                    }
                                ],
                                "hasNext": False,
                            },
                        },
                    )
                assert dict(request.url.params) == {
                    identifier: "123",
                    "offset": "0",
                    "limit": "2",
                }
                body = {
                    "comments": [
                        {"id": "1", "userName": "Alice", "stampId": "304"},
                        {
                            "id": "2",
                            "userName": "Bob",
                            "comment": "Nice",
                            "hasReplies": True,
                        },
                        {
                            "id": "3",
                            "userName": "Carol",
                            "comment": "Over the configured limit",
                            "hasReplies": True,
                        },
                    ],
                    "hasNext": True,
                }
            case path if path == f"/ajax/{kind}/comments/replies":
                assert dict(request.url.params) == {"comment_id": "2", "page": "1"}
                body = {
                    "comments": [
                        {
                            "id": str(index),
                            "userName": "Creator",
                            "replyToUserName": "Bob",
                            "comment": f"Thanks &amp; hi {index}",
                            "commentDate": "2026-10-05 01:00",
                        }
                        for index in range(1, 5)
                    ],
                    "hasNext": True,
                }
            case _:
                pytest.fail(f"Unexpected Pixiv request to {request.url}")
        return httpx.Response(200, json={"error": False, "body": body})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        parser.api._client = client
        result = await parser.parse(*parser.search_url(url))

        continuation = result.comment_thread
        assert continuation.state == "more" and continuation.next_position == 3
        last = await parser.get_comment_page(continuation, continuation.next_position)

    assert [comment.text for comment in last.items] == ["Last comment"]
    assert last.next_position is None
    assert result.comment_count == 10
    assert [comment.author for comment in result.comments] == ["Alice", "Bob", "Carol"]
    stamp, thread, extra = result.comments
    assert extra.text == "Over the configured limit"
    (sticker,) = stamp.contents
    assert isinstance(sticker, StickerContent)
    assert stamp.text == sticker.alt == "[贴纸]"
    assert call(
        "https://s.pximg.net/common/images/stamp/generated-stamps/304_s.jpg",
        default_suffix=".jpg",
    ) in download_calls(downloader, ".jpg")
    if fetch_replies:
        assert [reply.text for reply in thread.replies] == [
            "Thanks & hi 1",
            "Thanks & hi 2",
            "Thanks & hi 3",
            "Thanks & hi 4",
        ]
        assert thread.replies[0].reply_name == "Bob"
        assert thread.replies[0].timestamp == int(
            datetime.fromisoformat("2026-10-05T01:00:00+09:00").timestamp()
        )
    else:
        assert not thread.replies
    assert requests.count(f"/ajax/{kind}/comments/roots") == 2
    assert requests.count(f"/ajax/{kind}/comments/replies") == int(fetch_replies)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limit", "closed", "failed_endpoint"),
    [(0, 0, None), (3, 1, None), (3, 0, "roots"), (3, 0, "replies")],
    ids=["disabled", "closed", "roots-offline", "replies-offline"],
)
async def test_parse_preserves_novel_when_comments_are_unavailable(
    limit, closed, failed_endpoint, make_parser
):
    parser = make_parser(PixivParser)
    parser.cfg.collection.max_comments = limit
    comment_requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/ajax/novel/123":
                body = {
                    "xRestrict": 0,
                    "userId": "7",
                    "title": "Visible novel",
                    "content": "A chapter",
                    "commentOff": closed,
                    "commentCount": 10,
                }
            case "/ajax/user/7":
                body = {"name": "Creator"}
            case "/ajax/novels/comments/roots":
                comment_requests.append("roots")
                if failed_endpoint == "roots":
                    return httpx.Response(200, text="Invalid JSON")
                body = {
                    "comments": [{"id": "1", "comment": "Nice", "hasReplies": True}]
                }
            case "/ajax/novels/comments/replies":
                comment_requests.append("replies")
                return httpx.Response(503)
            case _:
                pytest.fail(f"Unexpected Pixiv request to {request.url}")
        return httpx.Response(200, json={"error": False, "body": body})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        parser.api._client = client
        result = await parser.parse(
            *parser.search_url("https://www.pixiv.net/novel/show.php?id=123")
        )

    assert result.title == "Visible novel"
    (novel,) = result.contents
    assert isinstance(novel, TextContent)
    assert novel.text == "A chapter"
    if failed_endpoint == "replies":
        assert comment_requests == ["roots", "replies"]
        (comment,) = result.comments
        assert comment.text == "Nice"
        assert not comment.replies
    else:
        assert comment_requests == (["roots"] if failed_endpoint == "roots" else [])
        assert not result.comments
