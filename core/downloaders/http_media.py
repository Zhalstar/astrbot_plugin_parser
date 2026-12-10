"""Provide cached media downloads shared by HTTP transports."""

from abc import ABC, abstractmethod
from asyncio import (
    CancelledError,
    Lock,
    create_subprocess_exec,
    ensure_future,
    gather,
    sleep,
)
from asyncio.subprocess import PIPE
from contextlib import suppress
from mimetypes import guess_extension, guess_type
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar
from urllib.parse import urlsplit
from uuid import uuid4
from weakref import WeakValueDictionary

from tqdm.asyncio import tqdm

from astrbot.api import logger
from astrbot.core.utils.media_utils import detect_image_mime_type

from ..config import PluginConfig
from ..constants import COMMON_HEADER
from ..exception import DownloadException, ZeroSizeException
from .common import defer_media, generate_file_name


async def _merge_av(*, v_path: Path, a_path: Path, output_path: Path) -> None:
    """Merge downloaded video and audio streams with FFmpeg.

    Args:
        v_path: Local file containing the video stream.
        a_path: Local file containing the audio stream.
        output_path: Destination for the merged file.

    Raises:
        RuntimeError: FFmpeg is unavailable or fails to merge the streams.
    """
    partial_path = output_path.with_name(f".{uuid4().hex}.part{output_path.suffix}")
    logger.info(f"Merging {v_path.name} and {a_path.name} to {output_path.name}")

    try:
        try:
            process = await create_subprocess_exec(
                "ffmpeg",
                "-y",
                "-i",
                str(v_path),
                "-i",
                str(a_path),
                "-c",
                "copy",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                str(partial_path),
                stdout=PIPE,
                stderr=PIPE,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("ffmpeg 未安装或无法找到可执行文件") from exc
        try:
            _, stderr = await process.communicate()
        except CancelledError:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()
            raise
        if process.returncode != 0:
            raise RuntimeError(
                f"ffmpeg 执行失败: {stderr.decode(errors='replace').strip()}"
            )
        partial_path.replace(output_path)
    finally:
        partial_path.unlink(missing_ok=True)

    size_mb = output_path.stat().st_size / 1024 / 1024
    logger.info(f"Merged {output_path.name}, size: {size_mb:.2f} MB")


class HttpMediaDownloader(ABC):
    """Cache and reuse media downloads across HTTP transports.

    Args:
        config: Plugin configuration for storage and limits.
        headers: Default media request headers, copied at construction.
        proxy: Proxy URL for the session, or None to connect directly.
    """

    _retryable_errors: ClassVar[tuple[type[Exception], ...]] = (
        TimeoutError,
        ZeroSizeException,
    )
    _image_cache_locks: ClassVar[WeakValueDictionary[Path, Lock]] = (
        WeakValueDictionary()
    )

    def __init__(
        self,
        config: PluginConfig,
        *,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> None:
        self.cfg = config
        self.max_size = self.cfg.rules.source_max_size
        self.default_headers = (COMMON_HEADER if headers is None else headers).copy()
        self.proxy = proxy or None

    @defer_media(direct_url=True)
    async def streamd(
        self,
        url: str,
        *,
        file_name: str | None = None,
        headers: dict[str, str] | None = None,
        backup_urls: tuple[str, ...] = (),
    ) -> Path:
        """Stream a file into the download cache.

        Args:
            url: Primary download URL.
            file_name: Cache filename, generated from the URL when omitted.
            headers: Headers to send with the request.
            backup_urls: Alternate URLs for the same file.

        Returns:
            Path to the complete cached download.
        """
        if not file_name:
            file_name = generate_file_name(url)
        file_path = self.cfg.temp_dir / file_name
        if file_path.exists():
            return file_path

        if headers is None:
            headers = self.default_headers
        candidates = (url, *backup_urls)
        retries = self.cfg.network.download_retry_times
        for attempt in range(retries + 1):
            for candidate in candidates:
                try:
                    await self._stream_once(candidate, file_path, headers)
                except self._retryable_errors as exc:
                    if not backup_urls:
                        if isinstance(exc, ZeroSizeException):
                            raise
                        if attempt == retries:
                            logger.exception(f"Media download failed: {file_path.name}")
                            raise DownloadException("媒体下载失败") from exc
                        continue
                    status = getattr(exc, "status", None) or getattr(
                        getattr(exc, "response", None), "status_code", None
                    )
                    reason = f"HTTP {status}" if status else type(exc).__name__
                    logger.warning(
                        f"Media mirror failed | host: {urlsplit(candidate).hostname}, error: {reason}"
                    )
                    continue
                if candidate != url:
                    logger.info(
                        f"Media downloaded from a backup mirror | host: {urlsplit(candidate).hostname}"
                    )
                return file_path
            if attempt < retries:
                await sleep(1 + attempt)
        raise DownloadException("媒体下载失败")

    @abstractmethod
    async def _stream_once(
        self, url: str, file_path: Path, headers: dict[str, str]
    ) -> None:
        """Download a complete response and publish it to the cache.

        Args:
            url: Direct HTTP(S) media URL.
            file_path: Cache path to publish on success.
            headers: Media request headers.
        """

    @staticmethod
    def get_progress_bar(desc: str, total: int | None = None) -> tqdm:
        """Create a progress bar for a media download.

        Args:
            desc: Display name for the download.
            total: Expected number of bytes, when known.

        Returns:
            The progress bar.
        """
        return tqdm(
            total=total,
            unit="B",
            unit_scale=True,
            unit_divisor=1024,
            dynamic_ncols=True,
            colour="green",
            desc=desc,
        )

    @defer_media(direct_url=True)
    async def download_video(
        self,
        url: str,
        *,
        video_name: str | None = None,
        headers: dict[str, str] | None = None,
        backup_urls: tuple[str, ...] = (),
    ) -> Path:
        if video_name is None:
            video_name = generate_file_name(url, ".mp4")
        return await self.streamd(
            url, file_name=video_name, headers=headers, backup_urls=backup_urls
        )

    @defer_media(direct_url=True)
    async def download_audio(
        self,
        url: str,
        *,
        audio_name: str | None = None,
        headers: dict[str, str] | None = None,
        backup_urls: tuple[str, ...] = (),
    ) -> Path:
        if audio_name is None:
            audio_name = generate_file_name(url, ".mp3")
        return await self.streamd(
            url, file_name=audio_name, headers=headers, backup_urls=backup_urls
        )

    @defer_media(direct_url=True)
    async def download_file(
        self,
        url: str,
        *,
        file_name: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> Path:
        if file_name is None:
            file_name = generate_file_name(url, ".zip")
        return await self.streamd(url, file_name=file_name, headers=headers)

    @defer_media(direct_url=True)
    async def download_img(
        self,
        url: str,
        *,
        img_name: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> Path:
        """Load an image and resolve generic URL suffixes from its file header.

        Args:
            url: Image URL.
            img_name: Explicit filename, if supplied by the caller.
            headers: Headers to send with the request.

        Returns:
            Path to the cached image.
        """
        if img_name is not None:
            return await self.streamd(url, file_name=img_name, headers=headers)

        file_name = generate_file_name(url, ".jpg")
        if guess_type(file_name)[0] not in (None, "application/octet-stream"):
            return await self.streamd(url, file_name=file_name, headers=headers)

        cache_path = self.cfg.temp_dir / file_name
        lock = self._image_cache_locks.get(cache_path)
        if lock is None:
            lock = self._image_cache_locks[cache_path] = Lock()
        async with lock:
            if not cache_path.is_file():
                for cached_path in cache_path.parent.glob(f"{cache_path.stem}.*"):
                    mime = guess_type(cached_path.name)[0]
                    if (
                        cached_path.stem == cache_path.stem
                        and mime
                        and mime.startswith("image/")
                        and mime
                        == detect_image_mime_type(cached_path, default_mime_type=None)
                    ):
                        return cached_path

            path = await self.streamd(url, file_name=file_name, headers=headers)
            mime = detect_image_mime_type(path, default_mime_type=None)
            if mime and (suffix := guess_extension(mime)):
                return path.replace(path.with_suffix(suffix))
            return path

    async def download_imgs_without_raise(
        self,
        urls: list[str],
        *,
        headers: dict[str, str] | None = None,
    ) -> list[Path]:
        paths_or_errs = await gather(
            *[self.download_img(url, headers=headers) for url in urls],
            return_exceptions=True,
        )
        return [p for p in paths_or_errs if isinstance(p, Path)]

    @defer_media()
    async def download_av_and_merge(
        self,
        v_url: str,
        a_url: str,
        *,
        output_path: Path,
        headers: dict[str, str] | None = None,
        video_backups: tuple[str, ...] = (),
        audio_backups: tuple[str, ...] = (),
    ) -> Path:
        """Download and merge separate video and audio streams.

        Args:
            v_url: Primary video URL.
            a_url: Primary audio URL.
            output_path: Destination for the merged media.
            headers: Request headers for both streams.
            video_backups: Alternate URLs for the video stream.
            audio_backups: Alternate URLs for the audio stream.

        Returns:
            Path to the merged media.
        """
        # Stage the tracks per merge so cleanup never removes another caller's input.
        with TemporaryDirectory(dir=self.cfg.temp_dir) as directory:
            staging_dir = Path(Path(directory).name)
            video_name = generate_file_name(v_url, ".mp4")
            audio_name = generate_file_name(a_url, ".mp3")
            video = ensure_future(
                self.download_video(
                    v_url,
                    video_name=str(staging_dir / f"video-{video_name}"),
                    headers=headers,
                    backup_urls=video_backups,
                )
            )
            audio = ensure_future(
                self.download_audio(
                    a_url,
                    audio_name=str(staging_dir / f"audio-{audio_name}"),
                    headers=headers,
                    backup_urls=audio_backups,
                )
            )
            try:
                v_path, a_path = await gather(video, audio)
            finally:
                for task in (video, audio):
                    if not task.done():
                        task.cancel()
                await gather(video, audio, return_exceptions=True)
            await _merge_av(v_path=v_path, a_path=a_path, output_path=output_path)
        return output_path
