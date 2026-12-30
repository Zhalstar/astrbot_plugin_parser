"""Pure-Python Wallpaper Engine PKG/TEX unpacker and project classifier."""

from __future__ import annotations

import json
import shutil
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from PIL import Image

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
VIDEO_SUFFIXES = frozenset({".mp4", ".webm", ".mov", ".mkv"})
AUDIO_SUFFIXES = frozenset({".mp3", ".ogg", ".wav", ".flac", ".m4a"})

# Wallpaper Engine TexFormat enum values (matches RePKG)
TEX_RGBA8888 = 0
TEX_DXT5 = 4
TEX_DXT3 = 6
TEX_DXT1 = 7
TEX_RG88 = 8
TEX_R8 = 9

# FreeImageFormat subset for embedded passthrough files
FREE_IMAGE_EXT: dict[int, str] = {
    0: ".bmp",
    1: ".ico",
    2: ".jpg",
    13: ".png",
    17: ".tga",
    18: ".tif",
    20: ".psd",
    24: ".dds",
    25: ".gif",
    35: ".mp4",
}

MAX_PKG_ENTRIES = 2000
MAX_STRING_LEN = 512
MAX_TEXTURE_DIM = 8192
MAX_EXTRACTED_IMAGES = 12
MIN_SCENE_IMAGE_SIDE = 256
MAX_UNPACK_BYTES = 256 * 1024 * 1024
INTERNAL_DIRS = frozenset({"_unpacked", "_extracted"})
EXTRACT_MANIFEST = ".manifest.json"


class UnpackError(ValueError):
    """Raised when a Wallpaper Engine PKG or TEX file is invalid or unsafe."""


@dataclass(slots=True)
class PkgEntry:
    path: str
    offset: int
    length: int


@dataclass(slots=True)
class ExtractedAssets:
    wallpaper_type: str = "unknown"
    title: str = ""
    project_file: str = ""
    preview: Path | None = None
    videos: list[Path] = field(default_factory=list)
    images: list[Path] = field(default_factory=list)
    audios: list[Path] = field(default_factory=list)
    skipped_images: int = 0


def _read_i32(stream: BinaryIO) -> int:
    raw = stream.read(4)
    if len(raw) != 4:
        raise UnpackError("Unexpected EOF reading int32")
    return struct.unpack("<i", raw)[0]


def _read_u32(stream: BinaryIO) -> int:
    raw = stream.read(4)
    if len(raw) != 4:
        raise UnpackError("Unexpected EOF reading uint32")
    return struct.unpack("<I", raw)[0]


def _read_i32_str(stream: BinaryIO, max_len: int = MAX_STRING_LEN) -> str:
    length = _read_i32(stream)
    if length < 0 or length > max_len:
        raise UnpackError(f"Invalid string length: {length}")
    raw = stream.read(length)
    if len(raw) != length:
        raise UnpackError("Unexpected EOF reading string")
    return raw.decode("utf-8", errors="replace")


def _read_nstring(stream: BinaryIO, max_len: int = MAX_STRING_LEN) -> str:
    out = bytearray()
    while len(out) < max_len:
        ch = stream.read(1)
        if not ch:
            raise UnpackError("Unexpected EOF reading null-terminated string")
        if ch == b"\x00":
            return out.decode("utf-8", errors="replace")
        out.extend(ch)
    raise UnpackError("Null-terminated string exceeds maximum length")


def read_pkg_entries(stream: BinaryIO) -> tuple[str, list[PkgEntry], int]:
    """Read PKGV archive header and return (magic, entries, data_start)."""
    magic = _read_i32_str(stream, max_len=32)
    if not magic.startswith("PKGV"):
        raise UnpackError(f"Unsupported PKG magic: {magic!r}")
    count = _read_i32(stream)
    if count < 0 or count > MAX_PKG_ENTRIES:
        raise UnpackError(f"Invalid PKG entry count: {count}")
    entries: list[PkgEntry] = []
    for _ in range(count):
        rel = _read_i32_str(stream, max_len=255)
        offset = _read_i32(stream)
        length = _read_i32(stream)
        if offset < 0 or length < 0:
            raise UnpackError(f"Negative offset/length for entry {rel!r}")
        entries.append(PkgEntry(path=rel, offset=offset, length=length))
    data_start = stream.tell()
    return magic, entries, data_start


def _is_safe_relative_path(raw: str) -> PurePosixPath | None:
    normalized = raw.replace("\\", "/").lstrip("/")
    if not normalized:
        return None
    parts = PurePosixPath(normalized).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        return None
    return PurePosixPath(*parts)


def unpack_pkg(pkg_path: Path, out_dir: Path, *, max_bytes: int = MAX_UNPACK_BYTES) -> list[Path]:
    """Safely unpack a Wallpaper Engine PKG file into out_dir."""
    extracted: list[Path] = []
    total = 0
    out_dir.mkdir(parents=True, exist_ok=True)
    with pkg_path.open("rb") as fh:
        _, entries, data_start = read_pkg_entries(fh)
        fh.seek(0, 2)
        file_size = fh.tell()
        for entry in entries:
            safe = _is_safe_relative_path(entry.path)
            if safe is None:
                continue
            start = data_start + entry.offset
            end = start + entry.length
            if end > file_size:
                raise UnpackError(f"PKG entry exceeds archive bounds: {entry.path!r}")
            total += entry.length
            if total > max_bytes:
                raise UnpackError("PKG unpacked size exceeds safety limit")
            target = out_dir.joinpath(*safe.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            fh.seek(start)
            target.write_bytes(fh.read(entry.length))
            extracted.append(target)
    return extracted


def _decode_rgb565(color: int) -> tuple[int, int, int]:
    r = ((color >> 11) & 0x1F) * 255 // 31
    g = ((color >> 5) & 0x3F) * 255 // 63
    b = (color & 0x1F) * 255 // 31
    return r, g, b


def _decode_dxt_blocks(width: int, height: int, data: bytes, fmt: int) -> bytes:
    """Decode DXT1/DXT3/DXT5 compressed blocks into RGBA8888 bytes."""
    bw = (width + 3) // 4
    bh = (height + 3) // 4
    block_size = 8 if fmt == TEX_DXT1 else 16
    needed = bw * bh * block_size
    if len(data) < needed:
        raise UnpackError(f"DXT buffer too short: {len(data)} < {needed}")

    out = bytearray(width * height * 4)
    pos = 0
    for by in range(bh):
        for bx in range(bw):
            alphas = [255] * 16
            if fmt == TEX_DXT3:
                for i in range(8):
                    byte = data[pos + i]
                    alphas[i * 2] = (byte & 0x0F) * 17
                    alphas[i * 2 + 1] = ((byte >> 4) & 0x0F) * 17
                color_pos = pos + 8
            elif fmt == TEX_DXT5:
                a0 = data[pos]
                a1 = data[pos + 1]
                bits = int.from_bytes(data[pos + 2 : pos + 8], "little")
                if a0 > a1:
                    lut = [
                        a0,
                        a1,
                        (6 * a0 + a1) // 7,
                        (5 * a0 + 2 * a1) // 7,
                        (4 * a0 + 3 * a1) // 7,
                        (3 * a0 + 4 * a1) // 7,
                        (2 * a0 + 5 * a1) // 7,
                        (a0 + 6 * a1) // 7,
                    ]
                else:
                    lut = [
                        a0,
                        a1,
                        (4 * a0 + a1) // 5,
                        (3 * a0 + 2 * a1) // 5,
                        (2 * a0 + 3 * a1) // 5,
                        (a0 + 4 * a1) // 5,
                        0,
                        255,
                    ]
                for i in range(16):
                    alphas[i] = lut[(bits >> (3 * i)) & 0x07]
                color_pos = pos + 8
            else:
                color_pos = pos

            c0_raw, c1_raw, indices = struct.unpack_from("<HHI", data, color_pos)
            c0 = _decode_rgb565(c0_raw)
            c1 = _decode_rgb565(c1_raw)
            if fmt == TEX_DXT1 and c0_raw <= c1_raw:
                palette = [
                    (*c0, 255),
                    (*c1, 255),
                    ((c0[0] + c1[0]) // 2, (c0[1] + c1[1]) // 2, (c0[2] + c1[2]) // 2, 255),
                    (0, 0, 0, 0),
                ]
            else:
                palette = [
                    (*c0, 255),
                    (*c1, 255),
                    (
                        (2 * c0[0] + c1[0]) // 3,
                        (2 * c0[1] + c1[1]) // 3,
                        (2 * c0[2] + c1[2]) // 3,
                        255,
                    ),
                    (
                        (c0[0] + 2 * c1[0]) // 3,
                        (c0[1] + 2 * c1[1]) // 3,
                        (c0[2] + 2 * c1[2]) // 3,
                        255,
                    ),
                ]

            for py in range(4):
                y = by * 4 + py
                if y >= height:
                    continue
                for px in range(4):
                    x = bx * 4 + px
                    if x >= width:
                        continue
                    idx = py * 4 + px
                    ci = (indices >> (2 * idx)) & 0x03
                    r, g, b, a = palette[ci]
                    if fmt != TEX_DXT1:
                        a = alphas[idx]
                    off = (y * width + x) * 4
                    out[off] = r
                    out[off + 1] = g
                    out[off + 2] = b
                    out[off + 3] = a
            pos += block_size
    return bytes(out)


def _decompress_lz4_block(data: bytes, expected_size: int) -> bytes:
    if expected_size < 0 or expected_size > MAX_UNPACK_BYTES:
        raise UnpackError(f"Invalid LZ4 output size: {expected_size}")
    try:
        import lz4.block  # type: ignore[import-not-found]
    except ImportError as exc:
        raise UnpackError("LZ4 compressed .tex requires the 'lz4' package") from exc
    return lz4.block.decompress(data, uncompressed_size=expected_size)


def decode_tex(data: bytes) -> tuple[bytes, str, int, int]:
    """Decode a Wallpaper Engine .tex file into (file_bytes, suffix, width, height)."""
    stream = BytesIO(data)
    magic1 = _read_nstring(stream, 16)
    if magic1 != "TEXV0005":
        raise UnpackError(f"Unsupported TEX magic1: {magic1!r}")
    magic2 = _read_nstring(stream, 16)
    if magic2 != "TEXI0001":
        raise UnpackError(f"Unsupported TEX magic2: {magic2!r}")

    tex_format = _read_i32(stream)
    _flags = _read_i32(stream)
    tex_w = _read_i32(stream)
    tex_h = _read_i32(stream)
    img_w = _read_i32(stream)
    img_h = _read_i32(stream)
    _unk0 = _read_u32(stream)

    if tex_w <= 0 or tex_h <= 0 or tex_w > MAX_TEXTURE_DIM or tex_h > MAX_TEXTURE_DIM:
        raise UnpackError(f"Invalid texture dimensions: {tex_w}x{tex_h}")

    container_magic = _read_nstring(stream, 16)
    image_count = _read_i32(stream)
    if image_count <= 0 or image_count > 64:
        raise UnpackError(f"Invalid image count in TEX: {image_count}")

    free_fmt = -1
    if container_magic in ("TEXB0001", "TEXB0002"):
        version = int(container_magic[4:])
    elif container_magic == "TEXB0003":
        version = 3
        free_fmt = _read_i32(stream)
    elif container_magic == "TEXB0004":
        version = 4
        free_fmt = _read_i32(stream)
        is_mp4 = _read_i32(stream) == 1
        if free_fmt == -1 and is_mp4:
            free_fmt = 35
        elif free_fmt != 35:
            version = 3
    else:
        raise UnpackError(f"Unsupported TEX container magic: {container_magic!r}")

    mipmap_count = _read_i32(stream)
    if mipmap_count <= 0 or mipmap_count > 32:
        raise UnpackError(f"Invalid mipmap count: {mipmap_count}")

    if version == 4:
        _p1 = _read_i32(stream)
        _p2 = _read_i32(stream)
        _cond = _read_nstring(stream, 2048)
        _p3 = _read_i32(stream)

    mip_w = _read_i32(stream)
    mip_h = _read_i32(stream)
    is_lz4 = False
    decomp_size = 0
    if version >= 2:
        is_lz4 = _read_i32(stream) == 1
        decomp_size = _read_i32(stream)
    byte_count = _read_i32(stream)
    if byte_count < 0 or byte_count > len(data):
        raise UnpackError(f"Invalid mipmap byte count: {byte_count}")
    mip_bytes = stream.read(byte_count)
    if len(mip_bytes) != byte_count:
        raise UnpackError("Truncated mipmap bytes")
    if is_lz4:
        mip_bytes = _decompress_lz4_block(mip_bytes, decomp_size)

    # Embedded standard image or MP4
    if free_fmt in FREE_IMAGE_EXT:
        ext = FREE_IMAGE_EXT[free_fmt]
        if ext in (".png", ".jpg", ".gif", ".bmp", ".mp4"):
            return mip_bytes, ext, img_w or mip_w, img_h or mip_h
        # Convert uncommon formats (TGA/TIFF/etc.) to PNG via Pillow
        with Image.open(BytesIO(mip_bytes)) as img:
            out = BytesIO()
            img.save(out, format="PNG")
            return out.getvalue(), ".png", img.width, img.height

    # Raw/compressed pixel formats
    w = mip_w or tex_w
    h = mip_h or tex_h
    if tex_format == TEX_RGBA8888:
        img = Image.frombytes("RGBA", (w, h), mip_bytes)
    elif tex_format == TEX_RG88:
        img = Image.frombytes("LA", (w, h), mip_bytes).convert("RGBA")
    elif tex_format == TEX_R8:
        img = Image.frombytes("L", (w, h), mip_bytes).convert("RGB")
    elif tex_format in (TEX_DXT1, TEX_DXT3, TEX_DXT5):
        rgba = _decode_dxt_blocks(w, h, mip_bytes, tex_format)
        img = Image.frombytes("RGBA", (w, h), rgba)
    else:
        raise UnpackError(f"Unsupported TEX pixel format: {tex_format}")

    if 0 < img_w < img.width and 0 < img_h < img.height:
        img = img.crop((0, 0, img_w, img_h))
    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue(), ".png", img.width, img.height


def _is_helper_texture(path: Path) -> bool:
    name = path.stem.lower()
    parts = {p.lower() for p in path.parts}
    noisy_dirs = {"effects", "particles", "shaders", "masks", "fonts"}
    if parts & noisy_dirs:
        return True
    noisy_tokens = ("_mask", "_depth", "_normal", "_flow", "_opacity", "particle", "noise")
    return any(tok in name for tok in noisy_tokens)


def _iter_source_files(root: Path) -> Iterator[Path]:
    """Yield source files in root while ignoring internal unpack/extract dirs and dotfiles."""
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in INTERNAL_DIRS or part.startswith(".") for part in rel_parts):
            continue
        yield path


def _load_cached_scene_manifest(
    item_dir: Path, out_img_dir: Path, *, max_images: int
) -> tuple[list[Path], list[Path], list[Path], int] | None:
    manifest_path = out_img_dir / EXTRACT_MANIFEST
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("max_images") != max_images:
        return None

    def _resolve_list(key: str) -> list[Path] | None:
        raw = data.get(key)
        if not isinstance(raw, list):
            return None
        resolved: list[Path] = []
        for entry in raw:
            if not isinstance(entry, str):
                return None
            safe = _is_safe_relative_path(entry)
            if safe is None:
                return None
            full = item_dir.joinpath(*safe.parts)
            if not full.is_file():
                return None
            resolved.append(full)
        return resolved

    videos = _resolve_list("videos")
    images = _resolve_list("images")
    audios = _resolve_list("audios")
    skipped = data.get("skipped_images", 0)
    if videos is None or images is None or audios is None or not isinstance(skipped, int):
        return None
    return videos, images, audios, skipped


def _save_cached_scene_manifest(
    item_dir: Path,
    out_img_dir: Path,
    *,
    max_images: int,
    videos: list[Path],
    images: list[Path],
    audios: list[Path],
    skipped_images: int,
) -> None:
    out_img_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "max_images": max_images,
        "videos": [p.relative_to(item_dir).as_posix() for p in videos],
        "images": [p.relative_to(item_dir).as_posix() for p in images],
        "audios": [p.relative_to(item_dir).as_posix() for p in audios],
        "skipped_images": skipped_images,
    }
    (out_img_dir / EXTRACT_MANIFEST).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def collect_wallpaper_assets(
    item_dir: Path, *, unpack_scene: bool = True, max_images: int = MAX_EXTRACTED_IMAGES
) -> ExtractedAssets:
    """Inspect a downloaded workshop item directory and extract usable media."""
    assets = ExtractedAssets()
    project_path = item_dir / "project.json"
    if project_path.is_file():
        try:
            project = json.loads(project_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            project = {}
        if isinstance(project, dict):
            assets.wallpaper_type = str(project.get("type") or "").strip().lower() or "unknown"
            assets.title = str(project.get("title") or "").strip()
            assets.project_file = str(project.get("file") or "").strip()
            preview_name = str(project.get("preview") or "").strip()
            if preview_name:
                safe = _is_safe_relative_path(preview_name)
                if safe is not None:
                    candidate = item_dir.joinpath(*safe.parts)
                    if candidate.is_file():
                        assets.preview = candidate

    if assets.preview is None:
        for name in ("preview.jpg", "preview.png", "preview.gif", "preview.jpeg"):
            candidate = item_dir / name
            if candidate.is_file():
                assets.preview = candidate
                break

    # Primary video file if project declares one
    if assets.project_file:
        safe = _is_safe_relative_path(assets.project_file)
        if safe is not None:
            declared = item_dir.joinpath(*safe.parts)
            if declared.is_file() and declared.suffix.lower() in VIDEO_SUFFIXES:
                assets.videos.append(declared)

    # Fallback scan for direct video and audio files (skip internal unpack/extract dirs)
    source_files = list(_iter_source_files(item_dir))
    if not assets.videos:
        for path in source_files:
            if path.suffix.lower() in VIDEO_SUFFIXES:
                assets.videos.append(path)

    for path in source_files:
        if path.suffix.lower() in AUDIO_SUFFIXES and path not in assets.audios:
            assets.audios.append(path)

    if not unpack_scene or assets.wallpaper_type == "video":
        return assets

    pkg_files = sorted(item_dir.glob("*.pkg"))
    if not pkg_files:
        return assets

    unpacked_dir = item_dir / "_unpacked"
    out_img_dir = item_dir / "_extracted"
    cached = _load_cached_scene_manifest(item_dir, out_img_dir, max_images=max_images)
    if cached is not None:
        c_videos, c_images, c_audios, c_skipped = cached
        for p in c_videos:
            if p not in assets.videos:
                assets.videos.append(p)
        for p in c_images:
            if p not in assets.images:
                assets.images.append(p)
        for p in c_audios:
            if p not in assets.audios:
                assets.audios.append(p)
        assets.skipped_images = c_skipped
        return assets

    # Clean previous partial/stale unpack artifacts before deterministic re-extraction.
    shutil.rmtree(unpacked_dir, ignore_errors=True)
    shutil.rmtree(out_img_dir, ignore_errors=True)

    scene_videos: list[Path] = []
    scene_images: list[Path] = []
    scene_audios: list[Path] = []
    tex_candidates: list[tuple[int, Path]] = []
    for pkg_path in pkg_files:
        try:
            files = unpack_pkg(pkg_path, unpacked_dir / pkg_path.stem)
        except (OSError, UnpackError):
            continue
        for file_path in files:
            suffix = file_path.suffix.lower()
            if suffix in AUDIO_SUFFIXES:
                if file_path not in assets.audios and file_path not in scene_audios:
                    scene_audios.append(file_path)
            elif suffix == ".tex":
                if _is_helper_texture(file_path):
                    continue
                try:
                    size = file_path.stat().st_size
                except OSError:
                    continue
                tex_candidates.append((size, file_path))
            elif suffix in IMAGE_SUFFIXES and not _is_helper_texture(file_path):
                if file_path not in scene_images:
                    scene_images.append(file_path)

    tex_candidates.sort(key=lambda item: -item[0])
    decoded_images: list[tuple[int, Path]] = []
    for _, tex_path in tex_candidates:
        if len(decoded_images) >= max_images * 2:
            assets.skipped_images += 1
            continue
        try:
            raw = tex_path.read_bytes()
            converted, suffix, width, height = decode_tex(raw)
        except (OSError, UnpackError):
            continue
        if suffix == ".mp4":
            out_img_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_img_dir / f"{tex_path.stem}.mp4"
            counter = 1
            while out_path.exists():
                out_path = out_img_dir / f"{tex_path.stem}_{counter}.mp4"
                counter += 1
            out_path.write_bytes(converted)
            scene_videos.append(out_path)
            continue
        if max(width, height) < MIN_SCENE_IMAGE_SIDE:
            continue
        out_img_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_img_dir / f"{tex_path.stem}{suffix}"
        counter = 1
        while out_path.exists():
            out_path = out_img_dir / f"{tex_path.stem}_{counter}{suffix}"
            counter += 1
        out_path.write_bytes(converted)
        decoded_images.append((width * height, out_path))

    decoded_images.sort(key=lambda item: -item[0])
    for _, img_path in decoded_images:
        if len(scene_images) < max_images:
            scene_images.append(img_path)
        else:
            assets.skipped_images += 1

    assets.videos.extend(p for p in scene_videos if p not in assets.videos)
    assets.images.extend(p for p in scene_images if p not in assets.images)
    assets.audios.extend(p for p in scene_audios if p not in assets.audios)
    _save_cached_scene_manifest(
        item_dir,
        out_img_dir,
        max_images=max_images,
        videos=scene_videos,
        images=scene_images,
        audios=scene_audios,
        skipped_images=assets.skipped_images,
    )
    return assets
