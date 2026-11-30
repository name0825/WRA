import struct
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from wra.analyzer.vision import _reencoded_image

METADATA_CHUNKS = {b"iCCP", b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"pHYs", b"gAMA", b"cHRM", b"sRGB"}


def _chunk_types(png: bytes) -> list[bytes]:
    position, found = 8, []
    while position < len(png):
        length, kind = struct.unpack(">I4s", png[position:position + 8])
        found.append(kind)
        position += 12 + length
    return found


def _source_with_metadata(path: Path, mode: str = "RGB", color=(10, 20, 30)) -> None:
    info = PngInfo()
    info.add_text("Author", "secret-author")
    Image.new(mode, (8, 8), color).save(
        path, format="PNG", icc_profile=b"secret-icc-profile" * 20, exif=b"Exif\x00\x00secret-exif", pnginfo=info, dpi=(300, 300))


def test_source_fixture_really_carries_metadata(tmp_path: Path) -> None:
    source = tmp_path / "a.png"
    _source_with_metadata(source)
    assert {b"iCCP", b"tEXt"} <= set(_chunk_types(source.read_bytes()))


def test_reencoded_image_drops_icc_exif_and_text_metadata(tmp_path: Path) -> None:
    source = tmp_path / "a.png"
    _source_with_metadata(source)
    encoded = _reencoded_image(source)
    assert encoded is not None
    assert not METADATA_CHUNKS & set(_chunk_types(encoded))
    assert b"secret" not in encoded
    with Image.open(__import__("io").BytesIO(encoded)) as decoded:
        assert decoded.size == (8, 8)
        assert decoded.convert("RGB").getpixel((0, 0)) == (10, 20, 30)
        assert "icc_profile" not in decoded.info


def test_reencoded_image_keeps_alpha(tmp_path: Path) -> None:
    source = tmp_path / "rgba.png"
    _source_with_metadata(source, "RGBA", (10, 20, 30, 77))
    encoded = _reencoded_image(source)
    with Image.open(__import__("io").BytesIO(encoded)) as decoded:
        assert decoded.mode == "RGBA"
        assert decoded.getpixel((0, 0)) == (10, 20, 30, 77)


def test_reencoded_palette_image_keeps_transparency(tmp_path: Path) -> None:
    source = tmp_path / "palette.png"
    image = Image.new("P", (4, 4), 0)
    image.putpalette([255, 0, 0, 0, 255, 0] + [0] * 250 * 3)
    image.save(source, format="PNG", transparency=0, icc_profile=b"secret-icc-profile" * 20)
    encoded = _reencoded_image(source)
    assert b"iCCP" not in _chunk_types(encoded)
    with Image.open(__import__("io").BytesIO(encoded)) as decoded:
        assert decoded.convert("RGBA").getpixel((0, 0))[3] == 0
