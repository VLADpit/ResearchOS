"""Unit tests for the geometric region renderer (Task 07.4-V3).

All PDFs are synthetic fixtures with known geometry — no real scientific
documents. Rendering expectations use the documented DPI conversion
(scale = dpi / 72) with a tolerance of 2 pixels for the pypdfium2 ceiling
rounding of crop margins.
"""

import hashlib
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image

from researchos.documents.extraction import PdfReadError
from researchos.documents.visuals.limits import RegionExtractionLimits
from researchos.documents.visuals.region_detector import RegionDetector
from researchos.documents.visuals.region_renderer import RegionRenderer

from .visuals_region_fixtures import VectorPageSpec, build_vector_pdf, fill_rect

# Documented pixel tolerance: pypdfium2 ceils crop margins per side, so the
# rendered crop may differ from the ideal region size by up to ~2 px.
PX_TOL = 2
DPI = 150


def _first_candidate(pdf: bytes, limits: RegionExtractionLimits | None = None):
    detection = RegionDetector(limits).detect(BytesIO(pdf))
    assert detection.candidates, "fixture must produce at least one candidate"
    return detection.candidates[0]


def _render(pdf: bytes, candidate, limits: RegionExtractionLimits | None = None):
    renderer = RegionRenderer(limits)
    outcomes = renderer.render(BytesIO(pdf), [candidate])
    assert len(outcomes) == 1
    return outcomes[0]


class TestRendering:
    def test_png_dims_checksum_and_determinism(self) -> None:
        pdf = build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100))])
        candidate = _first_candidate(pdf)
        outcome = _render(pdf, candidate)
        assert outcome.failure_code is None
        rendered = outcome.rendered
        assert rendered is not None
        assert rendered.mime_type == "image/png"
        assert rendered.extension == "png"
        expected_side = 100 * DPI / 72
        assert rendered.pixel_width == pytest.approx(expected_side, abs=PX_TOL)
        assert rendered.pixel_height == pytest.approx(expected_side, abs=PX_TOL)
        assert rendered.content_sha256 == hashlib.sha256(rendered.content).hexdigest()
        with Image.open(BytesIO(rendered.content)) as image:
            assert image.format == "PNG"
            assert image.size == (rendered.pixel_width, rendered.pixel_height)

        # Same PDF + same engine + same params -> byte-identical output.
        second = _render(pdf, candidate)
        assert second.rendered is not None
        assert second.rendered.content_sha256 == rendered.content_sha256
        assert second.rendered.content == rendered.content

    def test_rendered_pixels_match_bbox(self) -> None:
        # A black rect on a white page; render the rect EXPANDED by 10 pt so
        # the crop contains white margins around the black area.
        pdf = build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100))])
        candidate = _first_candidate(pdf)
        x0, top, x1, bottom = candidate.bbox
        expanded = replace(candidate, bbox=(x0 - 10, top - 10, x1 + 10, bottom + 10))
        outcome = _render(pdf, expanded)
        assert outcome.rendered is not None
        with Image.open(BytesIO(outcome.rendered.content)) as image:
            rgb = image.convert("RGB")
            center = rgb.getpixel((rgb.width // 2, rgb.height // 2))
            corner = rgb.getpixel((2, 2))
        # The exact region is black; the 10 pt margin around it is white.
        assert sum(center) < 30
        assert sum(corner) > 700

    def test_rotation_90_region_renders_visible_area(self) -> None:
        # Rotated page: the visible bbox (500, 100, 600, 200) must map to the
        # actual drawn rect in the rendered crop.
        pdf = build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100), rotate=90)])
        candidate = _first_candidate(pdf)
        assert candidate.bbox == pytest.approx((500.0, 100.0, 600.0, 200.0), abs=1.0)
        outcome = _render(pdf, candidate)
        assert outcome.rendered is not None
        expected_side = 100 * DPI / 72
        assert outcome.rendered.pixel_width == pytest.approx(expected_side, abs=PX_TOL)
        assert outcome.rendered.pixel_height == pytest.approx(expected_side, abs=PX_TOL)
        with Image.open(BytesIO(outcome.rendered.content)) as image:
            rgb = image.convert("RGB")
            center = rgb.getpixel((rgb.width // 2, rgb.height // 2))
        assert sum(center) < 30  # the black rect fills the visible crop

    def test_cropbox_page_renders_clipped_region(self) -> None:
        # Rect partially outside the CropBox: rendering clamps to the visible
        # area and still contains the drawn content.
        pdf = build_vector_pdf(
            [
                VectorPageSpec(
                    content=fill_rect(350, 500, 100, 100),
                    cropbox=(50, 50, 400, 600),
                )
            ]
        )
        candidate = _first_candidate(pdf)
        outcome = _render(pdf, candidate)
        assert outcome.rendered is not None
        with Image.open(BytesIO(outcome.rendered.content)) as image:
            rgb = image.convert("RGB")
            center = rgb.getpixel((rgb.width // 2, rgb.height // 2))
        assert sum(center) < 30


class TestErrorIsolation:
    def test_invalid_bbox_is_partial_failure(self) -> None:
        pdf = build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100))])
        candidate = _first_candidate(pdf)
        invalid = replace(candidate, bbox=(200.0, 192.0, 100.0, 292.0))  # x0 > x1
        outcomes = RegionRenderer().render(BytesIO(pdf), [candidate, invalid])
        assert len(outcomes) == 2
        assert outcomes[0].rendered is not None
        assert outcomes[1].rendered is None
        assert outcomes[1].failure_code == "region_bbox_invalid"

    def test_bbox_outside_cropbox_is_invalid(self) -> None:
        pdf = build_vector_pdf(
            [
                VectorPageSpec(
                    content=fill_rect(100, 500, 100, 100),
                    cropbox=(300, 300, 500, 500),
                )
            ]
        )
        candidate = _first_candidate(pdf)
        outcome = _render(pdf, candidate)
        assert outcome.rendered is None
        assert outcome.failure_code == "region_bbox_invalid"

    def test_dpi_ceiling_is_enforced(self) -> None:
        pdf = build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100))])
        candidate = _first_candidate(pdf)
        limits = RegionExtractionLimits(render_dpi=400, max_dpi=300)
        outcome = _render(pdf, candidate, limits)
        assert outcome.rendered is None
        assert outcome.failure_code == "region_render_limits_exceeded"

    def test_side_limit_is_enforced(self) -> None:
        pdf = build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100))])
        candidate = _first_candidate(pdf)
        limits = RegionExtractionLimits(max_side_px=50)
        outcome = _render(pdf, candidate, limits)
        assert outcome.rendered is None
        assert outcome.failure_code == "region_render_limits_exceeded"

    def test_png_size_limit_is_enforced(self) -> None:
        pdf = build_vector_pdf([VectorPageSpec(content=fill_rect(100, 500, 100, 100))])
        candidate = _first_candidate(pdf)
        limits = RegionExtractionLimits(max_png_bytes=10)
        outcome = _render(pdf, candidate, limits)
        assert outcome.rendered is None
        assert outcome.failure_code == "region_output_too_large"

    def test_unrenderable_document_is_fatal(self) -> None:
        with pytest.raises(PdfReadError):
            RegionRenderer().render(BytesIO(b"definitely not a PDF"), [])
