"""Download text and media over HTTP using HTTPX."""

from asyncio import timeout, to_thread
from pathlib import Path
from uuid import uuid4

import aiofiles
import httpx

from astrbot.api import logger

from ..config import PluginConfig
from ..exception import ParseException, SizeLimitException, ZeroSizeException
from .http_media import HttpMediaDownloader


class HttpxDownloader(HttpMediaDownloader):
    """Download text per request and reuse a separate session for media.

    Args:
        config: Plugin configuration for storage, limits, and timeouts.
        headers: Default media request headers.
        proxy: Explicit proxy URL, or None to connect directly.
    """

    _retryable_errors = (*HttpMediaDownloader._retryable_errors, httpx.HTTPError)

    def __init__(
        self,
        config: PluginConfig,
        *,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> None:
        super().__init__(config, headers=headers, proxy=proxy)
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        """Return the media session, creating it on first access."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                proxy=self.proxy,
                timeout=None,
                trust_env=False,
                follow_redirects=True,
            )
        return self._client

    async def close(self) -> None:
        """Close the media session if a download opened it."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def download_text(
        self, url: str, *, headers: dict[str, str] | None = None
    ) -> str:
        """Download and decode up to 4 MiB of text.

        Args:
            url: URL to request.
            headers: Optional request headers.

        Returns:
            The decoded response body.

        Raises:
            httpx.HTTPStatusError: The response is unsuccessful or redirects.
            ParseException: The decoded response body exceeds the size limit.
            TimeoutError: The request times out.
        """
        try:
            async with (
                httpx.AsyncClient(
                    headers=headers,
                    timeout=self.cfg.network.common_timeout or None,
                    proxy=self.proxy,
                    trust_env=False,
                    follow_redirects=False,
                ) as client,
                client.stream("GET", url) as response,
            ):
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                    body.extend(chunk)
                    if len(body) > 4 * 1024 * 1024:
                        raise ParseException("网页内容过大")
                return body.decode(response.encoding or "utf-8", errors="replace")
        except httpx.TimeoutException as exc:
            raise TimeoutError from exc

    async def _stream_once(
        self, url: str, file_path: Path, headers: dict[str, str]
    ) -> None:
        """Stream a complete media response into the cache.

        Args:
            url: Direct HTTP(S) media URL.
            file_path: Cache path to publish on success.
            headers: Media request headers.

        Raises:
            SizeLimitException: The decoded response exceeds the configured limit.
            ZeroSizeException: The response has no body.
            httpx.HTTPError: The HTTP request fails or the response is incomplete.
            TimeoutError: The download exceeds the configured time limit.
        """
        partial_path = file_path.with_name(f".{uuid4().hex}.part")
        max_bytes = self.max_size * 1024 * 1024
        try:
            async with (
                timeout(self.cfg.network.download_timeout or None),
                self.client.stream("GET", url, headers=headers) as response,
            ):
                response.raise_for_status()
                content_length = None
                # Content-Length describes encoded bytes, while the file is decoded.
                if (
                    response.headers.get("Content-Encoding", "identity").lower()
                    == "identity"
                ):
                    length = response.headers.get("Content-Length", "")
                    if length.isascii() and length.isdecimal():
                        content_length = int(length)
                if content_length == 0:
                    raise ZeroSizeException
                if content_length is not None and content_length > max_bytes:
                    raise SizeLimitException

                downloaded = 0
                with self.get_progress_bar(file_path.name, content_length) as bar:
                    async with aiofiles.open(partial_path, "wb") as file:
                        async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                            downloaded += len(chunk)
                            if downloaded > max_bytes:
                                raise SizeLimitException
                            await file.write(chunk)
                            bar.update(len(chunk))

                if downloaded == 0:
                    raise ZeroSizeException
                if content_length is not None and downloaded != content_length:
                    raise httpx.RemoteProtocolError(
                        f"Incomplete HTTP response: {downloaded}/{content_length} bytes",
                        request=response.request,
                    )
            partial_path.replace(file_path)
        finally:
            try:
                await to_thread(partial_path.unlink, missing_ok=True)
            except OSError as exc:
                logger.warning(f"Failed to remove {partial_path}: {exc}")
