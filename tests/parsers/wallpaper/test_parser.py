"""Offline tests for Wallpaper Engine Workshop parser and search."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from data.plugins.astrbot_plugin_parser.core.exception import (
    ContentUnavailableError,
    DownloadException,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    AudioContent,
    GalleryContent,
    ImageContent,
    TextContent,
    VideoContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers.wallpaper import WallpaperParser
from data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.parser import (
    CACHE_COMPLETE_MARKER,
    _clean_steam_bbcode,
    _prune_wallpaper_cache,
)
from data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.steam_cdn import (
    SteamDownloadError,
)
from data.plugins.astrbot_plugin_parser.tests.parsers.wallpaper.test_unpack import (
    build_pkg,
    build_tex_embedded,
    make_png_bytes,
)

STEAM_CRED_JSON = json.dumps({"account_name": "owner", "refresh_token": "a.b.c"})


def _make_ssr_html(results: list[dict]) -> str:
    query_data = {
        "mutations": [],
        "queries": [
            {
                "queryHash": '["workshop_browse",{"appid":431960}]',
                "state": {
                    "data": {
                        "eresult": 1,
                        "current_page": 1,
                        "total_pages": 1,
                        "total_count": len(results),
                        "results": results,
                    }
                },
            }
        ],
    }
    outer = {"renderContext": {"queryData": json.dumps(query_data)}}
    return f'<html><head><script id="valve-ssr-data">{json.dumps(outer)}</script></head><body></body></html>'


@pytest.mark.asyncio
async def test_search_ssr_parses_results_and_filters_mature(
    make_parser, http, body_response, downloader
):
    parser = make_parser(WallpaperParser, steam_api_key="")
    items = [
        {
            "publishedfileid": "1001",
            "creator": "76561198000000001",
            "title": "Cyberpunk Rain",
            "preview_url": "https://images.steamusercontent.com/ugc/1/A/",
            "file_size": "5242880",
            "time_created": 1700000000,
            "time_updated": 1700001000,
            "views": 1200,
            "favorited": 88,
            "num_comments_public": 4,
            "tags": [
                {"tag": "Video", "display_name": "Video"},
                {"tag": "3840 x 2160", "display_name": "3840 x 2160"},
                {"tag": "Everyone", "display_name": "Everyone"},
            ],
            "content_descriptorids": [],
        },
        {
            "publishedfileid": "1002",
            "creator": "76561198000000002",
            "title": "Blocked Adult Item",
            "preview_url": "https://images.steamusercontent.com/ugc/2/B/",
            "tags": [{"tag": "Mature", "display_name": "Mature"}],
            "content_descriptorids": [3],
        },
        {
            "publishedfileid": "1003",
            "creator": "76561198000000003",
            "title": "Questionable Item",
            "preview_url": "https://images.steamusercontent.com/ugc/3/C/",
            "tags": [{"tag": "Questionable", "display_name": "Questionable"}],
            "content_descriptorids": [],
        },
    ]
    http.get.side_effect = [body_response(_make_ssr_html(items))]

    results = await parser.search("cyberpunk", page=1, count=10)

    assert len(results) == 1
    post = results[0]
    assert post.source_id == "1001"
    assert post.title == "Cyberpunk Rain"
    assert post.url == "https://steamcommunity.com/sharedfiles/filedetails/?id=1001"
    assert post.summary == "5.0MB · Video · 4K"
    assert post.author is None
    assert post.view_count == 1200
    assert post.favorite_count == 88
    assert post.comment_count == 4
    assert post.contents is None
    assert post.cover is not None
    assert downloader.download.call_count == 1
    called_url = http.get.call_args.args[0]
    assert "browsesort=textsearch" in called_url
    assert "actualsort=textsearch" in called_url
    assert "requiredtags%5B0%5D=Everyone" in called_url
    assert "excludedtags%5B0%5D=Questionable" in called_url
    assert "excludedtags%5B1%5D=Mature" in called_url


@pytest.mark.asyncio
async def test_search_and_parse_age_ratings_questionable_option(
    make_parser, http, response, body_response
):
    items = [
        {
            "publishedfileid": "1001",
            "title": "All Ages",
            "preview_url": "https://images.steamusercontent.com/ugc/1/A/",
            "tags": [{"tag": "Everyone"}],
        },
        {
            "publishedfileid": "1003",
            "title": "Questionable Swimsuit",
            "preview_url": "https://images.steamusercontent.com/ugc/3/C/",
            "tags": [{"tag": "Questionable"}],
        },
        {
            "publishedfileid": "1002",
            "title": "Blocked Mature",
            "preview_url": "https://images.steamusercontent.com/ugc/2/B/",
            "tags": [{"tag": "Mature"}],
        },
    ]

    # Default Everyone-only blocks Questionable on parse
    strict_parser = make_parser(WallpaperParser)
    http.post.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "1003",
                            "result": 1,
                            "consumer_app_id": 431960,
                            "title": "Questionable Swimsuit",
                            "tags": [{"tag": "Questionable"}],
                        }
                    ]
                }
            }
        )
    ]
    with pytest.raises(ContentUnavailableError, match="Questionable"):
        await strict_parser.parse(
            *strict_parser.search_url(
                "https://steamcommunity.com/sharedfiles/filedetails/?id=1003"
            )
        )

    # Enabling Everyone + Questionable excludes only Mature and allows Questionable
    q_parser = make_parser(
        WallpaperParser, age_ratings=["Everyone", "Questionable", "Mature"]
    )
    http.get.side_effect = [body_response(_make_ssr_html(items))]
    results = await q_parser.search("tifa", page=1, count=10)
    assert [p.source_id for p in results] == ["1001", "1003"]
    called_url = http.get.call_args.args[0]
    assert "requiredtags" not in called_url
    assert "excludedtags%5B0%5D=Mature" in called_url

    # Questionable-only passes requiredtags[0]=Questionable and excludes Everyone & Mature
    only_q = make_parser(WallpaperParser, age_ratings=["Questionable"])
    http.get.side_effect = [body_response(_make_ssr_html(items))]
    results_q = await only_q.search("tifa", page=1, count=10)
    assert [p.source_id for p in results_q] == ["1003"]
    q_url = http.get.call_args.args[0]
    assert "requiredtags%5B0%5D=Questionable" in q_url
    assert "excludedtags%5B0%5D=Everyone" in q_url
    assert "excludedtags%5B1%5D=Mature" in q_url


@pytest.mark.asyncio
async def test_search_via_steam_api(make_parser, http, response):
    parser = make_parser(WallpaperParser, steam_api_key="test-key")
    http.get.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "2002",
                            "title": "API Wallpaper",
                            "preview_url": "https://images.steamusercontent.com/ugc/2/C/",
                            "file_size": "1048576",
                            "tags": [{"tag": "Scene"}],
                        },
                        {
                            "publishedfileid": "2003",
                            "title": "Filtered Mature",
                            "tags": [{"tag": "Mature"}],
                        },
                    ]
                }
            }
        )
    ]

    results = await parser.search("star", page=1, count=5)
    assert len(results) == 1
    assert results[0].source_id == "2002"
    assert results[0].title == "API Wallpaper"
    params = http.get.call_args.kwargs["params"]
    assert params["query_type"] == 12
    assert params["requiredtags[0]"] == "Everyone"
    assert params["excludedtags[0]"] == "Questionable"
    assert params["excludedtags[1]"] == "Mature"
    assert params["excluded_content_descriptors[0]"] == 3
    assert params["excluded_content_descriptors[1]"] == 4


@pytest.mark.asyncio
async def test_parse_preview_retains_embedded_comments_and_default_skips_download(
    make_parser, http, response, body_response, monkeypatch
):
    parser = make_parser(
        WallpaperParser,
        download_source=False,
        cookies=STEAM_CRED_JSON,
    )
    parser.cfg.collection.max_comments = 2

    def _forbidden_cm(**kwargs):
        raise AssertionError("CM client must not run when download_source is False")

    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.parser.SteamWorkshopCMClient",
        _forbidden_cm,
    )

    details_payload = {
        "response": {
            "publishedfiledetails": [
                {
                    "publishedfileid": "1425503532",
                    "creator": "76561197975619619",
                    "result": 1,
                    "consumer_app_id": 431960,
                    "title": "Pac-Man",
                    "description": "Retro description",
                    "file_size": "669195",
                    "hcontent_file": "5053211922704129595",
                    "preview_url": "https://images.steamusercontent.com/ugc/1/P/",
                    "subscriptions": 1000,
                    "favorited": 50,
                    "views": 500,
                    "time_created": 1530216732,
                    "time_updated": 1743973757,
                    "tags": [{"tag": "Scene"}, {"tag": "1920 x 1080"}],
                }
            ]
        }
    }
    detail_html = """
    <div class="creatorsBlock">
      <div class="friendBlock">
        <a class="friendBlockLinkOverlay" href="https://steamcommunity.com/id/biohazard"></a>
        <div class="playerAvatar"><img src="https://avatars.fastly.steamstatic.com/abc_medium.jpg"></div>
        <div class="friendBlockContent">Biohazard<br><span class="friendSmallText">离线</span></div>
      </div>
    </div>
    <div id="highlightContent">Pac-Man HTML Desc</div>
    <div class="highlight_strip_screenshot"><img src="https://images.steamusercontent.com/ugc/2/EXTRA/?imw=100"></div>
    <div class="commentthread_count_label"><span id="commentthread_PublishedFile_Public_1_totalcount">12</span></div>
    <div class="commentthread_comment" id="comment_991">
      <div class="commentthread_comment_avatar"><img src="https://avatars.fastly.steamstatic.com/u1.jpg"></div>
      <a class="commentthread_author_link">PlayerA</a>
      <div class="commentthread_comment_timestamp" data-timestamp="1770000001"></div>
      <div class="commentthread_comment_text">Nice wallpaper!</div>
    </div>
    <div class="commentthread_comment" id="comment_992">
      <a class="commentthread_author_link">PlayerB</a>
      <div class="commentthread_comment_text">Second comment</div>
    </div>
    <div class="commentthread_comment" id="comment_993">
      <a class="commentthread_author_link">PlayerC</a>
      <div class="commentthread_comment_text">Third embedded comment retained</div>
    </div>
    """
    http.post.side_effect = [response(details_payload)]
    http.get.side_effect = [body_response(detail_html)]

    post = await parser.parse(
        *parser.search_url("https://steamcommunity.com/sharedfiles/filedetails/?id=1425503532")
    )

    assert post.title == "Pac-Man"
    assert post.author is not None and post.author.name == "Biohazard"
    assert post.comment_count == 12
    # All embedded page comments are kept in parse(); chat sender slices later.
    assert [c.text for c in post.comments] == [
        "Nice wallpaper!",
        "Second comment",
        "Third embedded comment retained",
    ]
    assert post.comment_thread is not None
    assert post.comment_thread.state == "more"
    assert post.comment_thread.next_position == 3
    assert post.extra["platform_metrics"]["subscriptions"] == 1000
    images = [c for c in post.contents if isinstance(c, ImageContent)]
    assert len(images) == 2
    texts = [c.text for c in post.contents if isinstance(c, TextContent)]
    assert any("Pac-Man HTML Desc" in t for t in texts)


@pytest.mark.asyncio
async def test_parse_rejects_non_wallpaper_engine_app(make_parser, http, response):
    parser = make_parser(WallpaperParser)
    http.post.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {"publishedfileid": "123", "result": 1, "consumer_app_id": 570}
                    ]
                }
            }
        )
    ]
    with pytest.raises(ContentUnavailableError, match="431960"):
        await parser.parse(
            *parser.search_url("https://steamcommunity.com/sharedfiles/filedetails/?id=123")
        )


@pytest.mark.asyncio
async def test_parse_rejects_mature_item(make_parser, http, response):
    parser = make_parser(WallpaperParser)
    http.post.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "456",
                            "result": 1,
                            "consumer_app_id": 431960,
                            "title": "Adult Theme",
                            "tags": [{"tag": "Mature"}],
                        }
                    ]
                }
            }
        )
    ]
    with pytest.raises(ContentUnavailableError, match="过滤"):
        await parser.parse(
            *parser.search_url("https://steamcommunity.com/sharedfiles/filedetails/?id=456")
        )


@pytest.mark.asyncio
async def test_parse_skips_oversized_source_download(
    make_parser, http, response, body_response
):
    parser = make_parser(
        WallpaperParser,
        download_source=True,
        cookies=STEAM_CRED_JSON,
    )
    parser.cfg.max_size = 1024 * 1024  # 1 MB
    http.post.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "888",
                            "result": 1,
                            "consumer_app_id": 431960,
                            "title": "Huge 4K",
                            "file_size": str(50 * 1024 * 1024),
                            "hcontent_file": "12345",
                            "preview_url": "https://images.steamusercontent.com/ugc/8/P/",
                            "tags": [{"tag": "Video"}],
                        }
                    ]
                }
            }
        )
    ]
    http.get.side_effect = [body_response("<html></html>")]

    post = await parser.parse(
        *parser.search_url("https://steamcommunity.com/sharedfiles/filedetails/?id=888")
    )
    texts = [c.text for c in post.contents if isinstance(c, TextContent)]
    assert any("超过当前上限" in t for t in texts)


@pytest.mark.asyncio
async def test_parse_downloads_video_lazily_via_cm_client(
    make_parser, http, response, body_response, monkeypatch, tmp_path: Path
):
    parser = make_parser(
        WallpaperParser,
        download_source=True,
        cookies=STEAM_CRED_JSON,
    )

    called = 0

    class FakeCM:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def download_workshop_manifest(self, *, out_dir: Path, **kwargs):
            nonlocal called
            called += 1
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "project.json").write_text(
                json.dumps({"type": "video", "title": "Loop", "file": "loop.mp4"}),
                encoding="utf-8",
            )
            mp4 = out_dir / "loop.mp4"
            mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
            return [mp4]

    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.parser.SteamWorkshopCMClient",
        FakeCM,
    )
    http.post.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "777",
                            "result": 1,
                            "consumer_app_id": 431960,
                            "title": "Loop",
                            "file_size": "2048",
                            "hcontent_file": "987654321",
                            "preview_url": "https://images.steamusercontent.com/ugc/7/P/",
                            "tags": [{"tag": "Video"}],
                        }
                    ]
                }
            }
        )
    ]
    http.get.side_effect = [body_response("<html></html>")]

    post = await parser.parse(
        *parser.search_url("https://steamcommunity.com/workshop/filedetails/?l=schinese&id=777")
    )
    videos = [c for c in post.contents if isinstance(c, VideoContent)]
    assert len(videos) == 1
    assert called == 0
    assert videos[0].source.path is None
    loaded_path = await videos[0].source.get_path()
    assert called == 1
    assert loaded_path == tmp_path / "wallpaper" / "777_987654321" / "loop.mp4"
    # Preview image is reused as video cover and not duplicated.
    assert not [c for c in post.contents if isinstance(c, ImageContent)]
    assert not any("类型：" in c.text for c in post.contents if isinstance(c, TextContent))


@pytest.mark.asyncio
async def test_parse_unpacks_scene_gallery_and_audio_via_cm_client(
    make_parser, http, response, body_response, monkeypatch
):
    parser = make_parser(
        WallpaperParser,
        download_source=True,
        unpack_scene=True,
        cookies=STEAM_CRED_JSON,
    )

    class SceneCM:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def download_workshop_manifest(self, *, out_dir: Path, **kwargs):
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "project.json").write_text(
                json.dumps({"type": "scene", "title": "Night"}), encoding="utf-8"
            )
            tex = build_tex_embedded(make_png_bytes(400, 300), free_fmt=13)
            pkg = build_pkg({"materials/bg.tex": tex, "sounds/bgm.mp3": b"ID3fake"})
            pkg_file = out_dir / "scene.pkg"
            pkg_file.write_bytes(pkg)
            return [pkg_file]

    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.parser.SteamWorkshopCMClient",
        SceneCM,
    )
    http.post.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "555",
                            "result": 1,
                            "consumer_app_id": 431960,
                            "title": "Night",
                            "file_size": "4096",
                            "hcontent_file": "111",
                            "preview_url": "https://images.steamusercontent.com/ugc/5/P/",
                            "tags": [{"tag": "Scene"}],
                        }
                    ]
                }
            }
        )
    ]
    http.get.side_effect = [body_response("<html></html>")]

    post = await parser.parse(
        *parser.search_url("https://steamcommunity.com/sharedfiles/filedetails/?id=555")
    )
    galleries = [c for c in post.contents if isinstance(c, GalleryContent)]
    audios = [c for c in post.contents if isinstance(c, AudioContent)]
    assert len(galleries) == 1
    assert len(galleries[0].items) == 1
    assert len(audios) == 1
    assert audios[0].title == "bgm"


def test_clean_steam_bbcode():
    raw = (
        "[h1]Title[/h1]\n[b]Bold[/b] [url=https://example.com]Link[/url]\n"
        "[img]https://example.com/a.png[/img][list][*]Item 1[*]Item 2[/list]"
    )
    cleaned = _clean_steam_bbcode(raw)
    assert "[h1]" not in cleaned and "[b]" not in cleaned and "[img]" not in cleaned
    assert "Link (https://example.com)" in cleaned
    assert "• Item 1" in cleaned


def test_prune_wallpaper_cache_evicts_oldest_and_stale_tmp(tmp_path: Path):
    root = tmp_path / "wallpaper"
    root.mkdir()
    stale = root / ".tmp-old-1234"
    stale.mkdir()
    os.utime(stale, (1000, 1000))

    dirs = []
    for idx in range(4):
        d = root / f"item_{idx}"
        d.mkdir()
        (d / "video.mp4").write_bytes(b"x" * 100)
        marker = d / CACHE_COMPLETE_MARKER
        marker.write_text("ok", encoding="utf-8")
        ts = 2000 + idx * 100
        os.utime(marker, (ts, ts))
        dirs.append(d)

    _prune_wallpaper_cache(root, max_entries=2, max_total_bytes=250, keep=dirs[0])
    assert not stale.exists()
    assert dirs[0].exists()
    assert dirs[3].exists()
    assert not dirs[1].exists() and not dirs[2].exists()


@pytest.mark.asyncio
async def test_failed_download_cleans_staging_and_concurrent_dedups(
    make_parser, http, response, body_response, monkeypatch, tmp_path: Path
):
    parser = make_parser(
        WallpaperParser,
        download_source=True,
        cookies=STEAM_CRED_JSON,
    )
    attempts = 0

    class FlakyCM:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def download_workshop_manifest(self, *, out_dir: Path, **kwargs):
            nonlocal attempts
            attempts += 1
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "partial.tmp").write_bytes(b"half")
            if attempts == 1:
                raise SteamDownloadError("transient chunk error")
            await asyncio.sleep(0.02)
            (out_dir / "project.json").write_text(
                json.dumps({"type": "video", "file": "ok.mp4"}), encoding="utf-8"
            )
            (out_dir / "ok.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
            return [out_dir / "ok.mp4"]

    monkeypatch.setattr(
        "data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.parser.SteamWorkshopCMClient",
        FlakyCM,
    )

    def _detail():
        return response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "900",
                            "result": 1,
                            "consumer_app_id": 431960,
                            "title": "Retryable",
                            "file_size": "1024",
                            "hcontent_file": "42",
                            "preview_url": "https://images.steamusercontent.com/ugc/9/P/",
                            "tags": [{"tag": "Video"}],
                        }
                    ]
                }
            }
        )

    http.post.side_effect = [_detail(), _detail(), _detail()]
    http.get.side_effect = [
        body_response("<html></html>"),
        body_response("<html></html>"),
        body_response("<html></html>"),
    ]
    url = "https://steamcommunity.com/sharedfiles/filedetails/?id=900"

    first = await parser.parse(*parser.search_url(url))
    v1 = [c for c in first.contents if isinstance(c, VideoContent)]
    assert len(v1) == 1
    with pytest.raises(DownloadException, match="transient chunk error"):
        await v1[0].source.get_path()
    assert not (tmp_path / "wallpaper" / "900_42").exists()
    assert not list((tmp_path / "wallpaper").glob(".tmp-*"))

    p2, p3 = await asyncio.gather(
        parser.parse(*parser.search_url(url)),
        parser.parse(*parser.search_url(url)),
    )
    v2 = next(c for c in p2.contents if isinstance(c, VideoContent))
    v3 = next(c for c in p3.contents if isinstance(c, VideoContent))
    path2, path3 = await asyncio.gather(v2.source.get_path(), v3.source.get_path())
    assert attempts == 2
    assert path2 == path3 == tmp_path / "wallpaper" / "900_42" / "ok.mp4"


@pytest.mark.asyncio
async def test_comment_ajax_fallback_and_pagination(
    make_parser, http, response, body_response
):
    parser = make_parser(WallpaperParser, download_source=False)
    parser.cfg.collection.max_comments = 2

    page1_html = """
    <div class="commentthread_comment" id="comment_101">
      <a class="commentthread_author_link">User1</a>
      <div class="commentthread_comment_timestamp" data-timestamp="1770000001"></div>
      <div class="commentthread_comment_text">First!</div>
    </div>
    <div class="commentthread_comment" id="comment_102">
      <a class="commentthread_author_link">User2</a>
      <div class="commentthread_comment_timestamp" data-timestamp="1770000002"></div>
      <div class="commentthread_comment_text">Second!</div>
    </div>
    """
    page2_html = """
    <div class="commentthread_comment" id="comment_103">
      <a class="commentthread_author_link">User3</a>
      <div class="commentthread_comment_timestamp" data-timestamp="1770000003"></div>
      <div class="commentthread_comment_text">Third!</div>
    </div>
    """
    http.post.side_effect = [
        response(
            {
                "response": {
                    "publishedfiledetails": [
                        {
                            "publishedfileid": "1425503532",
                            "creator": "76561197975619619",
                            "result": 1,
                            "consumer_app_id": 431960,
                            "title": "Pac-Man",
                            "preview_url": "https://images.steamusercontent.com/ugc/1/P/",
                            "tags": [{"tag": "Scene"}],
                        }
                    ]
                }
            }
        ),
        response({"success": True, "total_count": 3, "comments_html": page1_html}),
        response({"success": True, "total_count": 3, "comments_html": page2_html}),
    ]
    http.get.side_effect = [body_response("<html><body>agecheck</body></html>")]

    post = await parser.parse(
        *parser.search_url("https://steamcommunity.com/sharedfiles/filedetails/?id=1425503532")
    )
    assert post.comment_count == 3
    assert [c.text for c in post.comments] == ["First!", "Second!"]
    assert post.comment_thread is not None
    assert post.comment_thread.state == "more"
    assert post.comment_thread.next_position == 2

    next_page = await parser.get_comment_page(
        post.comment_thread, post.comment_thread.next_position
    )
    assert next_page.total == 3
    assert [c.text for c in next_page.items] == ["Third!"]
    assert next_page.next_position is None
