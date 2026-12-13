"""Check chat image encoding, boundaries, and fallback paths."""

import pytest
from PIL import Image

from data.plugins.astrbot_plugin_parser.core.utils.chat_image import (
    PAGE_HEIGHT,
    _card_ends,
    _photo_ends,
    prepare_image,
    save_pages,
)


@pytest.mark.parametrize("height", [15999, 16000, 16001, 31999, 32000, 32001])
def test_balanced_pages(height):
    with Image.new("RGB", (8, height), "white") as image:
        ends = _photo_ends(image)
    heights = [b - a for a, b in zip([0, *ends], ends)]
    assert max(heights) <= PAGE_HEIGHT and max(heights) - min(heights) <= 1
    assert sum(heights) == height
    card_ends = _card_ends(height, {y: 2 for y in range(0, height, 40)})
    card_heights = [b - a for a, b in zip([0, *card_ends], card_ends)]
    assert len(card_heights) == len(heights)
    assert max(card_heights) <= PAGE_HEIGHT
    assert max(card_heights) - min(card_heights) <= 80
    assert sum(card_heights) == height


def test_card_prefers_gutters_and_respects_illustrations():
    assert _card_ends(20000, {10000: 2, 10040: 1, 10080: 0}) == [10080, 20000]
    assert _card_ends(20000, {2000: 3, 18000: 3}) == [2000, 18000, 20000]
    assert _card_ends(20000, {1000: 3, 19000: 3}) == [10000, 20000]


def test_long_image_order_and_disabled_split(tmp_path):
    path = tmp_path / "long.png"
    with Image.new("RGB", (32, PAGE_HEIGHT + 700), "red") as image:
        image.paste("blue", (0, PAGE_HEIGHT, 32, image.height))
        image.save(path)
        [single] = save_pages(image, tmp_path, False)
        with Image.open(single) as encoded:
            assert encoded.format == "PNG" and encoded.size == image.size
    assert prepare_image(path, tmp_path, False) == [path]
    first, second = prepare_image(path, tmp_path, True)
    with Image.open(first) as a, Image.open(second) as b:
        assert a.format == b.format == "WEBP"
        assert a.height <= PAGE_HEIGHT and a.height + b.height == PAGE_HEIGHT + 700
        assert a.getpixel((0, 0))[0] > 240 and b.getpixel((0, b.height - 1))[2] > 240


def test_animation_and_smaller_original(tmp_path):
    with (
        Image.new("RGB", (16, 16), "red") as a,
        Image.new("RGB", (16, 16), "blue") as b,
    ):
        for ext in ("gif", "webp"):
            path = tmp_path / f"animated.{ext}"
            a.save(path, save_all=True, append_images=[b], duration=100)
            assert prepare_image(path, tmp_path, True) == [path]
        path = tmp_path / "small.webp"
        a.save(path, lossless=True)
        before = path.read_bytes()
        assert prepare_image(path, tmp_path, True) == [path]
        assert path.read_bytes() == before
    assert len(list(tmp_path.iterdir())) == 3


def test_static_photo_is_compressed_without_overwriting_source(tmp_path):
    path = tmp_path / "photo.bmp"
    with Image.new("RGB", (128, 128), "green") as image:
        image.save(path)
    before = path.read_bytes()
    [output] = prepare_image(path, tmp_path, True)
    assert output.suffix == ".webp" and output.stat().st_size < len(before)
    assert path.read_bytes() == before


def test_gutter_boundary_exif_orientation_and_error_cleanup(tmp_path, monkeypatch):
    gutter_dir = tmp_path / "gutter"
    gutter_dir.mkdir()
    with Image.new("RGB", (32, PAGE_HEIGHT + 400), "white") as image:
        target = image.height // 2
        image.paste("red", (0, target - 100, 16, target + 100))
        image.paste("blue", (16, target - 100, 32, target + 100))
        first, second = save_pages(image, gutter_dir, True)
    with Image.open(first) as a, Image.open(second) as b:
        assert a.height == target - 101
        assert a.height + b.height == PAGE_HEIGHT + 400

    exif_dir = tmp_path / "exif"
    exif_dir.mkdir()
    rotated = exif_dir / "rotated.jpg"
    with Image.new("RGB", (PAGE_HEIGHT + 700, 32), "red") as image:
        exif = image.getexif()
        exif[0x0112] = 6
        image.save(rotated, format="JPEG", exif=exif)
    pages = prepare_image(rotated, exif_dir, True)
    assert len(pages) == 2
    with Image.open(pages[0]) as a, Image.open(pages[1]) as b:
        assert a.width == b.width == 32
        assert a.height + b.height == PAGE_HEIGHT + 700

    cleanup_dir = tmp_path / "cleanup"
    cleanup_dir.mkdir()
    original_save = Image.Image.save
    calls = 0

    def fail_second(self, fp, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disk full")
        return original_save(self, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", fail_second)
    with Image.new("RGB", (32, PAGE_HEIGHT + 700), "red") as image:
        with pytest.raises(OSError, match="disk full"):
            save_pages(image, cleanup_dir, True)
    assert list(cleanup_dir.iterdir()) == []
