"""Provide the downloaders available to parsers."""

from .aiohttp import AiohttpDownloader
from .base import BaseDownloader
from .curl_cffi import CurlCffiDownloader
from .httpx import HttpxDownloader
from .ytdlp import YtDlpDownloader

__all__ = [
    "AiohttpDownloader",
    "BaseDownloader",
    "CurlCffiDownloader",
    "HttpxDownloader",
    "YtDlpDownloader",
]
