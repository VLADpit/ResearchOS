"""create paper_library_state table

Revision ID: 0008_library_state
Revises: 0007_progress_origin
Create Date: 2026-12-16 00:00:00.000000

Task 07.3-T1: personal library state (favorite flag and read status) per
paper. User-owned data lives outside ``papers``: ``paper_library_state``
references ``papers.id`` with ``ON DELETE RESTRICT`` so a paper cannot be
deleted while state references it, and no row is created automatically —
reads of a paper without state return the defaults (not favorite, ``unread``).

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column. The downgrade is fully
reversible: it drops the table with all its constraints.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008_library_state"
down_revision: Union[str, None] = "0007_progress_origin"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_READ_STATUS_VALUES = ("unread", "in_progress", "read")
_READ_STATUS_IN_LIST = ", ".join(f"'{value}'" for value in _READ_STATUS_VALUES)


def upgrade() -> None:
    op.create_table(
        "paper_library_state",
        sa.Column(
            "paper_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "is_favorite",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
        sa.Column(
            "read_status",
            sa.String(length=16),
            nullable=False,
            server_default="unread",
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
        sa.PrimaryKeyConstraint("paper_id", name=op.f("pk_paper_library_state")),
        sa.ForeignKeyConstraint(
            ["paper_id"],
            ["papers.id"],
            name=op.f("fk_paper_library_state_paper_id"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            f"read_status IN ({_READ_STATUS_IN_LIST})",
            name="ck_paper_library_state_read_status_supported",
        ),
    )
    # ``paper_id`` is the primary key, so lookups by paper (GET/PATCH
    # /papers/{paper_id}/library-state) are served by the clustered PK lookup;
    # no additional index is justified by the current queries.


def downgrade() -> None:
    op.drop_table("paper_library_state")
