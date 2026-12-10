"""Provide the downloaders available to parsers."""

from .aiohttp import AiohttpDownloader
from .curl_cffi import CurlCffiDownloader
from .httpx import HttpxDownloader
from .metube import MetubeDownloader
from .ytdlp import YtDlpDownloader

__all__ = [
    "AiohttpDownloader",
    "CurlCffiDownloader",
    "HttpxDownloader",
    "MetubeDownloader",
    "YtDlpDownloader",
]
