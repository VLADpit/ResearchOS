"""create documents tables

Revision ID: 0002_create_documents_tables
Revises: 0001_create_papers_table
Create Date: 2026-12-14 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_create_documents_tables"
down_revision: Union[str, None] = "0001_create_papers_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # documents references papers and extraction_results references
    # documents, so table creation order matters; downgrade reverses it.
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("paper_id", sa.Integer(), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=127), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="uploaded",
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.ForeignKeyConstraint(
            ["paper_id"],
            ["papers.id"],
            name=op.f("fk_documents_paper_id"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "paper_id",
            "sha256_checksum",
            name="uq_documents_paper_sha256",
        ),
        sa.CheckConstraint("file_size_bytes > 0", name="ck_documents_file_size_positive"),
        sa.CheckConstraint("attempts >= 0", name="ck_documents_attempts_nonnegative"),
        sa.CheckConstraint(
            "status IN ('uploaded', 'pending', 'processing', 'completed', 'failed')",
            name="ck_documents_status_supported",
        ),
    )
    op.create_index(op.f("ix_documents_paper_id"), "documents", ["paper_id"], unique=False)
    op.create_index(
        op.f("ix_documents_sha256_checksum"),
        "documents",
        ["sha256_checksum"],
        unique=False,
    )

    op.create_table(
        "extraction_results",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("parser_name", sa.String(length=64), nullable=False),
        sa.Column("parser_version", sa.String(length=64), nullable=False),
        sa.Column(
            "run_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column(
            "extracted_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "pages",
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extraction_results")),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_extraction_results_document_id"),
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        op.f("ix_extraction_results_document_id"),
        "extraction_results",
        ["document_id"],
        unique=False,
    )


def downgrade() -> None:
    # Reverse dependency order: extraction_results first, then documents.
    op.drop_index(op.f("ix_extraction_results_document_id"), table_name="extraction_results")
    op.drop_table("extraction_results")
    op.drop_index(op.f("ix_documents_paper_id"), table_name="documents")
    op.drop_index(op.f("ix_documents_sha256_checksum"), table_name="documents")
    op.drop_table("documents")
