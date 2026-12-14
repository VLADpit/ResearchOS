"""add documents.lease_expires_at

Revision ID: 0004_add_processing_lease
Revises: 0003_add_processing_token
Create Date: 2026-12-14 13:00:00.000000

Adds the processing lease deadline used by the persistent worker: a claimed
attempt records ``lease_expires_at`` and renews it while extracting, so an
abandoned attempt (crashed worker) becomes detectable and recoverable. The
column is nullable because non-worker transitions never carry a lease.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_add_processing_lease"
down_revision: Union[str, None] = "0003_add_processing_token"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("documents", "lease_expires_at")
