"""Tests for the persisted provider settings model (Task T4.1).

Two layers of coverage, mirroring ``test_translation_models.py``:

- pure metadata tests asserting that ``Base.metadata`` carries exactly the
  columns, the unique provider constraint and the timeout CHECK required by
  the approved §8.2.1 amendment, and that the table has **no foreign keys**
  in either direction (compatibility with existing ``translation_runs``);
- PostgreSQL integration tests (``pg_session`` fixture) exercising the real
  migration ``0011_provider_settings`` constraints against real rows.
"""

import pytest
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.core.database import Base
from researchos.documents.translation.models import TranslationProviderSettings


def _constraint_names(table_name: str, kind: type) -> set[str]:
    """Return the names of all constraints of one metadata table of *kind*."""
    return {
        constraint.name
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, kind) and constraint.name is not None
    }


class TestProviderSettingsMetadata:
    def test_metadata_contains_settings_table(self) -> None:
        tables = Base.metadata.tables
        assert "translation_provider_settings" in tables
        assert TranslationProviderSettings.__tablename__ == "translation_provider_settings"

    def test_provider_settings_columns(self) -> None:
        columns = set(Base.metadata.tables["translation_provider_settings"].columns.keys())
        assert columns == {
            "id",
            "provider_name",
            "base_url",
            "default_model_name",
            "timeout_seconds",
            "api_key_encrypted",
            # Task T4.2-B: persisted active-provider selection.
            "is_active",
            "created_at",
            "updated_at",
        }

    def test_provider_settings_single_active_index(self) -> None:
        """Task T4.2-B: at most one active row, enforced by a partial unique
        index covering exactly the active rows."""
        indexes = {
            index.name: index
            for index in Base.metadata.tables["translation_provider_settings"].indexes
        }
        assert "uq_translation_provider_settings_single_active" in indexes
        index = indexes["uq_translation_provider_settings_single_active"]
        assert index.unique is True
        assert [column.name for column in index.columns] == ["is_active"]
        assert index.dialect_options["postgresql"]["where"] is not None

    def test_provider_settings_constraints(self) -> None:
        assert _constraint_names("translation_provider_settings", UniqueConstraint) == {
            "uq_translation_provider_settings_provider_name"
        }
        assert _constraint_names("translation_provider_settings", CheckConstraint) == {
            "ck_translation_provider_settings_timeout_positive"
        }

    def test_provider_settings_has_no_foreign_keys(self) -> None:
        """Compatibility: the table never references runs, and no run table
        references settings — the additive store cannot break existing rows."""
        assert _constraint_names("translation_provider_settings", ForeignKeyConstraint) == set()
        for table_name in ("translation_runs", "translated_segments"):
            referenced = {
                element.column.table.name
                for constraint in Base.metadata.tables[table_name].constraints
                if isinstance(constraint, ForeignKeyConstraint)
                for element in constraint.elements
            }
            assert "translation_provider_settings" not in referenced


class TestProviderSettingsConstraintsOnPg:
    async def test_insert_row_with_encrypted_key(self, pg_session: AsyncSession) -> None:
        pg_session.add(
            TranslationProviderSettings(
                provider_name="openai_compatible",
                base_url="https://api.example.test/v1",
                default_model_name="gpt-test",
                timeout_seconds=45.0,
                api_key_encrypted="gAAAAA-ciphertext-token",
            )
        )
        await pg_session.commit()
        stored = (
            await pg_session.execute(
                text("SELECT api_key_encrypted FROM translation_provider_settings")
            )
        ).scalar_one()
        assert stored == "gAAAAA-ciphertext-token"

    async def test_duplicate_provider_name_rejected(self, pg_session: AsyncSession) -> None:
        pg_session.add(TranslationProviderSettings(provider_name="local_llama"))
        await pg_session.commit()
        pg_session.add(TranslationProviderSettings(provider_name="local_llama"))
        with pytest.raises(IntegrityError):
            await pg_session.commit()

    @pytest.mark.parametrize("timeout", [0, -1.5])
    async def test_nonpositive_timeout_rejected(
        self, pg_session: AsyncSession, timeout: float
    ) -> None:
        pg_session.add(
            TranslationProviderSettings(provider_name="openai_compatible", timeout_seconds=timeout)
        )
        with pytest.raises(IntegrityError):
            await pg_session.commit()

    async def test_second_active_provider_rejected(self, pg_session: AsyncSession) -> None:
        """The partial unique index — not application logic — rejects a
        second active provider row (Task T4.2-B)."""
        pg_session.add(
            TranslationProviderSettings(provider_name="openai_compatible", is_active=True)
        )
        await pg_session.commit()
        pg_session.add(TranslationProviderSettings(provider_name="local_llama", is_active=True))
        with pytest.raises(IntegrityError):
            await pg_session.commit()

    async def test_nullable_runtime_fields(self, pg_session: AsyncSession) -> None:
        """A key-less provider (e.g. loopback) stores NULLs for all runtime
        material and takes the timeout server default."""
        pg_session.add(TranslationProviderSettings(provider_name="local_llama"))
        await pg_session.commit()
        row = (
            await pg_session.execute(
                text(
                    "SELECT base_url, default_model_name, api_key_encrypted, "
                    "timeout_seconds FROM translation_provider_settings"
                )
            )
        ).one()
        assert row[0] is None
        assert row[1] is None
        assert row[2] is None
        assert float(row[3]) == 60.0
