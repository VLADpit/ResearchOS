"""Synthetic PDF fixtures for Visual Assets extraction tests (Task 07.4-V2).

License-clean by construction: every PDF here is generated programmatically
from Pillow-produced test images — no real scientific documents are used.

The builder writes a minimal but spec-conformant PDF 1.4 file by hand
(catalog, pages, page objects with content streams, image XObjects and a
correct xref table) so tests control exactly which XObjects exist, which
pages reference them and whether an image is drawn (the ``/Do`` operator
drives pypdf's ``is_displayed`` detection).

Image payload strategies:

- ``jpeg_xobject``: JPEG bytes embedded with ``/DCTDecode`` (pypdf returns
  DCTDecode payloads unchanged when Pillow can read them);
- ``flate_rgb_xobject``: raw RGB samples compressed with zlib and embedded
  with ``/FlateDecode`` (pypdf decodes and re-encodes them as PNG);
- ``raw_bytes_xobject``: arbitrary unfiltered bytes (corrupted-image tests).
"""

import zlib
from dataclasses import dataclass
from io import BytesIO

from PIL import Image


def make_png(width: int = 16, height: int = 16, color: tuple[int, int, int] = (255, 0, 0)) -> bytes:
    """Return PNG bytes of a solid-color image."""
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def make_jpeg(
    width: int = 16, height: int = 16, color: tuple[int, int, int] = (0, 128, 0)
) -> bytes:
    """Return JPEG bytes of a solid-color image."""
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="JPEG")
    return buffer.getvalue()


@dataclass(frozen=True, slots=True)
class XObjectSpec:
    """One image XObject to embed in the synthetic PDF.

    Attributes:
        key: Resource name used in page content streams (``Im0`` style).
        data: Image payload bytes (interpretation depends on ``filter_name``).
        filter_name: PDF stream filter (``/DCTDecode``, ``/FlateDecode`` or
            ``None`` for raw bytes).
        width: Declared pixel width.
        height: Declared pixel height.
        color_space: PDF color space name (default ``/DeviceRGB``).
    """

    key: str
    data: bytes
    filter_name: str | None
    width: int
    height: int
    color_space: str = "/DeviceRGB"


def flate_rgb_xobject(
    key: str, width: int, height: int, color: tuple[int, int, int]
) -> XObjectSpec:
    """Build a FlateDecode raw-RGB XObject spec from a solid color."""
    raw = bytes(color) * (width * height)
    return XObjectSpec(
        key=key,
        data=zlib.compress(raw),
        filter_name="/FlateDecode",
        width=width,
        height=height,
    )


def jpeg_xobject(
    key: str, width: int = 16, height: int = 16, color: tuple[int, int, int] = (0, 128, 0)
) -> XObjectSpec:
    """Build a DCTDecode JPEG XObject spec."""
    return XObjectSpec(
        key=key,
        data=make_jpeg(width, height, color),
        filter_name="/DCTDecode",
        width=width,
        height=height,
    )


def raw_bytes_xobject(key: str, data: bytes, width: int, height: int) -> XObjectSpec:
    """Build an unfiltered XObject spec carrying arbitrary (corrupt) bytes."""
    return XObjectSpec(key=key, data=data, filter_name=None, width=width, height=height)


def build_pdf(xobjects: list[XObjectSpec], pages: list[list[str]]) -> bytes:
    """Build a synthetic PDF embedding *xobjects*, referenced by *pages*.

    Each entry of *pages* lists the XObject keys drawn on that page (via ``Do``
    operators, which makes pypdf report them as displayed). An XObject absent
    from every page is embedded but never displayed.
    """
    by_key = {spec.key: spec for spec in xobjects}
    for page_keys in pages:
        for key in page_keys:
            if key not in by_key:
                raise ValueError(f"page references unknown xobject {key!r}")

    # Deterministic id layout matching the physical object order: 1 catalog,
    # 2 pages, then per page (page object, content stream), then xobjects.
    objects: list[bytes] = [b"", b""]
    page_ids: list[int] = []
    content_ids: list[int] = []
    next_id = 3
    for _ in pages:
        page_ids.append(next_id)
        next_id += 1
        content_ids.append(next_id)
        next_id += 1
    image_object_ids: dict[str, int] = {}
    for spec in xobjects:
        image_object_ids[spec.key] = next_id
        next_id += 1

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode()

    for content_id in content_ids:
        # Every page carries the full resource dictionary (like shared PDF
        # resources): pypdf enumerates all embedded XObjects per page and the
        # content-stream ``Do`` operators decide ``is_displayed``.
        xref_entries = " ".join(
            f"/{key} {image_object_ids[key]} 0 R" for key in sorted(image_object_ids)
        )
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /XObject << {xref_entries} >> >> /Contents {content_id} 0 R >>"
            ).encode()
        )
        objects.append(b"")  # content stream placeholder, patched below

    # Page objects and content placeholders were appended in pairs, so the
    # content stream of page ``index`` sits at 0-based position 3 + 2*index.
    for index, keys in enumerate(pages):
        if not keys:
            payload = b"q Q\n"
        else:
            parts = [
                f"q 100 0 0 100 {50 + i * 150} 600 cm /{key} Do Q" for i, key in enumerate(keys)
            ]
            payload = "\n".join(parts).encode()
        header = f"<< /Length {len(payload)} >>".encode()
        objects[3 + 2 * index] = header + b"\nstream\n" + payload + b"\nendstream"

    for spec in xobjects:
        filter_entry = f" /Filter {spec.filter_name}" if spec.filter_name else ""
        header = (
            f"<< /Type /XObject /Subtype /Image /Width {spec.width} /Height {spec.height} "
            f"/ColorSpace {spec.color_space} /BitsPerComponent 8{filter_entry} "
            f"/Length {len(spec.data)} >>"
        ).encode()
        objects.append(header + b"\nstream\n" + spec.data + b"\nendstream")

    out = BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{index} 0 obj\n".encode())
        out.write(body)
        out.write(b"\nendobj\n")

    xref_offset = out.tell()
    size = len(objects) + 1
    out.write(f"xref\n0 {size}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return out.getvalue()
