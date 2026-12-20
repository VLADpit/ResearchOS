"""create translation provider settings table

Revision ID: 0011_provider_settings
Revises: 0010_visual_assets
Create Date: 2026-12-19 12:00:00.000000

Task T4.1: persisted translation provider settings
(``docs/translation_design.md`` §8.2.1 as amended: secrets may be persisted
only in encrypted form). ``translation_provider_settings`` holds one row per
provider with runtime material (base URL, default model, timeout) and the
API key as a Fernet ciphertext token in ``api_key_encrypted``; the encryption
master key is never stored in this database (environment variable or
Windows DPAPI-protected file — see ``translation/crypto.py``).

The table is purely additive with no foreign keys in either direction, so
existing ``translation_runs`` rows and their frozen provider identity are
untouched. ``provider_name`` is unique: exactly one settings row per provider.

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column. The downgrade is fully
reversible: it drops the table with all its constraints.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0011_provider_settings"
down_revision: Union[str, None] = "0010_visual_assets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "translation_provider_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider_name", sa.String(length=64), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=True),
        sa.Column("default_model_name", sa.String(length=128), nullable=True),
        sa.Column(
            "timeout_seconds",
            sa.Float(),
            nullable=False,
            server_default="60",
        ),
        # Fernet ciphertext token only; plaintext keys must never reach this
        # column (§8.2.1 as amended by Task T4.1).
        sa.Column("api_key_encrypted", sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_translation_provider_settings")),
        sa.UniqueConstraint(
            "provider_name",
            name="uq_translation_provider_settings_provider_name",
        ),
        sa.CheckConstraint(
            "timeout_seconds > 0",
            name="ck_translation_provider_settings_timeout_positive",
        ),
    )


def downgrade() -> None:
    op.drop_table("translation_provider_settings")
