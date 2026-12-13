"""Prepare static images for chat without modifying downloaded files."""

from bisect import bisect_right
from math import ceil
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps

PAGE_HEIGHT = 16_000
WEBP_LIMIT = 16_383


def _photo_ends(image: Image.Image) -> list[int]:
    ends = []
    top = 0
    for count in range(ceil(image.height / PAGE_HEIGHT), 1, -1):
        target = top + (image.height - top) // count
        low = max(target - 512, image.height - (count - 1) * PAGE_HEIGHT)
        high = min(target + 512, top + PAGE_HEIGHT)
        for y in sorted(range(low, high + 1), key=lambda y: abs(y - target)):
            with image.crop((0, y - 1, image.width, y + 1)) as strip:
                if strip.getcolors(1):
                    target = y
                    break
        ends.append(target)
        top = target
    return [*ends, image.height]


def _card_ends(height: int, breaks: dict[int, int]) -> list[int]:
    # Illustration edges are explicit. Only oversized spans need extra cuts.
    points = [0]
    for end in sorted({y for y in breaks if 0 < y < height}) + [height]:
        start = points[-1]
        count = ceil((end - start) / PAGE_HEIGHT)
        points.extend(start + (end - start) * i // count for i in range(1, count))
        points.append(end)

    # The furthest reachable boundary gives the minimum remaining page count.
    remaining = [0] * len(points)
    for i in range(len(points) - 2, -1, -1):
        last = bisect_right(points, points[i] + PAGE_HEIGHT) - 1
        remaining[i] = 1 + remaining[last]

    ends = []
    top = 0
    for count in range(remaining[0], 1, -1):
        target = top + (height - top) // count
        first = bisect_right(points, top)
        stop = bisect_right(points, top + PAGE_HEIGHT)
        candidates = (
            points[i] for i in range(first, stop) if remaining[i] == count - 1
        )
        # Prefer nearby gutters over paragraph, line, then image edges.
        top = min(candidates, key=lambda y: abs(y - target) + 128 * breaks.get(y, 3))
        ends.append(top)
    return [*ends, height]


def save_pages(
    image: Image.Image,
    directory: Path,
    split: bool,
    original: Path | None = None,
    *,
    breaks: dict[int, int] | None = None,
) -> list[Path]:
    """Encode pages in reading order; keep originals when compression loses."""
    paginate = split and image.height > PAGE_HEIGHT
    oversized = image.width > WEBP_LIMIT or (not paginate and image.height > WEBP_LIMIT)
    if oversized and original is not None and not paginate:
        return [original]
    # A single oversized card cannot be represented by WebP with splitting off.
    extension = ".png" if oversized else ".webp"
    pages = []
    top = 0
    try:
        ends = [image.height]
        if paginate:
            ends = (
                _photo_ends(image)
                if breaks is None
                else _card_ends(image.height, breaks)
            )
        for end in ends:
            path = directory / f"parser_{uuid4().hex}{extension}"
            pages.append(path)
            page = image.crop((0, top, image.width, end)) if paginate else image
            try:
                if oversized:
                    page.save(path, format="PNG")
                else:
                    page.save(path, format="WEBP", quality=85, method=4)
            finally:
                if paginate:
                    page.close()
            top = end
        if original is not None and not paginate:
            if pages[0].stat().st_size >= original.stat().st_size:
                pages[0].unlink()
                return [original]
        return pages
    except Exception:
        for path in pages:
            path.unlink(missing_ok=True)
        raise


def prepare_image(path: Path, directory: Path, split: bool) -> list[Path]:
    """Leave animations intact and orient static photos before slicing."""
    with Image.open(path) as image:
        if getattr(image, "is_animated", False) or getattr(image, "n_frames", 1) > 1:
            return [path]
        ImageOps.exif_transpose(image, in_place=True)
        return save_pages(image, directory, split, path)
