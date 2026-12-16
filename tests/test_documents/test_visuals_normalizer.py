"""Unit tests for the image normalizer (Task 07.4-V2).

Covers format detection from decoded content, canonical PNG output, EXIF
orientation, alpha preservation and every resource bound (source size, side
limit, pixel limit, Pillow decompression-bomb guard, normalized size).
"""

import hashlib
import struct
import zlib
from io import BytesIO

import pytest
from PIL import Image

from researchos.documents.visuals.exceptions import AssetFailureCode, VisualAssetError
from researchos.documents.visuals.limits import ExtractionLimits
from researchos.documents.visuals.normalizer import (
    CANONICAL_EXTENSION,
    CANONICAL_MIME_TYPE,
    WARNING_EXIF_ORIENTATION_APPLIED,
    ImageNormalizer,
)

from .visuals_fixtures import make_jpeg, make_png


def _png_with_declared_size(width: int, height: int) -> bytes:
    """Build a valid PNG whose IHDR declares larger dimensions than reality.

    A real PNG is generated, then its IHDR width/height fields are patched
    (with a corrected IHDR CRC). Pillow can therefore read the declared size
    from the header, while ``load()`` would fail — the dimension checks must
    reject the image *before* any pixel allocation happens.
    """
    data = bytearray(make_png(4, 4))
    # First chunk layout: signature (0..8), length (8..12), type "IHDR"
    # (12..16), 13-byte payload starting at 16 (width at 16..20, height at
    # 20..24), CRC over type+payload (12..29) stored at 29..33.
    data[16:24] = struct.pack(">II", width, height)
    crc = zlib.crc32(bytes(data[12:29])) & 0xFFFFFFFF
    data[29:33] = struct.pack(">I", crc)
    return bytes(data)


def _jpeg_with_exif_orientation(orientation: int) -> bytes:
    """Build a non-square JPEG carrying an EXIF orientation tag."""
    exif = Image.Exif()
    exif[0x0112] = orientation
    buffer = BytesIO()
    Image.new("RGB", (40, 20), (10, 200, 30)).save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


class TestCanonicalFormat:
    def test_png_input_is_normalized_to_png(self) -> None:
        result = ImageNormalizer().normalize(make_png(20, 10, (1, 2, 3)))
        assert result.mime_type == CANONICAL_MIME_TYPE
        assert result.extension == CANONICAL_EXTENSION
        assert (result.pixel_width, result.pixel_height) == (20, 10)
        with Image.open(BytesIO(result.content)) as decoded:
            assert decoded.format == "PNG"

    def test_jpeg_input_is_normalized_to_png(self) -> None:
        # The stored bytes must be PNG even though the source was JPEG:
        # extension/MIME always match the actually written bytes.
        result = ImageNormalizer().normalize(make_jpeg(30, 15))
        assert result.extension == "png"
        with Image.open(BytesIO(result.content)) as decoded:
            assert decoded.format == "PNG"
            assert decoded.size == (30, 15)

    def test_alpha_channel_is_preserved(self) -> None:
        source = BytesIO()
        Image.new("RGBA", (12, 12), (255, 0, 0, 128)).save(source, format="PNG")
        result = ImageNormalizer().normalize(source.getvalue())
        with Image.open(BytesIO(result.content)) as decoded:
            assert decoded.mode == "RGBA"
            assert decoded.getpixel((0, 0)) == (255, 0, 0, 128)

    def test_checksum_matches_content(self) -> None:
        result = ImageNormalizer().normalize(make_png())
        assert result.content_sha256 == hashlib.sha256(result.content).hexdigest()


class TestFailures:
    def test_corrupted_bytes(self) -> None:
        with pytest.raises(VisualAssetError) as exc_info:
            ImageNormalizer().normalize(b"\x89PNG\r\n\x1a\ntruncated-garbage")
        assert exc_info.value.failure_code == AssetFailureCode.CORRUPTED_IMAGE

    def test_unsupported_format(self) -> None:
        buffer = BytesIO()
        Image.new("RGB", (8, 8)).save(buffer, format="GIF")
        with pytest.raises(VisualAssetError) as exc_info:
            ImageNormalizer().normalize(buffer.getvalue())
        assert exc_info.value.failure_code == AssetFailureCode.UNSUPPORTED_FORMAT

    def test_source_too_large(self) -> None:
        limits = ExtractionLimits(max_source_image_bytes=10)
        with pytest.raises(VisualAssetError) as exc_info:
            ImageNormalizer(limits).normalize(make_png())
        assert exc_info.value.failure_code == AssetFailureCode.SOURCE_TOO_LARGE

    def test_side_limit(self) -> None:
        limits = ExtractionLimits(max_image_side_px=32)
        with pytest.raises(VisualAssetError) as exc_info:
            ImageNormalizer(limits).normalize(_png_with_declared_size(100, 20))
        assert exc_info.value.failure_code == AssetFailureCode.IMAGE_DIMENSION_LIMIT

    def test_pixel_limit(self) -> None:
        limits = ExtractionLimits(max_image_side_px=1000, max_image_pixels=1000)
        with pytest.raises(VisualAssetError) as exc_info:
            ImageNormalizer(limits).normalize(_png_with_declared_size(100, 20))
        assert exc_info.value.failure_code == AssetFailureCode.PIXEL_LIMIT_EXCEEDED

    def test_decompression_bomb_warning_is_controlled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Lowering the Pillow guard locally makes even a tiny image trip the
        # bomb *warning*; it must surface as a controlled error, never crash.
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
        with pytest.raises(VisualAssetError) as exc_info:
            ImageNormalizer().normalize(make_png(64, 64))
        assert exc_info.value.failure_code == AssetFailureCode.DECOMPRESSION_BOMB

    def test_normalized_too_large(self) -> None:
        limits = ExtractionLimits(max_normalized_bytes=10)
        with pytest.raises(VisualAssetError) as exc_info:
            ImageNormalizer(limits).normalize(make_png())
        assert exc_info.value.failure_code == AssetFailureCode.NORMALIZED_TOO_LARGE


class TestExifOrientation:
    def test_orientation_is_applied_and_warned(self) -> None:
        # Orientation 6 = rotate 270°: a 40x20 frame becomes 20x40.
        result = ImageNormalizer().normalize(_jpeg_with_exif_orientation(6))
        assert (result.pixel_width, result.pixel_height) == (20, 40)
        assert WARNING_EXIF_ORIENTATION_APPLIED in result.warnings

    def test_plain_orientation_is_untouched(self) -> None:
        result = ImageNormalizer().normalize(_jpeg_with_exif_orientation(1))
        assert (result.pixel_width, result.pixel_height) == (40, 20)
        assert WARNING_EXIF_ORIENTATION_APPLIED not in result.warnings
