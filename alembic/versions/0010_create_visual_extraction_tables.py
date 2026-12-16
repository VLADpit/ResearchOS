"""create visual extraction tables

Revision ID: 0010_visual_assets
Revises: 0009_reading_position
Create Date: 2026-12-16 18:00:00.000000

Task 07.4-V1: Visual Assets persistence foundation
(``docs/visual_assets_design.md`` §4). ``visual_extraction_runs`` is the
mutable worker lifecycle row (mirroring ``translation_runs``);
``visual_assets`` is the immutable append-only artifact table.

All foreign keys use ``ON DELETE RESTRICT`` so the document, the source
extraction and any run backing assets can never be deleted while artifacts
reference them. The partial unique index ``uq_visual_runs_active_dedupe``
makes enqueue deduplication race-safe: at most one non-terminal (pending/
processing) run per full dedupe key (§4.1). CHECK constraints enforce the
status vocabularies, 64-lowercase-hex digests, non-negative counters, the
confidence ranges and the ``completed_at`` completion invariant.

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column. The downgrade is fully
reversible: it drops both tables with all their constraints and indexes.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0010_visual_assets"
down_revision: Union[str, None] = "0009_reading_position"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # visual_assets references visual_extraction_runs, so the run table must
    # be created first; the downgrade reverses the order.
    op.create_table(
        "visual_extraction_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("source_extraction_id", sa.Integer(), nullable=False),
        sa.Column("extractor_name", sa.String(length=64), nullable=False),
        sa.Column("extractor_version", sa.String(length=64), nullable=False),
        sa.Column(
            "engine_params",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("engine_params_sha256", sa.String(length=64), nullable=False),
        sa.Column("input_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("processing_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("asset_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visual_extraction_runs")),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_visual_extraction_runs_document_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_extraction_id"],
            ["extraction_results.id"],
            name=op.f("fk_visual_extraction_runs_source_extraction_id"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "engine_params_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_visual_extraction_runs_engine_params_sha256_format",
        ),
        sa.CheckConstraint(
            "input_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_visual_extraction_runs_input_sha256_format",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_visual_extraction_runs_status_supported",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_visual_extraction_runs_attempts_nonnegative"),
        sa.CheckConstraint(
            "page_count >= 0", name="ck_visual_extraction_runs_page_count_nonnegative"
        ),
        sa.CheckConstraint(
            "asset_count >= 0", name="ck_visual_extraction_runs_asset_count_nonnegative"
        ),
        sa.CheckConstraint(
            "(completed_at IS NULL) = (status <> 'completed')",
            name="ck_visual_extraction_runs_completed_at",
        ),
    )
    op.create_index(
        op.f("ix_visual_extraction_runs_document_id"),
        "visual_extraction_runs",
        ["document_id"],
        unique=False,
    )
    # Race-safe enqueue dedupe (§4.1): one active run per full dedupe key.
    op.create_index(
        "uq_visual_runs_active_dedupe",
        "visual_extraction_runs",
        [
            "document_id",
            "source_extraction_id",
            "extractor_name",
            "extractor_version",
            "input_sha256",
            "engine_params_sha256",
        ],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )
    op.create_table(
        "visual_assets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("asset_type", sa.String(length=32), nullable=False),
        sa.Column("type_source", sa.String(length=32), nullable=False),
        sa.Column("type_confidence", sa.REAL(), nullable=True),
        sa.Column("bbox", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("page_rotation", sa.Integer(), nullable=True),
        sa.Column("pixel_width", sa.Integer(), nullable=True),
        sa.Column("pixel_height", sa.Integer(), nullable=True),
        sa.Column("mime_type", sa.String(length=127), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("source_xref", sa.Integer(), nullable=True),
        sa.Column("caption_text", sa.Text(), nullable=True),
        sa.Column("caption_number", sa.Integer(), nullable=True),
        sa.Column("caption_kind", sa.String(length=16), nullable=True),
        sa.Column("caption_confidence", sa.REAL(), nullable=True),
        sa.Column("caption_position", sa.String(length=16), nullable=True),
        sa.Column("caption_provenance", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("group_key", sa.String(length=64), nullable=True),
        sa.Column(
            "ambiguity_flags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visual_assets")),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["visual_extraction_runs.id"],
            name=op.f("fk_visual_assets_run_id"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "run_id",
            "page_number",
            "ordinal",
            name="uq_visual_assets_placement",
        ),
        sa.CheckConstraint("page_number >= 1", name="ck_visual_assets_page_number_min"),
        sa.CheckConstraint("ordinal >= 0", name="ck_visual_assets_ordinal_nonnegative"),
        sa.CheckConstraint(
            "method IN ('embedded_raster', 'rendered_region')",
            name="ck_visual_assets_method_supported",
        ),
        sa.CheckConstraint(
            "asset_type IN ("
            "'figure', 'plot', 'chart', 'diagram', 'photograph', "
            "'table', 'equation_image', 'unknown')",
            name="ck_visual_assets_asset_type_supported",
        ),
        sa.CheckConstraint(
            "type_source IN ('default', 'caption_label', 'heuristic', 'manual')",
            name="ck_visual_assets_type_source_supported",
        ),
        sa.CheckConstraint(
            "type_confidence IS NULL OR (type_confidence >= 0 AND type_confidence <= 1)",
            name="ck_visual_assets_type_confidence_range",
        ),
        sa.CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_visual_assets_content_sha256_format",
        ),
        sa.CheckConstraint("file_size_bytes > 0", name="ck_visual_assets_file_size_positive"),
        sa.CheckConstraint(
            "page_rotation IS NULL OR page_rotation IN (0, 90, 180, 270)",
            name="ck_visual_assets_page_rotation_supported",
        ),
        sa.CheckConstraint(
            "caption_kind IS NULL OR caption_kind IN ('figure', 'table')",
            name="ck_visual_assets_caption_kind_supported",
        ),
        sa.CheckConstraint(
            "caption_position IS NULL OR caption_position IN ('above', 'below', 'unknown')",
            name="ck_visual_assets_caption_position_supported",
        ),
        sa.CheckConstraint(
            "caption_number IS NULL OR caption_number > 0",
            name="ck_visual_assets_caption_number_positive",
        ),
        sa.CheckConstraint(
            "caption_confidence IS NULL OR (caption_confidence >= 0 AND caption_confidence <= 1)",
            name="ck_visual_assets_caption_confidence_range",
        ),
    )
    op.create_index(
        op.f("ix_visual_assets_run_id"),
        "visual_assets",
        ["run_id"],
        unique=False,
    )


def downgrade() -> None:
    # Reverse dependency order: assets first, then runs. All constraints
    # belonging to the tables drop with them; the standalone indexes are
    # dropped explicitly first for clarity.
    op.drop_index(op.f("ix_visual_assets_run_id"), table_name="visual_assets")
    op.drop_table("visual_assets")
    op.drop_index("uq_visual_runs_active_dedupe", table_name="visual_extraction_runs")
    op.drop_index(
        op.f("ix_visual_extraction_runs_document_id"), table_name="visual_extraction_runs"
    )
    op.drop_table("visual_extraction_runs")
