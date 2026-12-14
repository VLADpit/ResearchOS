"""add documents.processing_token

Revision ID: 0003_add_processing_token
Revises: 0002_create_documents_tables
Create Date: 2026-12-14 12:00:00.000000

Adds the processing-ownership token used by DocumentProcessingService: a
run claims ownership atomically (unique token, only while unowned) and must
present the same token when persisting its outcome, which makes concurrent
processing attempts mutually exclusive even for reprocessing of completed
documents.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_add_processing_token"
down_revision: Union[str, None] = "0002_create_documents_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("processing_token", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("documents", "processing_token")
