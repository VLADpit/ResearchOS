"""add processing stage and document origin

Revision ID: 0007_progress_origin
Revises: 0006_translation
Create Date: 2026-12-16 00:00:00.000000

Task 07.2: observable processing pipeline and Open Access acquisition.

Adds to ``documents``:
- ``processing_stage`` / ``stage_started_at``: fine-grained pipeline stage
  written only on real stage transitions (nullable: rows created before this
  migration have no stage);
- ``origin`` / ``source_url``: safe provenance of the attached file
  (manual upload vs Open Access fetch; public source URL only, never a
  storage path).

The revision is fully reversible: the downgrade drops the CHECK constraint
and the four new columns. Existing rows keep their defaults.

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007_progress_origin"
down_revision: Union[str, None] = "0006_translation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STAGE_VALUES = ("queued", "downloading", "extracting", "structuring", "completed", "failed")
_STAGE_IN_LIST = ", ".join(f"'{value}'" for value in _STAGE_VALUES)


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("processing_stage", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("stage_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column(
            "origin",
            sa.String(length=32),
            nullable=False,
            server_default="manual_upload",
        ),
    )
    op.add_column(
        "documents",
        sa.Column("source_url", sa.String(length=2048), nullable=True),
    )
    op.create_check_constraint(
        "ck_documents_processing_stage_supported",
        "documents",
        f"processing_stage IS NULL OR processing_stage IN ({_STAGE_IN_LIST})",
    )


def downgrade() -> None:
    op.drop_constraint("ck_documents_processing_stage_supported", "documents", type_="check")
    op.drop_column("documents", "source_url")
    op.drop_column("documents", "origin")
    op.drop_column("documents", "stage_started_at")
    op.drop_column("documents", "processing_stage")
