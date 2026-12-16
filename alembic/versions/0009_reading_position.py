"""create reading_position table

Revision ID: 0009_reading_position
Revises: 0008_library_state
Create Date: 2026-12-16 12:00:00.000000

Task 07.3-T2: persistent reading position per paper for the Research Reader.
One row per paper (``paper_id`` is the primary key); the position is bound to
one document and one concrete structuring artifact. All three foreign keys use
``ON DELETE RESTRICT`` so the paper, the document and the structuring artifact
cannot be deleted while the position references them. ``paragraph_index`` is
guarded by a non-negative CHECK constraint.

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column. The downgrade is fully
reversible: it drops the table with all its constraints.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009_reading_position"
down_revision: Union[str, None] = "0008_library_state"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "reading_position",
        sa.Column(
            "paper_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "document_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "structured_extraction_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "section_id",
            sa.String(length=256),
            nullable=False,
        ),
        sa.Column(
            "paragraph_index",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("paper_id", name=op.f("pk_reading_position")),
        sa.ForeignKeyConstraint(
            ["paper_id"],
            ["papers.id"],
            name=op.f("fk_reading_position_paper_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_reading_position_document_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["structured_extraction_id"],
            ["structured_extractions.id"],
            name=op.f("fk_reading_position_structured_extraction_id"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "paragraph_index >= 0",
            name="ck_reading_position_paragraph_index_nonnegative",
        ),
    )
    # ``paper_id`` is the primary key, so the single per-paper lookup
    # (GET/PUT/DELETE /papers/{paper_id}/reading-position) is served by the
    # clustered PK lookup; no additional index is justified by the queries.


def downgrade() -> None:
    op.drop_table("reading_position")
