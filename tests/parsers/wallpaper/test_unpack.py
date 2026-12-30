"""Offline tests for pure-Python Wallpaper Engine PKG/TEX unpacker."""

from __future__ import annotations

import json
import struct
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from data.plugins.astrbot_plugin_parser.core.parsers.wallpaper.unpack import (
    TEX_DXT1,
    TEX_RGBA8888,
    collect_wallpaper_assets,
    decode_tex,
    unpack_pkg,
)


def _i32_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<i", len(raw)) + raw


def build_pkg(files: dict[str, bytes], magic: str = "PKGV0018") -> bytes:
    header = bytearray()
    header.extend(_i32_str(magic))
    header.extend(struct.pack("<i", len(files)))
    blob = bytearray()
    for path, content in files.items():
        header.extend(_i32_str(path))
        header.extend(struct.pack("<ii", len(blob), len(content)))
        blob.extend(content)
    return bytes(header + blob)


def make_png_bytes(
    width: int = 320, height: int = 240, color=(20, 120, 220, 255)
) -> bytes:
    img = Image.new("RGBA", (width, height), color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_tex_embedded(
    payload: bytes,
    *,
    free_fmt: int = 13,
    width: int = 320,
    height: int = 240,
    container: str = "TEXB0003",
    compress_lz4: bool = False,
) -> bytes:
    out = bytearray()
    out.extend(b"TEXV0005\x00TEXI0001\x00")
    out.extend(struct.pack("<iiiiiiI", TEX_RGBA8888, 0, width, height, width, height, 0))
    out.extend(container.encode("ascii") + b"\x00")
    out.extend(struct.pack("<i", 1))  # image_count
    if container == "TEXB0003":
        out.extend(struct.pack("<i", free_fmt))
    elif container == "TEXB0004":
        out.extend(struct.pack("<ii", free_fmt, 1 if free_fmt == 35 else 0))
    out.extend(struct.pack("<i", 1))  # mipmap_count
    if container == "TEXB0004" and free_fmt == 35:
        out.extend(struct.pack("<ii", 1, 2) + b"{}\x00" + struct.pack("<i", 1))
    if compress_lz4:
        import lz4.block

        data = lz4.block.compress(payload, store_size=False)
    else:
        data = payload
    out.extend(struct.pack("<iiii", width, height, 1 if compress_lz4 else 0, len(payload)))
    out.extend(struct.pack("<i", len(data)) + data)
    return bytes(out)


def test_unpack_pkg_skips_path_traversal(tmp_path: Path):
    pkg = build_pkg(
        {
            "materials/bg.tex": b"data",
            "../evil.txt": b"nope",
            "sub/../../escape.txt": b"nope",
        }
    )
    pkg_path = tmp_path / "scene.pkg"
    pkg_path.write_bytes(pkg)
    out = tmp_path / "out"
    files = unpack_pkg(pkg_path, out)
    assert [p.relative_to(out).as_posix() for p in files] == ["materials/bg.tex"]
    assert not (tmp_path / "evil.txt").exists()


def test_decode_tex_embedded_png_lz4():
    pytest.importorskip("lz4.block")
    png = make_png_bytes(64, 64)
    tex = build_tex_embedded(png, free_fmt=13, width=64, height=64, compress_lz4=True)
    raw, suffix, w, h = decode_tex(tex)
    assert suffix == ".png"
    assert (w, h) == (64, 64)
    assert raw == png


def test_decode_tex_embedded_mp4_v4():
    mp4 = b"\x00\x00\x00\x18ftypmp42"
    out = bytearray()
    out.extend(b"TEXV0005\x00TEXI0001\x00")
    out.extend(struct.pack("<iiiiiiI", TEX_RGBA8888, 0, 128, 72, 128, 72, 0))
    out.extend(b"TEXB0004\x00")
    out.extend(struct.pack("<iiii", 1, -1, 1, 1))
    out.extend(struct.pack("<ii", 1, 2) + b"{}\x00" + struct.pack("<i", 1))
    out.extend(struct.pack("<iiii", 128, 72, 0, len(mp4)))
    out.extend(struct.pack("<i", len(mp4)) + mp4)
    raw, suffix, w, h = decode_tex(bytes(out))
    assert suffix == ".mp4"
    assert raw == mp4
    assert (w, h) == (128, 72)


def test_decode_tex_raw_rgba_and_dxt1():
    rgba = bytes([255, 0, 0, 255] * 16)
    tex = bytearray(b"TEXV0005\x00TEXI0001\x00")
    tex.extend(struct.pack("<iiiiiiI", TEX_RGBA8888, 0, 4, 4, 4, 4, 0))
    tex.extend(b"TEXB0001\x00" + struct.pack("<iiii", 1, 1, 4, 4))
    tex.extend(struct.pack("<i", len(rgba)) + rgba)
    out, suffix, w, h = decode_tex(bytes(tex))
    assert suffix == ".png" and (w, h) == (4, 4)
    assert Image.open(BytesIO(out)).getpixel((0, 0)) == (255, 0, 0, 255)

    # One 4x4 DXT1 block: solid bright red (RGB565 = 0xF800)
    dxt1_block = struct.pack("<HHI", 0xF800, 0x0000, 0)
    dxt = bytearray(b"TEXV0005\x00TEXI0001\x00")
    dxt.extend(struct.pack("<iiiiiiI", TEX_DXT1, 0, 4, 4, 4, 4, 0))
    dxt.extend(b"TEXB0001\x00" + struct.pack("<iiii", 1, 1, 4, 4))
    dxt.extend(struct.pack("<i", len(dxt1_block)) + dxt1_block)
    out2, suffix2, w2, h2 = decode_tex(bytes(dxt))
    assert suffix2 == ".png" and (w2, h2) == (4, 4)
    assert Image.open(BytesIO(out2)).getpixel((2, 2))[0] == 255


def test_collect_wallpaper_assets_filters_helper_textures(tmp_path: Path):
    (tmp_path / "project.json").write_text(
        json.dumps({"type": "scene", "title": "Forest"}), encoding="utf-8"
    )
    pkg = build_pkg(
        {
            "materials/background.tex": build_tex_embedded(make_png_bytes(512, 512)),
            "materials/tiny_icon.tex": build_tex_embedded(
                make_png_bytes(64, 64), width=64, height=64
            ),
            "materials/bg_mask.tex": build_tex_embedded(make_png_bytes(512, 512)),
            "particles/spark.tex": build_tex_embedded(make_png_bytes(512, 512)),
            "sounds/theme.mp3": b"ID3audio",
        }
    )
    (tmp_path / "scene.pkg").write_bytes(pkg)

    assets = collect_wallpaper_assets(tmp_path, unpack_scene=True)
    assert assets.wallpaper_type == "scene"
    assert [p.name for p in assets.images] == ["background.png"]
    assert [p.name for p in assets.audios] == ["theme.mp3"]

    # Re-running on cached dir must be idempotent (no duplicate files)
    assets2 = collect_wallpaper_assets(tmp_path, unpack_scene=True)
    assert [p.name for p in assets2.images] == ["background.png"]
    assert [p.name for p in assets2.audios] == ["theme.mp3"]
    assert sorted(p.name for p in (tmp_path / "_extracted").iterdir()) == [
        ".manifest.json",
        "background.png",
    ]
    # Toggling unpack_scene=False must ignore internal _unpacked/_extracted dirs
    assets_no_unpack = collect_wallpaper_assets(tmp_path, unpack_scene=False)
    assert assets_no_unpack.images == []
    assert assets_no_unpack.audios == []
