"""create structured extractions table

Revision ID: 0005_structured
Revises: 0004_add_processing_lease
Create Date: 2026-12-14 00:00:00.000000

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column; the filename stays
descriptive. Revision IDs need not match their filenames.

Append-only structuring artifacts. The owning document is deliberately not
stored: it is reachable through extraction_results.document_id, so a
(document, extraction) mismatch cannot be expressed. No separate index on
source_extraction_id: the dedupe unique constraint leads with that column
and its implicit index covers equality lookups and JOINs on it.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005_structured"
down_revision: Union[str, None] = "0004_add_processing_lease"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "structured_extractions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_extraction_id", sa.Integer(), nullable=False),
        sa.Column("structurer_name", sa.String(length=64), nullable=False),
        sa.Column("structurer_version", sa.String(length=64), nullable=False),
        sa.Column("input_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "structured_data",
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_structured_extractions")),
        sa.ForeignKeyConstraint(
            ["source_extraction_id"],
            ["extraction_results.id"],
            name=op.f("fk_structured_extractions_source_extraction_id"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "source_extraction_id",
            "structurer_name",
            "structurer_version",
            "input_sha256",
            name="uq_structured_extractions_dedupe",
        ),
        sa.CheckConstraint(
            "input_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_structured_extractions_input_sha256_format",
        ),
    )


def downgrade() -> None:
    # Only the new table is removed; unique and check constraints belong to
    # it and drop together with the table. The alembic_version table is not
    # touched: every revision ID fits the default VARCHAR(32) column.
    op.drop_table("structured_extractions")
