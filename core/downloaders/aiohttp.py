"""Download media over HTTP using aiohttp."""

from asyncio import to_thread
from pathlib import Path
from uuid import uuid4

import aiofiles
from aiohttp import ClientError, ClientSession, ClientTimeout

from astrbot.api import logger

from ..config import PluginConfig
from ..exception import SizeLimitException, ZeroSizeException
from .http_media import HttpMediaDownloader


class AiohttpDownloader(HttpMediaDownloader):
    """Stream media files using a reusable aiohttp session."""

    _retryable_errors = (*HttpMediaDownloader._retryable_errors, ClientError)

    def __init__(
        self,
        config: PluginConfig,
        *,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> None:
        super().__init__(config, headers=headers, proxy=proxy)
        self._client: ClientSession | None = None

    @property
    def client(self) -> ClientSession:
        """Return the HTTP session, creating it on first access."""
        if self._client is None:
            self._client = ClientSession(
                proxy=self.proxy,
                timeout=ClientTimeout(total=self.cfg.network.download_timeout),
            )
        return self._client

    async def close(self) -> None:
        """Close the session if a download opened it."""
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def _stream_once(
        self, url: str, file_path: Path, headers: dict[str, str]
    ) -> None:
        partial_path = file_path.with_name(f".{uuid4().hex}.part")
        try:
            async with self.client.get(
                url, headers=headers, allow_redirects=True
            ) as response:
                response.raise_for_status()
                content_length = response.content_length
                max_bytes = self.max_size * 1024 * 1024
                if content_length == 0:
                    raise ZeroSizeException
                if content_length and content_length > max_bytes:
                    raise SizeLimitException

                downloaded = 0
                with self.get_progress_bar(file_path.name, content_length) as bar:
                    async with aiofiles.open(partial_path, "wb") as file:
                        async for chunk in response.content.iter_chunked(1024 * 1024):
                            downloaded += len(chunk)
                            if downloaded > max_bytes:
                                raise SizeLimitException
                            await file.write(chunk)
                            bar.update(len(chunk))

                if downloaded == 0:
                    raise ZeroSizeException
                if content_length and downloaded < content_length:
                    raise ClientError(
                        f"HTTP payload incomplete {downloaded}/{content_length}"
                    )
            partial_path.replace(file_path)
        finally:
            try:
                await to_thread(partial_path.unlink, missing_ok=True)
            except OSError as exc:
                logger.warning(f"Failed to remove {partial_path}: {exc}")
