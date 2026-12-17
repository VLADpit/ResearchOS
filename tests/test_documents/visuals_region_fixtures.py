"""Synthetic vector PDF fixtures for region extraction tests (Task 07.4-V3).

License-clean by construction: every PDF is generated programmatically with
known geometry — no real scientific documents are used.

The builder writes a minimal spec-conformant PDF 1.4 file (catalog, pages,
page objects, shared Helvetica font, content streams, xref table) so tests
control exactly which vector primitives exist on each page, the MediaBox,
CropBox and /Rotate values. Coordinates in the content helpers are PDF user
space (bottom-left origin, points), matching the PDF spec; expected
pdfplumber bboxes in tests are derived with ``top = mediabox_height - y``.
"""

from dataclasses import dataclass
from io import BytesIO

DEFAULT_MEDIABOX = (0.0, 0.0, 612.0, 792.0)


@dataclass(frozen=True, slots=True)
class VectorPageSpec:
    """One synthetic page: raw content stream plus optional page boxes.

    Attributes:
        content: raw PDF content stream bytes (content operators).
        mediabox: ``(x0, y0, x1, y1)`` in PDF user space; default US Letter.
        cropbox: explicit CropBox; ``None`` keeps the MediaBox as the visible
            area.
        rotate: page ``/Rotate`` value (0/90/180/270); ``None`` omits it.
    """

    content: bytes
    mediabox: tuple[float, float, float, float] = DEFAULT_MEDIABOX
    cropbox: tuple[float, float, float, float] | None = None
    rotate: int | None = None


# ---------------------------------------------------------------------------
# Content operator helpers (PDF user space: bottom-left origin, points).
# ---------------------------------------------------------------------------


def fill_rect(
    x: float, y: float, w: float, h: float, color: tuple[int, int, int] = (0, 0, 0)
) -> bytes:
    """Filled rectangle (emits one pdfplumber ``rect`` object)."""
    r, g, b = color
    return (
        f"q {r / 255:.3f} {g / 255:.3f} {b / 255:.3f} rg {x:g} {y:g} {w:g} {h:g} re f Q\n"
    ).encode()


def stroke_rect(x: float, y: float, w: float, h: float) -> bytes:
    """Stroked rectangle path (pdfminer collapses axis-aligned closed paths
    into a rect object, like ``fill_rect``)."""
    return f"q 0 0 0 RG 1 w {x:g} {y:g} {w:g} {h:g} re S Q\n".encode()


def line(x1: float, y1: float, x2: float, y2: float) -> bytes:
    """Straight stroked line (pdfplumber ``line`` object)."""
    return f"q 0 0 0 RG 1 w {x1:g} {y1:g} m {x2:g} {y2:g} l S Q\n".encode()


def curve(
    x1: float, y1: float, cx1: float, cy1: float, cx2: float, cy2: float, x2: float, y2: float
) -> bytes:
    """Cubic bezier stroked path (pdfplumber ``curve`` object)."""
    return (
        f"q 0 0 0 RG 1 w {x1:g} {y1:g} m {cx1:g} {cy1:g} {cx2:g} {cy2:g} {x2:g} {y2:g} c S Q\n"
    ).encode()


def text(x: float, y: float, value: str, size: int = 12) -> bytes:
    """One line of Helvetica text at (x, y) baseline (pdfplumber ``char``)."""
    escaped = value.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    return f"BT /F1 {size} Tf {x:g} {y:g} Td ({escaped}) Tj ET\n".encode()


# ---------------------------------------------------------------------------
# PDF builder
# ---------------------------------------------------------------------------


def build_vector_pdf(pages: list[VectorPageSpec]) -> bytes:
    """Build a synthetic PDF with the given pages and shared Helvetica font.

    Deterministic object layout: 1 catalog, 2 pages tree, 3 font, then per
    page a (page dict, content stream) pair.
    """
    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    page_ids: list[int] = []
    content_ids: list[int] = []
    next_id = 4
    for _ in pages:
        page_ids.append(next_id)
        next_id += 1
        content_ids.append(next_id)
        next_id += 1

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode()

    for index, spec in enumerate(pages):
        mx0, my0, mx1, my1 = spec.mediabox
        mediabox = f"/MediaBox [{mx0:g} {my0:g} {mx1:g} {my1:g}]"
        cropbox = ""
        if spec.cropbox is not None:
            cx0, cy0, cx1, cy1 = spec.cropbox
            cropbox = f" /CropBox [{cx0:g} {cy0:g} {cx1:g} {cy1:g}]"
        rotate = f" /Rotate {spec.rotate}" if spec.rotate is not None else ""
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R {mediabox}{cropbox}{rotate} "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_ids[index]} 0 R >>"
            ).encode()
        )
        payload = spec.content if spec.content else b"q Q\n"
        header = f"<< /Length {len(payload)} >>".encode()
        objects.append(header + b"\nstream\n" + payload + b"\nendstream")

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
