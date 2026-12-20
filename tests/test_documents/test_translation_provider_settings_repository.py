"""PostgreSQL integration tests for the provider settings repository (T4.1).

Exercises :class:`TranslationProviderSettingsRepository` against the shared
``pg_session`` fixture (PostgreSQL only, no SQLite). The central security
assertion: the plaintext API key never reaches the database — only the Fernet
ciphertext column does, and it round-trips back to the exact ``SecretStr``
through the injected cipher.
"""

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.translation.crypto import SecretCipher, generate_master_key
from researchos.documents.translation.settings_repository import (
    ProviderSettingsInput,
    TranslationProviderSettingsRepository,
)

_PLAINTEXT_KEY = "sk-super-secret-provider-key-9f3"


@pytest.fixture
def cipher() -> SecretCipher:
    return SecretCipher(generate_master_key())


@pytest.fixture
def repo(pg_session: AsyncSession, cipher: SecretCipher) -> TranslationProviderSettingsRepository:
    return TranslationProviderSettingsRepository(pg_session, cipher)


def _input(**overrides: object) -> ProviderSettingsInput:
    kwargs: dict[str, object] = {
        "provider_name": "openai_compatible",
        "base_url": "https://api.example.test/v1",
        "default_model_name": "gpt-test",
        "timeout_seconds": 45.0,
        "api_key": SecretStr(_PLAINTEXT_KEY),
    }
    kwargs.update(overrides)
    return ProviderSettingsInput(**kwargs)


class TestProviderSettingsRepository:
    async def test_upsert_inserts_and_stores_only_ciphertext(
        self, repo: TranslationProviderSettingsRepository, pg_session: AsyncSession
    ) -> None:
        row = await repo.upsert(_input())
        await pg_session.commit()
        assert row.id is not None
        assert row.provider_name == "openai_compatible"
        assert row.api_key_encrypted is not None
        # The plaintext key must never appear in the stored column.
        assert _PLAINTEXT_KEY not in row.api_key_encrypted
        stored = (
            await pg_session.execute(
                text("SELECT api_key_encrypted FROM translation_provider_settings")
            )
        ).scalar_one()
        assert _PLAINTEXT_KEY not in stored

    async def test_encrypted_key_round_trips_through_cipher(
        self,
        repo: TranslationProviderSettingsRepository,
        cipher: SecretCipher,
        pg_session: AsyncSession,
    ) -> None:
        await repo.upsert(_input())
        await pg_session.commit()
        fetched = await repo.get_by_provider_name("openai_compatible")
        assert fetched is not None
        secret = cipher.decrypt_secret(fetched.api_key_encrypted or "")
        assert isinstance(secret, SecretStr)
        assert secret.get_secret_value() == _PLAINTEXT_KEY

    async def test_upsert_replaces_existing_row(
        self, repo: TranslationProviderSettingsRepository, pg_session: AsyncSession
    ) -> None:
        first = await repo.upsert(_input())
        first_id = first.id
        await repo.upsert(
            _input(base_url="https://other.example.test/v1", api_key=SecretStr("rotated"))
        )
        await pg_session.commit()
        # Expire the identity map so the read reflects committed database
        # state, not the stale in-session object from the first upsert.
        pg_session.expire_all()
        second = await repo.get_by_provider_name("openai_compatible")
        assert second is not None
        assert second.id == first_id
        assert second.base_url == "https://other.example.test/v1"
        count = await pg_session.scalar(text("SELECT count(*) FROM translation_provider_settings"))
        assert count == 1

    async def test_upsert_without_key_clears_stored_key(
        self, repo: TranslationProviderSettingsRepository, pg_session: AsyncSession
    ) -> None:
        await repo.upsert(_input())
        await repo.upsert(_input(api_key=None))
        await pg_session.commit()
        pg_session.expire_all()
        cleared = await repo.get_by_provider_name("openai_compatible")
        assert cleared is not None
        assert cleared.api_key_encrypted is None

    async def test_getters_return_none_for_missing_rows(
        self, repo: TranslationProviderSettingsRepository
    ) -> None:
        assert await repo.get_by_provider_name("local_llama") is None
        assert await repo.get_by_id(12345) is None

    async def test_list_all_is_ordered_by_provider_name(
        self, repo: TranslationProviderSettingsRepository, pg_session: AsyncSession
    ) -> None:
        await repo.upsert(_input(provider_name="openai_compatible"))
        await repo.upsert(_input(provider_name="local_llama", api_key=None))
        await pg_session.commit()
        rows = await repo.list_all()
        assert [row.provider_name for row in rows] == ["local_llama", "openai_compatible"]

    async def test_delete_reports_whether_a_row_existed(
        self, repo: TranslationProviderSettingsRepository, pg_session: AsyncSession
    ) -> None:
        await repo.upsert(_input())
        await pg_session.commit()
        assert await repo.delete_by_provider_name("openai_compatible") is True
        assert await repo.delete_by_provider_name("openai_compatible") is False
        assert await repo.get_by_provider_name("openai_compatible") is None

    @pytest.mark.parametrize("timeout", [0, -1.0])
    async def test_nonpositive_timeout_rejected_before_sql(
        self, repo: TranslationProviderSettingsRepository, timeout: float
    ) -> None:
        with pytest.raises(ValueError, match="timeout_seconds"):
            await repo.upsert(_input(timeout_seconds=timeout))


class TestPreserveApiKey:
    """T4.2-A regression: an unchanged key survives updates without any cipher."""

    async def test_preserve_keeps_stored_ciphertext_byte_identical(
        self,
        repo: TranslationProviderSettingsRepository,
        cipher: SecretCipher,
        pg_session: AsyncSession,
    ) -> None:
        first = await repo.upsert(_input())
        stored_token = first.api_key_encrypted
        assert stored_token is not None

        # Update every other field with the key preserved: the stored token
        # must stay byte-for-byte identical (no decrypt/re-encrypt).
        await repo.upsert(
            _input(
                base_url="https://other.example.test/v1",
                default_model_name="gpt-other",
                timeout_seconds=90.0,
                api_key=None,
                preserve_api_key=True,
            )
        )
        await pg_session.commit()
        pg_session.expire_all()
        second = await repo.get_by_provider_name("openai_compatible")
        assert second is not None
        assert second.base_url == "https://other.example.test/v1"
        assert second.default_model_name == "gpt-other"
        assert second.timeout_seconds == 90.0
        assert second.api_key_encrypted == stored_token
        assert cipher.decrypt_secret(stored_token).get_secret_value() == _PLAINTEXT_KEY

    async def test_preserve_on_insert_stores_no_key(
        self, repo: TranslationProviderSettingsRepository, pg_session: AsyncSession
    ) -> None:
        row = await repo.upsert(_input(api_key=None, preserve_api_key=True))
        await pg_session.commit()
        assert row.api_key_encrypted is None

    async def test_api_key_and_preserve_are_mutually_exclusive(
        self, repo: TranslationProviderSettingsRepository
    ) -> None:
        with pytest.raises(ValueError, match="mutually exclusive"):
            await repo.upsert(_input(preserve_api_key=True))
