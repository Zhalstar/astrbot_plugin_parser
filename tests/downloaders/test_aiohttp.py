"""Exercise HTTP downloads against a local server."""

import asyncio
import ssl
from types import SimpleNamespace
from typing import cast

import pytest
from aiohttp import ClientConnectorCertificateError, web
from aiohttp.client_reqrep import ConnectionKey

from data.plugins.astrbot_plugin_parser.core.config import PluginConfig
from data.plugins.astrbot_plugin_parser.core.downloaders import (
    AiohttpDownloader,
    HttpxDownloader,
)
from data.plugins.astrbot_plugin_parser.core.exception import DownloadException


@pytest.mark.asyncio
async def test_stream_rotates_nodes_and_only_caches_complete_response(
    tmp_path, monkeypatch
):
    requested = []

    async def respond(request):
        candidate = request.match_info["candidate"]
        requested.append(candidate)
        if candidate == "busy":
            return web.Response(status=429)
        if candidate == "partial":
            response = web.StreamResponse(headers={"Content-Length": "1024"})
            await response.prepare(request)
            await response.write(b"partial")
            request.transport.close()
            return response
        if candidate == "empty":
            return web.Response(body=b"")
        return web.Response(body=b"complete")

    app = web.Application()
    app.router.add_get("/{candidate}", respond)
    runner = web.AppRunner(app)
    await runner.setup()
    config = cast(
        PluginConfig,
        SimpleNamespace(
            temp_dir=tmp_path,
            rules=SimpleNamespace(source_max_size=1),
            network=SimpleNamespace(download_timeout=3, download_retry_times=0),
        ),
    )
    downloader = AiohttpDownloader(config)
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        base = f"http://127.0.0.1:{port}"
        expired = "https://expired.bilivideo.com/video.m4s"
        get = downloader.client.get

        def request(url, **kwargs):
            assert kwargs.get("ssl", True) is True
            if url == expired:
                requested.append("expired")
                connection = ConnectionKey(
                    host="expired.bilivideo.com",
                    port=443,
                    is_ssl=True,
                    ssl=True,
                    proxy=None,
                    proxy_auth=None,
                    proxy_headers_hash=None,
                )
                error = ssl.SSLCertVerificationError(1, "certificate has expired")
                raise ClientConnectorCertificateError(connection, error)
            return get(url, **kwargs)

        monkeypatch.setattr(downloader.client, "get", request)
        path = await downloader.streamd(
            expired,
            file_name="video.mp4",
            backup_urls=tuple(
                f"{base}/{node}" for node in ("busy", "partial", "empty", "good")
            ),
        )

        assert requested == ["expired", "busy", "partial", "empty", "good"]
        assert path.read_bytes() == b"complete"
        assert list(tmp_path.iterdir()) == [path]

        with pytest.raises(DownloadException):
            await downloader.streamd(
                f"{base}/partial", file_name="failed.mp4", backup_urls=(f"{base}/busy",)
            )
        assert list(tmp_path.iterdir()) == [path]

        requested.clear()
        await downloader.streamd(
            f"{base}/good", file_name="healthy.mp4", backup_urls=(f"{base}/busy",)
        )
        assert requested == ["good"]
    finally:
        await downloader.close()
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("downloader_type", "other_type"),
    [(AiohttpDownloader, AiohttpDownloader), (HttpxDownloader, AiohttpDownloader)],
)
async def test_generic_image_suffix_is_resolved_on_first_load(
    tmp_path, make_parser_config, downloader_type, other_type
):
    image = b"\x89PNG\r\n\x1a\nimage data"
    requests = 0

    async def respond(_request):
        nonlocal requests
        requests += 1
        return web.Response(body=image)

    app = web.Application()
    app.router.add_get("/cover.image", respond)
    runner = web.AppRunner(app)
    await runner.setup()
    config = make_parser_config("fanqie")
    downloader = downloader_type(config)
    other_downloader = other_type(config)
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        url = f"http://127.0.0.1:{port}/cover.image"
        first = downloader.download_img(url)
        second = other_downloader.download_img(url)
        assert first.url == second.url == url
        assert first.path is second.path is None
        assert requests == 0
        assert not list(tmp_path.iterdir())

        first_path, second_path = await asyncio.gather(
            first.get_path(), second.get_path()
        )
        assert first_path == second_path
        assert first_path.suffix == ".png"
        assert first_path.read_bytes() == image
        assert list(tmp_path.iterdir()) == [first_path]
        assert requests == 1

        raw_path = await downloader.streamd(url, file_name="raw.image")
        assert raw_path.name == "raw.image"
        assert raw_path.read_bytes() == image
    finally:
        await downloader.close()
        await other_downloader.close()
        await runner.cleanup()
