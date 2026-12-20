"""PostgreSQL integration tests for the residual enqueue/delete race.

Scenario closed by ``active_provider.assert_active_provider`` (wired as the
``enqueue_guard`` of the enqueue dependency): enqueue resolves the active
configuration A and ends its read transaction; the operator then activates B
and deletes A; enqueue must not commit a ``pending`` ``translation_runs`` row
for the deleted configuration A.

The run-creation transaction now locks and re-verifies the active settings
row (``SELECT ... FOR UPDATE``) before the run INSERT, serializing it against
``activate``/``delete`` (which take the same row lock). All tests run against
the shared migrated test database (skipped when ``TEST_DATABASE_URL`` is
unset) and interleave two/three real PostgreSQL sessions deterministically:
one transaction holds the row lock while the competing operation is proven to
block, then the lock is released.
"""

import asyncio
from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from researchos.documents.translation.active_provider import (
    assert_active_provider,
    resolve_active_provider,
)
from researchos.documents.translation.crypto import LazySecretCipher, SecretCipher
from researchos.documents.translation.exceptions import (
    ActiveProviderSettingsProtectedError,
    ProviderConfigurationError,
)
from researchos.documents.translation.models import (
    TranslationProviderSettings,
    TranslationRun,
)
from researchos.documents.translation.service import TranslationService
from researchos.documents.translation.settings_repository import (
    ProviderSettingsInput,
    TranslationProviderSettingsRepository,
)
from researchos.documents.translation.settings_service import ProviderSettingsService

from .test_translation_service import _create_artifact, _create_document


@pytest.fixture
def cipher() -> SecretCipher:
    """No key is ever stored in these tests, so the lazy cipher never needs
    a master key; it satisfies the repository/service constructor contracts."""
    return LazySecretCipher()


@pytest.fixture
async def session_factory(
    migrated_test_database: str,
) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """Zero-argument session factory for the racing sessions."""
    engine = create_async_engine(migrated_test_database, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _seed_active_openai(pg_session: AsyncSession, cipher: SecretCipher) -> None:
    """Seed both registry providers with ``openai_compatible`` active."""
    repository = TranslationProviderSettingsRepository(pg_session, cipher)
    await repository.upsert(
        ProviderSettingsInput(
            provider_name="openai_compatible",
            base_url="https://api.example.test/v1",
            default_model_name="gpt-test",
        )
    )
    await repository.upsert(ProviderSettingsInput(provider_name="local_llama"))
    await repository.activate("openai_compatible")
    await pg_session.commit()


async def _run_count(pg_session: AsyncSession) -> int:
    pg_session.expire_all()
    return await pg_session.scalar(select(func.count()).select_from(TranslationRun)) or 0


async def _active_name(pg_session: AsyncSession) -> str | None:
    pg_session.expire_all()
    return await pg_session.scalar(
        select(TranslationProviderSettings.provider_name).where(
            TranslationProviderSettings.is_active.is_(True)
        )
    )


class TestEnqueueDeleteRace:
    """Enqueue creation and provider-settings delete are serialized."""

    async def test_run_refused_when_the_provider_was_switched_and_deleted(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """The exact reported scenario: A resolved, then B activated and A
        deleted; the enqueue must refuse instead of stranding a pending run.
        """
        await _seed_active_openai(pg_session, cipher)
        document = await _create_document(pg_session, "W1")
        artifact = await _create_artifact(pg_session, document, None)

        async with (
            session_factory() as session_e,
            session_factory() as session_a,
            session_factory() as session_d,
        ):
            # Enqueue phase 1: resolve the provider from active config A and
            # end the read transaction (what the enqueue dependency does).
            provider = await resolve_active_provider(session_e, cipher=cipher)
            assert provider.provider_name == "openai_compatible"

            # The operator switches to B, then deletes A (both delete guards
            # pass: A is no longer active and no run references it yet).
            repo_a = TranslationProviderSettingsRepository(session_a, cipher)
            assert await repo_a.activate("local_llama") is not None
            await session_a.commit()
            await ProviderSettingsService(session_d, cipher=cipher).delete_provider_settings(
                "openai_compatible"
            )

            # Enqueue phase 2: the locked re-verification inside the
            # run-creation transaction must refuse the stale identity.
            service = TranslationService(session_e, provider, enqueue_guard=assert_active_provider)
            with pytest.raises(ProviderConfigurationError):
                await service.enqueue_translation(document.id, artifact.id)

        # No run was committed for the deleted configuration; B stays active.
        assert await _run_count(pg_session) == 0

    async def test_delete_blocks_while_the_enqueue_creation_transaction_holds_the_lock(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """Enqueue wins: the delete blocks on the settings row lock and, once
        released, is refused because the provider is still active."""
        await _seed_active_openai(pg_session, cipher)
        document = await _create_document(pg_session, "W1")
        artifact = await _create_artifact(pg_session, document, None)

        async with (
            session_factory() as session_e,
            session_factory() as session_d,
        ):
            provider = await resolve_active_provider(session_e, cipher=cipher)
            service = TranslationService(session_e, provider, enqueue_guard=assert_active_provider)
            # The outer transaction is the enqueue's run-creation transaction:
            # the service phases join it (``_phase`` semantics) and only this
            # context commits — the same boundary the production route uses.
            async with session_e.begin():
                enqueue_task = asyncio.create_task(
                    service.enqueue_translation(document.id, artifact.id)
                )
                done, _ = await asyncio.wait({enqueue_task}, timeout=5.0)
                assert done, "enqueue did not finish inside the open transaction"
                result = await enqueue_task
                assert result.created

                # The creation transaction still holds the active-row lock;
                # the delete must block on it, not race past the guards.
                delete_task = asyncio.create_task(
                    ProviderSettingsService(session_d, cipher=cipher).delete_provider_settings(
                        "openai_compatible"
                    )
                )
                done, _ = await asyncio.wait({delete_task}, timeout=0.3)
                assert not done, "delete did not block on the enqueue's settings row lock"

            # Commit releases the lock; the delete resumes and is refused.
            with pytest.raises(ActiveProviderSettingsProtectedError):
                await delete_task

        assert await _run_count(pg_session) == 1
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_by_provider_name("openai_compatible") is not None

    async def test_enqueue_blocks_while_delete_holds_the_lock_and_then_refuses(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """Delete wins the lock: the enqueue's locked re-read blocks, and once
        the delete commits it re-evaluates against the new snapshot and
        refuses — no run row is ever created for the deleted provider.
        """
        await _seed_active_openai(pg_session, cipher)
        document = await _create_document(pg_session, "W1")
        artifact = await _create_artifact(pg_session, document, None)

        async with (
            session_factory() as session_e,
            session_factory() as session_d,
        ):
            provider = await resolve_active_provider(session_e, cipher=cipher)
            service = TranslationService(session_e, provider, enqueue_guard=assert_active_provider)

            # Uncommitted locked read: the delete transaction owns the row
            # (mirrors ``ProviderSettingsService.delete_provider_settings``).
            repo_d = TranslationProviderSettingsRepository(session_d, cipher)
            locked = await repo_d.lock_by_provider_name("openai_compatible")
            assert locked is not None and locked.is_active

            enqueue_task = asyncio.create_task(
                service.enqueue_translation(document.id, artifact.id)
            )
            done, _ = await asyncio.wait({enqueue_task}, timeout=0.3)
            assert not done, "enqueue did not block on the delete's settings row lock"

            # The delete proceeds and commits while the enqueue waits.
            assert await repo_d.delete_by_provider_name("openai_compatible") is True
            await session_d.commit()

            # The enqueue's locked re-read resumes against the new snapshot:
            # no active row remains (openai_compatible was the only active
            # provider and it was deleted) — the stale identity is refused.
            with pytest.raises(ProviderConfigurationError):
                await enqueue_task

        assert await _run_count(pg_session) == 0
        assert await _active_name(pg_session) is None
