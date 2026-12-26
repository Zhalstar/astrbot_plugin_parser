"""Format numbered search candidates for chat."""

import asyncio
import math
from bisect import bisect_left
from collections.abc import Mapping
from pathlib import Path

import blitz_py

from astrbot.api import logger

from ..config import PluginConfig
from ..models import MediaSource, Post
from ..utils.counts import format_compact_count
from ..utils.time import format_duration
from .images import read_image
from .theme import load_fallback_font, load_theme


class SearchCandidateRenderer:
    """Render search results in their original, numbered selection order."""

    MAX_THUMBNAIL_DIMENSION = 1024

    def __init__(self, config: PluginConfig) -> None:
        self.cfg = config
        self._font: bytes | None = None
        self._fallback_font: bytes | None = None

    async def render(
        self,
        candidates: Mapping[int, Post],
        *,
        thumbnails: Mapping[MediaSource, Path],
        keyword: str | None = None,
    ) -> bytes:
        """Render numbered candidates from display fields and local thumbnails.

        Args:
            candidates: Candidate posts keyed by their displayed number.
            thumbnails: Local files by cover or author avatar source.
            keyword: Search term to display in the card header.

        Returns:
            A JPEG containing the numbered candidates.

        Raises:
            ValueError: There are no candidates to render.
        """
        if not candidates:
            raise ValueError("Search results are empty")

        return await asyncio.to_thread(
            self._render_image, candidates, thumbnails, keyword
        )

    @staticmethod
    def render_text(candidates: Mapping[int, Post], *, page: int | None = None) -> str:
        """Format a numbered list when the candidate image cannot be sent.

        Args:
            candidates: Candidate posts keyed by their displayed number.
            page: Page number to show above a paginated chat card.

        Returns:
            The numbered list as plain text.
        """
        lines = ["搜索结果"]
        if page is not None:
            lines = [f"搜索结果 · 第 {page} 页", "回复序号选择，发送「页2」等翻页"]
        for number, candidate in candidates.items():
            counts = (
                f"{format_compact_count(count) or f'{count:,}'} {unit}"
                for count, unit in (
                    (candidate.view_count, "次播放"),
                    (candidate.like_count, "个赞"),
                )
                if count is not None and count > 0
            )
            details = " · ".join(
                part
                for part in (
                    candidate.author.name if candidate.author else "",
                    candidate.summary,
                    format_duration(candidate.duration),
                    *counts,
                )
                if part
            )
            line = f"{number}. {candidate.title}"
            lines.append(f"{line}\n   {details}" if details else line)
        return "\n".join(lines)

    def _render_image(
        self,
        candidates: Mapping[int, Post],
        thumbnails: Mapping[MediaSource, Path],
        keyword: str | None = None,
    ) -> bytes:
        template, css = load_theme(self.cfg.resource_dir, "search")
        if self._font is None:
            self._font = self.cfg.font_path.read_bytes()
            self._fallback_font = load_fallback_font(self.cfg.font_path)
        resources: dict[str, bytes] = {}
        header = None
        if keyword is not None:
            platform = next(iter(candidates.values())).platform
            logo = "platform-logo.png"
            try:
                path = self.cfg.logo_dir / f"{platform.name}.png"
                resources[logo] = read_image(path, (96, 96)).data
            except (OSError, ValueError):
                logo = None
            astrbot_logo = None
            if self.cfg.astrbot_logo_path is not None:
                try:
                    resources["astrbot-logo.svg"] = (
                        self.cfg.astrbot_logo_path.read_bytes()
                    )
                    astrbot_logo = "astrbot-logo.svg"
                except OSError:
                    logger.debug("Could not read the AstrBot logo")
            header = {
                "keyword": keyword,
                "platform": platform.display_name,
                "logo": logo,
                "astrbot_logo": astrbot_logo,
            }
        cards = []
        previews: dict[int, str] = {}
        for number, candidate in candidates.items():
            author = candidate.author
            title = candidate.title.strip()
            summary = candidate.summary.strip()
            cover_summary = summary if summary != title else ""
            if candidate.cover is None and (preview := cover_summary or title):
                previews[number] = preview
            images = {}
            for kind, source, size in (
                (
                    "cover",
                    candidate.cover.source if candidate.cover else None,
                    self.MAX_THUMBNAIL_DIMENSION,
                ),
                ("avatar", author.avatar if author and author.name else None, 64),
            ):
                if source is None or (path := thumbnails.get(source)) is None:
                    continue
                try:
                    image = read_image(path, (size, size))
                    key = f"{kind}-{number}.png"
                    resources[key] = image.data
                    images[kind] = key
                except (OSError, ValueError) as exc:
                    logger.debug(f"Failed to decode search {kind}: {exc}")
            stats = {}
            for field, count in (
                ("plays", candidate.view_count),
                ("likes", candidate.like_count),
            ):
                if count is None or count <= 0:
                    stats[field] = ""
                elif compact := format_compact_count(count):
                    stats[field] = compact
                elif count >= 1000:
                    stats[field] = f"{count / 1000:.1f}k"
                else:
                    stats[field] = str(count)
            cards.append(
                {
                    "number": number,
                    "title": candidate.title,
                    "subtitle": candidate.summary,
                    "author": author.name if author else "",
                    "preview_is_title": not cover_summary,
                    **images,
                    **stats,
                    "duration": format_duration(candidate.duration),
                }
            )
        text_only = not any(
            candidate.cover is not None for candidate in candidates.values()
        )
        context = {
            "cards": cards,
            "text_only": text_only,
            "previews": previews,
            "header": header,
        }
        document = template.render(context)
        fonts = [self._font]
        if self._fallback_font:
            fonts.append(self._fallback_font)
        options = {
            "fonts": fonts,
            "default_font_family": "HYSongYunLangHeiW",
            "resources": resources,
            "css": css,
        }
        # The results size to their contents, independently of the measuring viewport.
        layout = blitz_py.Template(document, width=1, height=1, **options)
        _, _, grid_width, grid_height = layout.get_box("search-grid")
        if previews and not text_only and self._fit_cover_previews(layout, previews):
            document = template.render(context)
        del layout
        width = math.ceil(grid_width)
        height = math.ceil(grid_height)
        return blitz_py.render_jpeg(
            document,
            width=width,
            height=height,
            scale=min(
                1, 16384 / max(width, height), math.sqrt(64_000_000 / (width * height))
            ),
            quality=78,
            **options,
        )

    @staticmethod
    def _fit_cover_previews(
        layout: blitz_py.Template, previews: dict[int, str]
    ) -> bool:
        # Blitz lays out the full text so the clipped region must be measured separately.
        boxes = layout.boxes()
        shortened = False
        for number, text in previews.items():
            text_id = f"cover-preview-text-{number}"
            frame = boxes.get(f"cover-preview-{number}")
            text_box = boxes.get(text_id)
            if frame is None or text_box is None or text_box[3] <= frame[3]:
                continue

            def overflows(length: int) -> bool:
                layout.set_text(text_id, text[:length].rstrip() + "…")
                return layout.get_box(text_id)[3] > frame[3]

            limit = max(0, bisect_left(range(len(text)), True, key=overflows) - 1)
            previews[number] = text[:limit].rstrip() + "…"
            shortened = True
        return shortened
