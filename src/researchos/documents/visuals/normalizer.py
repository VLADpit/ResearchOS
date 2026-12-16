import hashlib
import warnings as _warnings
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from .dto import NormalizedRasterImage
from .exceptions import AssetFailureCode, VisualAssetError
from .limits import ExtractionLimits

# The only source formats V1 accepts (verified from decoded content).
ALLOWED_SOURCE_FORMATS = frozenset({"PNG", "JPEG"})

# Canonical storage format: lossless, alpha-preserving, universally supported.
CANONICAL_FORMAT = "PNG"
CANONICAL_MIME_TYPE = "image/png"
CANONICAL_EXTENSION = "png"

# Pillow modes that PNG encodes natively without conversion (quality-preserving).
_PNG_NATIVE_MODES = frozenset({"1", "L", "P", "LA", "RGB", "RGBA"})

# EXIF orientation tag id (0x0112); Pillow exposes no public constant.
_EXIF_ORIENTATION_TAG = 0x0112

# Stable per-image warning codes emitted by normalization.
WARNING_EXIF_ORIENTATION_APPLIED = "exif_orientation_applied"
WARNING_MODE_CONVERTED = "mode_converted"


class ImageNormalizer:
    """Decodes untrusted image bytes and produces canonical PNG payloads.

    Stateless; every call is independent and always bounded by the injected
    :class:`ExtractionLimits`.
    """

    def __init__(self, limits: ExtractionLimits | None = None) -> None:
        self._limits = limits if limits is not None else ExtractionLimits()

    def normalize(self, data: bytes) -> NormalizedRasterImage:
        """Decode *data* and return the canonical PNG representation.

        Raises:
            VisualAssetError: with a stable :class:`AssetFailureCode` for any
                bound violation, unsupported format or corrupted content.
        """
        self._check_source_size(data)
        content, dimensions, warnings = self._decode_and_encode(data)
        if len(content) > self._limits.max_normalized_bytes:
            raise VisualAssetError(AssetFailureCode.NORMALIZED_TOO_LARGE)
        return NormalizedRasterImage(
            content=content,
            content_sha256=hashlib.sha256(content).hexdigest(),
            pixel_width=dimensions[0],
            pixel_height=dimensions[1],
            mime_type=CANONICAL_MIME_TYPE,
            extension=CANONICAL_EXTENSION,
            warnings=warnings,
        )

    def _check_source_size(self, data: bytes) -> None:
        if len(data) > self._limits.max_source_image_bytes:
            raise VisualAssetError(AssetFailureCode.SOURCE_TOO_LARGE)

    def _decode_and_encode(self, data: bytes) -> tuple[bytes, tuple[int, int], tuple[str, ...]]:
        """Decode with local bomb guards, apply orientation, encode as PNG.

        Returns ``(content, (width, height), warnings)`` of the canonical PNG.
        """
        image_warnings: list[str] = []
        try:
            with _warnings.catch_warnings():
                # Convert Pillow's bomb *warning* into an exception locally so
                # both warning and error paths become controlled errors; the
                # global MAX_IMAGE_PIXELS guard stays fully enabled.
                _warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(data)) as source:
                    image_format = source.format
                    if image_format not in ALLOWED_SOURCE_FORMATS:
                        raise VisualAssetError(AssetFailureCode.UNSUPPORTED_FORMAT)

                    width, height = source.size
                    side_limit = self._limits.max_image_side_px
                    if width > side_limit or height > side_limit:
                        raise VisualAssetError(AssetFailureCode.IMAGE_DIMENSION_LIMIT)
                    if width * height > self._limits.max_image_pixels:
                        raise VisualAssetError(AssetFailureCode.PIXEL_LIMIT_EXCEEDED)

                    source.load()
                    orientation = source.getexif().get(_EXIF_ORIENTATION_TAG)
                    if orientation is not None and int(orientation) != 1:
                        ImageOps.exif_transpose(source, in_place=True)
                        image_warnings.append(WARNING_EXIF_ORIENTATION_APPLIED)

                    prepared: Image.Image
                    if source.mode in _PNG_NATIVE_MODES:
                        prepared = source
                    else:
                        # Exotic color modes (CMYK, I;16, ...): convert to
                        # RGBA — alpha semantics preserved, nothing dropped.
                        prepared = source.convert("RGBA")
                        image_warnings.append(WARNING_MODE_CONVERTED)

                    buffer = BytesIO()
                    prepared.save(buffer, format=CANONICAL_FORMAT)
                    content = buffer.getvalue()
                    dimensions = (prepared.width, prepared.height)
        except VisualAssetError:
            raise
        except (Image.DecompressionBombWarning, Image.DecompressionBombError):
            # Reachable when Pillow raises the bomb error directly; the local
            # catch context already converts the warning variant.
            raise VisualAssetError(AssetFailureCode.DECOMPRESSION_BOMB) from None
        except (UnidentifiedImageError, OSError, ValueError):
            # Untrusted boundary: malformed/truncated images raise arbitrary
            # Pillow errors; all map to one controlled code.
            raise VisualAssetError(AssetFailureCode.CORRUPTED_IMAGE) from None

        if not content:
            raise VisualAssetError(AssetFailureCode.CORRUPTED_IMAGE)
        return content, dimensions, tuple(image_warnings)


__all__ = [
    "ALLOWED_SOURCE_FORMATS",
    "CANONICAL_EXTENSION",
    "CANONICAL_FORMAT",
    "CANONICAL_MIME_TYPE",
    "ImageNormalizer",
]
