"""add persisted active translation provider selection

Revision ID: 0012_active_provider
Revises: 0011_provider_settings
Create Date: 2026-12-20 12:00:00.000000

Task T4.2-B: the active translation provider is a persisted operator choice
stored in ``translation_provider_settings.is_active`` instead of being derived
from ``LOCAL_TRANSLATION_ENABLED``. The migration is purely additive: one
non-null boolean column defaulting to ``false`` plus a partial unique index
covering exactly the active rows, so at most one provider can be active at any
time and the database — not application logic — rejects a second activation.

No existing ``translation_provider_settings`` row becomes active automatically:
after upgrading, the operator explicitly activates a configured provider via
the settings API. Existing ``translation_runs`` rows and their frozen
generation identity are untouched (the settings table has no foreign keys in
either direction).

The revision ID is intentionally short (<= 32 characters) to fit the default
``alembic_version.version_num`` VARCHAR(32) column. The downgrade is fully
reversible: it drops the index and the column.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012_active_provider"
down_revision: Union[str, None] = "0011_provider_settings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "translation_provider_settings",
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    # Single-active guard: the partial unique index covers exactly the active
    # rows, so a second active row violates it at the statement level.
    op.create_index(
        "uq_translation_provider_settings_single_active",
        "translation_provider_settings",
        ["is_active"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_translation_provider_settings_single_active",
        table_name="translation_provider_settings",
    )
    op.drop_column("translation_provider_settings", "is_active")
