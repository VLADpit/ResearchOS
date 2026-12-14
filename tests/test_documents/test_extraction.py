"""Unit tests for the PDF extraction engine (pypdf implementation).

All PDFs are synthetic: text pages are generated with a hand-built TrueType
font stub plus a ToUnicode CMap so ``pypdf`` extracts the exact original
characters (including Cyrillic and CJK). No real papers, no network, no
database.
"""

import io
import json
from dataclasses import asdict
from importlib.metadata import version

import pytest
from pypdf import PdfWriter
from pypdf._page import PageObject
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from researchos.documents.extraction import (
    EncryptedPdfError,
    ExtractedDocumentDTO,
    ExtractionWarningCode,
    InvalidPdfError,
    PdfExtractionError,
    PdfReadError,
    PypdfExtractor,
)

# Handcrafted minimal PDF builder used to exercise the "PDF without metadata"
# path: a valid document with a proper xref table but no /Info dictionary.


def _build_minimal_pdf_no_info() -> bytes:
    """Build a minimal valid PDF with one blank page and no /Info dictionary."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode("ascii"))
        out.write(body)
        out.write(b"\nendobj\n")
    xref_offset = out.tell()
    out.write(b"xref\n0 4\n")
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.write(b"trailer\n<< /Size 4 /Root 1 0 R >>\n")
    out.write(f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
    return out.getvalue()


def _build_pdf(pages: list[str | None]) -> bytes:
    """Build a synthetic PDF; ``None`` entries become truly blank pages."""
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        if text is None:
            continue
        char_to_code: dict[str, int] = {}
        codes: list[int] = []
        for char in text:
            if char not in char_to_code:
                char_to_code[char] = len(codes) + 1
            codes.append(char_to_code[char])
        bf_lines = "\n".join(
            f"<{code:04X}> <{ord(char):04X}>"
            for char, code in sorted(char_to_code.items(), key=lambda kv: kv[1])
        )
        cmap_data = (
            "/CIDInit /ProcSet findresource begin\n"
            "12 dict begin\n"
            "begincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            "/CMapName /Adobe-Identity-UCS def\n"
            "/CMapType 2 def\n"
            "1 begincodespacerange\n"
            "<0001> <FFFF>\n"
            "endcodespacerange\n"
            f"{len(char_to_code)} beginbfchar\n"
            f"{bf_lines}\n"
            "endbfchar\n"
            "endcmap\n"
            "CMapName currentdict /CMap defineresource pop\n"
            "end\n"
            "end\n"
        ).encode("ascii")
        cmap = DecodedStreamObject()
        cmap.set_data(cmap_data)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/TrueType"),
                NameObject("/BaseFont"): NameObject("/ResearchTest"),
                NameObject("/FirstChar"): NumberObject(1),
                NameObject("/LastChar"): NumberObject(len(char_to_code)),
                NameObject("/Encoding"): NameObject("/Identity-H"),
                NameObject("/ToUnicode"): writer._add_object(cmap),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        hex_text = " ".join(f"{code:04X}" for code in codes)
        content = DecodedStreamObject()
        content.set_data(f"BT /F1 12 Tf 72 720 Td <{hex_text}> Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _build_graphics_only_pdf() -> bytes:
    """Build a PDF whose single page has content but no text (simulated scan)."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    content = DecodedStreamObject()
    content.set_data(b"1 0 0 RG 72 720 m 300 700 l S\n")
    page[NameObject("/Contents")] = writer._add_object(content)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.fixture
def extractor() -> PypdfExtractor:
    return PypdfExtractor()


# --- Valid documents ---------------------------------------------------------


def test_single_page_extraction(extractor: PypdfExtractor) -> None:
    result = extractor.extract(io.BytesIO(_build_pdf(["Hello World"])))
    assert result.page_count == 1
    assert len(result.pages) == 1
    assert result.pages[0].page_number == 1
    assert result.pages[0].text == "Hello World"


def test_multi_page_extraction_preserves_order(extractor: PypdfExtractor) -> None:
    texts = ["First page", "Second page", "Third page"]
    result = extractor.extract(io.BytesIO(_build_pdf(texts)))
    assert result.page_count == 3
    assert [page.page_number for page in result.pages] == [1, 2, 3]
    assert [page.text for page in result.pages] == texts


def test_blank_page_is_kept_and_warned(extractor: PypdfExtractor) -> None:
    result = extractor.extract(io.BytesIO(_build_pdf(["kept", None, "tail"])))
    # Empty pages are never dropped: count and ordering stay faithful.
    assert result.page_count == 3
    assert result.pages[1].page_number == 2
    assert result.pages[1].text == ""
    page_warnings = [w for w in result.warnings if w.code == ExtractionWarningCode.PAGE_EMPTY]
    assert len(page_warnings) == 1
    assert page_warnings[0].page_number == 2


def test_graphics_only_page_emits_no_text_warning(extractor: PypdfExtractor) -> None:
    result = extractor.extract(io.BytesIO(_build_graphics_only_pdf()))
    assert result.page_count == 1
    assert result.pages[0].text == ""
    no_text = [w for w in result.warnings if w.code == ExtractionWarningCode.PAGE_NO_TEXT]
    assert len(no_text) == 1
    assert no_text[0].page_number == 1


def test_unicode_text_roundtrip(extractor: PypdfExtractor) -> None:
    text = "Привет, мир — 中文 test"
    result = extractor.extract(io.BytesIO(_build_pdf([text])))
    assert result.pages[0].text == text


def test_metadata_extraction(extractor: PypdfExtractor) -> None:
    pdf = _build_pdf(["meta"])
    writer = PdfWriter()
    writer.append(io.BytesIO(pdf))
    writer.add_metadata(
        {
            "/Title": "Synthetic Study",
            "/Author": "Test Author",
            "/Subject": "Testing",
            "/Creator": "ResearchOS Tests",
            "/CreationDate": "D:20240115120000Z",
        }
    )
    buffer = io.BytesIO()
    writer.write(buffer)

    result = extractor.extract(io.BytesIO(buffer.getvalue()))
    metadata = result.extracted_metadata
    assert set(metadata) == {
        "title",
        "author",
        "subject",
        "creator",
        "producer",
        "creation_date",
        "modification_date",
    }
    assert metadata["title"] == "Synthetic Study"
    assert metadata["author"] == "Test Author"
    assert metadata["subject"] == "Testing"
    assert metadata["creator"] == "ResearchOS Tests"
    assert metadata["creation_date"] == "D:20240115120000Z"
    # pypdf writes its own /Producer; absent fields stay None, never fabricated.
    assert metadata["modification_date"] is None
    assert all(value is None or isinstance(value, str) for value in metadata.values())
    # Producer present means metadata exists, so no METADATA_MISSING warning.
    assert all(w.code != ExtractionWarningCode.METADATA_MISSING for w in result.warnings)


def test_pdf_without_metadata_emits_warning(extractor: PypdfExtractor) -> None:
    result = extractor.extract(io.BytesIO(_build_minimal_pdf_no_info()))
    assert result.page_count == 1
    assert all(value is None for value in result.extracted_metadata.values())
    missing = [w for w in result.warnings if w.code == ExtractionWarningCode.METADATA_MISSING]
    assert len(missing) == 1
    # Document-level warning has no page association.
    assert missing[0].page_number is None


# --- Error paths -------------------------------------------------------------


def test_corrupted_pdf_raises_read_error(extractor: PypdfExtractor) -> None:
    with pytest.raises(PdfReadError):
        extractor.extract(io.BytesIO(b"this is definitely not a pdf" * 10))


def test_truncated_pdf_raises_read_error(extractor: PypdfExtractor) -> None:
    pdf = _build_pdf(["truncated"])
    with pytest.raises(PdfReadError):
        extractor.extract(io.BytesIO(pdf[: len(pdf) // 2]))


def test_empty_content_raises_invalid_pdf_error(extractor: PypdfExtractor) -> None:
    with pytest.raises(InvalidPdfError):
        extractor.extract(io.BytesIO(b""))


def test_encrypted_pdf_raises_encrypted_error(extractor: PypdfExtractor) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt(user_password="secret", owner_password="secret-owner")
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(EncryptedPdfError):
        extractor.extract(io.BytesIO(buffer.getvalue()))


def test_error_hierarchy() -> None:
    assert issubclass(InvalidPdfError, PdfExtractionError)
    assert issubclass(EncryptedPdfError, PdfExtractionError)
    assert issubclass(PdfReadError, PdfExtractionError)


def test_error_messages_do_not_leak_input(extractor: PypdfExtractor) -> None:
    marker = r"C:\secret\path\to\file.pdf"
    with pytest.raises(PdfExtractionError) as exc_info:
        extractor.extract(io.BytesIO(marker.encode()))
    assert marker not in str(exc_info.value)


# --- Contracts ----------------------------------------------------------------


def test_warning_codes_are_stable() -> None:
    assert ExtractionWarningCode.PAGE_EMPTY == "page_empty"
    assert ExtractionWarningCode.PAGE_NO_TEXT == "page_no_text"
    assert ExtractionWarningCode.PAGE_EXTRACTION_FAILED == "page_extraction_failed"
    assert ExtractionWarningCode.METADATA_MISSING == "metadata_missing"


def test_page_extraction_failure_becomes_warning(
    extractor: PypdfExtractor, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def failing_extract_text(self: PageObject) -> str | None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated per-page extraction failure")
        return "extracted text"

    monkeypatch.setattr(PageObject, "extract_text", failing_extract_text)
    result = extractor.extract(io.BytesIO(_build_pdf(["good", "bad"])))
    # Both pages stay in the result; only the failing page is warned about.
    assert result.page_count == 2
    failed = [w for w in result.warnings if w.code == ExtractionWarningCode.PAGE_EXTRACTION_FAILED]
    assert len(failed) == 1
    assert failed[0].page_number == 2
    assert result.pages[1].text == ""


def test_parser_name_and_installed_version(extractor: PypdfExtractor) -> None:
    result = extractor.extract(io.BytesIO(_build_pdf(["version"])))
    assert result.parser_name == "pypdf"
    assert result.parser_version == version("pypdf")
    assert result.parser_version != ""


def test_dto_is_json_serializable(extractor: PypdfExtractor) -> None:
    pdf = _build_pdf(["json", None])
    result = extractor.extract(io.BytesIO(pdf))
    payload = asdict(result)
    # Round-trip through strict JSON proves ExtractionResult JSONB compatibility.
    restored = json.loads(json.dumps(payload, ensure_ascii=False))
    assert isinstance(restored["pages"], list)
    assert all(isinstance(page, dict) for page in restored["pages"])
    assert all(isinstance(warning, dict) for warning in restored["warnings"])
    assert all(
        isinstance(value, str) or value is None for value in restored["extracted_metadata"].values()
    )
    assert restored["page_count"] == result.page_count == len(restored["pages"])


def test_dto_type_is_extracted_document(extractor: PypdfExtractor) -> None:
    result = extractor.extract(io.BytesIO(_build_pdf(["types"])))
    assert isinstance(result, ExtractedDocumentDTO)


def test_stream_is_not_closed_by_extractor(extractor: PypdfExtractor) -> None:
    stream = io.BytesIO(_build_pdf(["ownership"]))
    extractor.extract(stream)
    assert stream.closed is False
    # The stream remains usable by the caller afterwards.
    assert stream.read() != b""
