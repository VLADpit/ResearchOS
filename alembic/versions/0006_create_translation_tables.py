"""create translation tables

Revision ID: 0006_translation
Revises: 0005_structured
Create Date: 2026-12-15 00:00:00.000000

Translation Engine persistence layer (``docs/translation_design.md`` §8):
``translation_runs`` (mutable worker lifecycle of one run) and
``translated_segments`` (immutable append-only per-segment outputs).
``translation_runs`` references ``structured_extractions`` with
``ON DELETE RESTRICT`` so a source artifact backing any run can never be
deleted; ``translated_segments`` references ``translation_runs`` the same
way. The partial unique index ``uq_translation_runs_active_dedupe`` makes
enqueue deduplication race-safe: at most one non-terminal (pending/
processing) run per full dedupe key (§8.2).

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0006_translation"
down_revision: Union[str, None] = "0005_structured"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # translated_segments references translation_runs, so the run table must
    # be created first; the downgrade reverses the order.
    op.create_table(
        "translation_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_extraction_id", sa.Integer(), nullable=False),
        sa.Column("provider_name", sa.String(length=64), nullable=False),
        sa.Column("provider_version", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("source_language", sa.String(length=8), nullable=False, server_default="en"),
        sa.Column("target_language", sa.String(length=8), nullable=False, server_default="ru"),
        sa.Column("input_sha256", sa.String(length=64), nullable=False),
        sa.Column("glossary_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "glossary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "provider_params",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("provider_params_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("segment_count", sa.Integer(), nullable=False),
        sa.Column("translated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("processing_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_translation_runs")),
        sa.ForeignKeyConstraint(
            ["source_extraction_id"],
            ["structured_extractions.id"],
            name=op.f("fk_translation_runs_source_extraction_id"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "input_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_translation_runs_input_sha256_format",
        ),
        sa.CheckConstraint(
            "glossary_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_translation_runs_glossary_sha256_format",
        ),
        sa.CheckConstraint(
            "provider_params_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_translation_runs_provider_params_sha256_format",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_translation_runs_status_supported",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_translation_runs_attempts_nonnegative"),
        sa.CheckConstraint(
            "segment_count >= 0", name="ck_translation_runs_segment_count_nonnegative"
        ),
        sa.CheckConstraint(
            "translated_count >= 0",
            name="ck_translation_runs_translated_count_nonnegative",
        ),
    )
    op.create_index(
        op.f("ix_translation_runs_source_extraction_id"),
        "translation_runs",
        ["source_extraction_id"],
        unique=False,
    )
    # Race-safe enqueue dedupe (§8.2): at most one active run per full dedupe
    # key. Index columns equal the application-level key exactly.
    op.create_index(
        "uq_translation_runs_active_dedupe",
        "translation_runs",
        [
            "source_extraction_id",
            "provider_name",
            "provider_version",
            "model_name",
            "input_sha256",
            "glossary_sha256",
            "provider_params_sha256",
        ],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )

    op.create_table(
        "translated_segments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("paragraph_id", sa.String(length=64), nullable=False),
        sa.Column("section_position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("paragraph_index", sa.Integer(), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column(
            "source_spans",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("section_id", sa.String(length=64), nullable=False),
        sa.Column("translated_text", sa.Text(), nullable=False),
        sa.Column(
            "preservation_flags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_translated_segments")),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["translation_runs.id"],
            name=op.f("fk_translated_segments_run_id"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "paragraph_id ~ '^[0-9a-f]{64}$'",
            name="ck_translated_segments_paragraph_id_format",
        ),
        sa.CheckConstraint(
            "kind IN ('heading', 'paragraph')",
            name="ck_translated_segments_kind_supported",
        ),
        sa.CheckConstraint(
            "paragraph_index >= -1", name="ck_translated_segments_paragraph_index_min"
        ),
        sa.CheckConstraint(
            "section_position >= 0",
            name="ck_translated_segments_section_position_nonnegative",
        ),
        sa.CheckConstraint(
            "(kind = 'heading' AND paragraph_index = -1) "
            "OR (kind = 'paragraph' AND paragraph_index >= 0)",
            name="ck_translated_segments_kind_index",
        ),
        sa.UniqueConstraint(
            "run_id",
            "section_position",
            "paragraph_index",
            name="uq_translated_segments_position",
        ),
        sa.UniqueConstraint(
            "run_id",
            "paragraph_id",
            name="uq_translated_segments_paragraph_id",
        ),
    )
    op.create_index(
        op.f("ix_translated_segments_run_id"),
        "translated_segments",
        ["run_id"],
        unique=False,
    )


def downgrade() -> None:
    # Reverse dependency order: segments first, then runs. All constraints
    # and indexes belong to their tables and drop with them; the standalone
    # indexes are dropped explicitly first for clarity.
    op.drop_index(op.f("ix_translated_segments_run_id"), table_name="translated_segments")
    op.drop_table("translated_segments")
    op.drop_index("uq_translation_runs_active_dedupe", table_name="translation_runs")
    op.drop_index(op.f("ix_translation_runs_source_extraction_id"), table_name="translation_runs")
    op.drop_table("translation_runs")
