"""Define media sources and the results of loading them."""

import re
from asyncio import Lock, to_thread
from collections.abc import Awaitable, Callable, Generator
from dataclasses import InitVar, dataclass, field
from pathlib import Path
from stat import S_ISREG
from typing import Any

from ..utils.media_files import detect_file_suffix


@dataclass(slots=True, eq=False)
class MediaSource:
    """保存媒体直链，并按需获取本地文件

    Args:
        load: 按需加载媒体并返回本地路径的异步函数
        url: 已知的媒体直链，未知时为空
        filename: 建议的下载文件名，未知时为空
        path: 已有的本地文件路径

    Raises:
        ValueError: 未提供本地路径和加载函数
    """

    load: InitVar[Callable[[], Awaitable[Path]] | None] = None
    url: str = field(default="", kw_only=True)
    """媒体直链，未知时为空"""
    filename: str = field(default="", kw_only=True)
    """建议的下载文件名，未知时为空"""
    path: Path | None = field(default=None, kw_only=True)
    """本地文件路径，未知时为 None"""
    size_bytes: int | None = field(default=None, init=False)
    """本地文件的字节数，尚未获取时为 None"""
    format: str | None = field(default=None, init=False)
    """本地文件的格式，小写且不带点，未知时为 None"""

    _load: Callable[[], Awaitable[Path]] | None = field(init=False, repr=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)
    _file_signature: tuple[int, ...] | None = field(
        default=None, init=False, repr=False
    )

    def __post_init__(self, load: Callable[[], Awaitable[Path]] | None) -> None:
        if self.path is None and load is None:
            raise ValueError("A media source requires a local path or a loader")
        self._load = load
        self.filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.filename).strip(" .")

    def __await__(self) -> Generator[Any, None, Path]:
        return self.get_path().__await__()

    def __deepcopy__(self, memo: dict[int, object]) -> "MediaSource":
        """Preserve the shared loader and its download state in result snapshots.

        Args:
            memo: Objects already visited by the copy operation.

        Returns:
            The same runtime media source.
        """
        memo[id(self)] = self
        return self

    @staticmethod
    def from_path(path: Path, *, filename: str = "") -> "MediaSource":
        """Create a media source for an existing local file.

        Args:
            path: Local media file.
            filename: Optional suggested download filename.

        Returns:
            The source for the local file.
        """
        return MediaSource(path=path, filename=filename)

    @staticmethod
    def from_url(
        url: str, load: Callable[[], Awaitable[Path]], *, filename: str = ""
    ) -> "MediaSource":
        """从已知的媒体直链创建媒体来源

        Args:
            url: 媒体直链
            load: 按需加载媒体并返回本地路径的异步函数
            filename: 建议的下载文件名，未知时为空

        Returns:
            可按需加载的媒体来源
        """
        return MediaSource(load, url=url, filename=filename)

    @property
    def download_filename(self) -> str | None:
        """结合本地文件得到对外提供的文件名"""
        if not self.filename:
            return self.path.name if self.path is not None else None
        name = Path(self.filename)
        suffix = f".{self.format}" if self.format is not None else ""
        if suffix:
            name = name.with_suffix(suffix)
        elif not name.suffix and self.path is not None:
            name = name.with_suffix(self.path.suffix)
        return name.name

    async def get_path(self) -> Path:
        """Load the media and cache metadata for the current local file.

        Returns:
            The path to the local media file.

        Raises:
            OSError: The media file could not be accessed.
        """
        async with self._lock:
            path = self.path
            try:
                info = path.stat() if path is not None else None
            except FileNotFoundError:
                self._file_signature = None
                self.size_bytes = None
                self.format = None
                if self._load is None:
                    raise
                path = self.path = None
                info = None
            if path is None:
                assert self._load is not None
                path = await self._load()
                info = path.stat()
            assert info is not None
            if not S_ISREG(info.st_mode):
                raise FileNotFoundError(path)
            signature = (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )
            if path != self.path or signature != self._file_signature:
                suffix = await to_thread(detect_file_suffix, path)
                if suffix == ".mp4" and path.suffix.lower() == ".m4a":
                    suffix = ".m4a"
                self.format = suffix.removeprefix(".").lower() if suffix else None
                self.size_bytes = info.st_size
                self._file_signature = signature
            self.path = path
            return path

    def __repr__(self) -> str:
        if self.path is not None:
            return f"path={self.path.name}"
        return "on-demand media"


@dataclass(frozen=True, slots=True)
class MediaUpdate:
    """Report the outcome of loading a source from a parse result."""

    source: MediaSource
    path: Path | None = None
    error: Exception | None = None
    size_bytes: int | None = None
    format: str | None = None
