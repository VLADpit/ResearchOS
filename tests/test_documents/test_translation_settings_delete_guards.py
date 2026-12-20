"""PostgreSQL integration tests for the T4.2-B deletion guards and races.

Covers the two protections ``ProviderSettingsService.delete_provider_settings``
must provide (audit task T4.2-B):

1. a provider whose settings queued (``pending``) or running (``processing``)
   ``translation_runs`` still reference cannot be deleted (HTTP 409 with a
   safe fixed message); terminal runs never block the delete;
2. concurrent ``activate``/``delete`` operations on the same settings row
   cannot produce a "no active provider" state: the delete holds a
   ``SELECT ... FOR UPDATE`` row lock while its guards run, so a concurrent
   activation either wins first (delete then sees ``is_active=true`` and is
   refused) or blocks until the delete commits (activation then matches no
   row and fails). The partial unique index keeps exactly one active row.

All tests run against the shared migrated test database (skipped when
``TEST_DATABASE_URL`` is unset). Concurrency is tested deterministically by
interleaving two real PostgreSQL sessions: one transaction holds the row lock
while the other operation is proven to block, then the lock is released.
"""

import asyncio
from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from researchos.api.deps import get_session
from researchos.documents.translation.crypto import SecretCipher, generate_master_key
from researchos.documents.translation.exceptions import (
    ActiveProviderSettingsProtectedError,
    ProviderSettingsInUseError,
)
from researchos.documents.translation.models import (
    TranslationProviderSettings,
    TranslationRun,
    TranslationRunStatus,
)
from researchos.documents.translation.settings_repository import (
    ProviderSettingsInput,
    TranslationProviderSettingsRepository,
)
from researchos.documents.translation.settings_service import ProviderSettingsService
from researchos.main import create_app

from .test_translation_service import _create_artifact, _create_document

_IN_USE_DETAIL = (
    "Translation provider settings cannot be deleted while pending or "
    "processing translation runs reference the provider."
)
_PROVIDERS_URL = "/api/v1/documents/translation/providers"


@pytest.fixture
def cipher() -> SecretCipher:
    return SecretCipher(generate_master_key())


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


async def _seed_providers(
    pg_session: AsyncSession,
    cipher: SecretCipher,
    *,
    activate: str | None = "local_llama",
) -> None:
    """Seed both registry providers; *activate* picks the active one (if any)."""
    repository = TranslationProviderSettingsRepository(pg_session, cipher)
    await repository.upsert(
        ProviderSettingsInput(
            provider_name="openai_compatible",
            base_url="https://api.example.test/v1",
            default_model_name="gpt-test",
        )
    )
    await repository.upsert(ProviderSettingsInput(provider_name="local_llama"))
    if activate is not None:
        await repository.activate(activate)
    await pg_session.commit()


async def _insert_run(
    pg_session: AsyncSession,
    provider_name: str,
    status: TranslationRunStatus,
    external_id: str = "W1",
) -> int:
    """Insert one run row for the provider with the given lifecycle status."""
    document = await _create_document(pg_session, external_id)
    artifact = await _create_artifact(pg_session, document, None)
    run = TranslationRun(
        source_extraction_id=artifact.id,
        provider_name=provider_name,
        provider_version="1.0.0",
        model_name="gpt-test",
        input_sha256="a" * 64,
        glossary_sha256="b" * 64,
        provider_params_sha256="c" * 64,
        segment_count=1,
        status=status.value,
    )
    pg_session.add(run)
    await pg_session.commit()
    assert run.id is not None
    return run.id


async def _active_names(pg_session: AsyncSession) -> list[str]:
    pg_session.expire_all()
    rows = (
        (
            await pg_session.execute(
                select(TranslationProviderSettings.provider_name).where(
                    TranslationProviderSettings.is_active.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


class TestDeleteGuardActiveRuns:
    """The provider of queued/running runs cannot lose its settings row."""

    @pytest.mark.parametrize(
        "status",
        [TranslationRunStatus.PENDING, TranslationRunStatus.PROCESSING],
    )
    async def test_delete_refused_while_runs_are_non_terminal(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        status: TranslationRunStatus,
    ) -> None:
        await _seed_providers(pg_session, cipher, activate="local_llama")
        await _insert_run(pg_session, "openai_compatible", status)
        service = ProviderSettingsService(pg_session, cipher=cipher)

        with pytest.raises(ProviderSettingsInUseError):
            await service.delete_provider_settings("openai_compatible")

        # Nothing was deleted; the queued run is untouched.
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_by_provider_name("openai_compatible") is not None
        run_status = await pg_session.scalar(
            select(TranslationRun.status).where(TranslationRun.provider_name == "openai_compatible")
        )
        assert run_status == status.value

    @pytest.mark.parametrize(
        "status",
        [TranslationRunStatus.COMPLETED, TranslationRunStatus.FAILED],
    )
    async def test_delete_allowed_when_only_terminal_runs_reference_the_provider(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        status: TranslationRunStatus,
    ) -> None:
        await _seed_providers(pg_session, cipher, activate="local_llama")
        await _insert_run(pg_session, "openai_compatible", status)
        service = ProviderSettingsService(pg_session, cipher=cipher)

        await service.delete_provider_settings("openai_compatible")

        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_by_provider_name("openai_compatible") is None
        assert await _active_names(pg_session) == ["local_llama"]

    async def test_delete_still_refuses_the_active_provider(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        await _seed_providers(pg_session, cipher, activate="openai_compatible")
        service = ProviderSettingsService(pg_session, cipher=cipher)

        with pytest.raises(ActiveProviderSettingsProtectedError):
            await service.delete_provider_settings("openai_compatible")

        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_by_provider_name("openai_compatible") is not None


class TestActivateDeleteRaces:
    """Row locking serializes activate/delete; no providerless-active state."""

    async def test_delete_blocks_while_activate_holds_the_row_lock(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        # openai_compatible starts inactive; a concurrent activation owns it.
        await _seed_providers(pg_session, cipher, activate="local_llama")

        async with session_factory() as session_a, session_factory() as session_b:
            repo_a = TranslationProviderSettingsRepository(session_a, cipher)
            # Uncommitted activation: holds the row write lock on openai.
            row = await repo_a.activate("openai_compatible")
            assert row is not None

            service_b = ProviderSettingsService(session_b, cipher=cipher)
            task = asyncio.create_task(service_b.delete_provider_settings("openai_compatible"))
            # The delete must block on the row lock, not race past the guards.
            # ``asyncio.wait`` (not ``wait_for``) proves the block without
            # cancelling the still-running task.
            done, _ = await asyncio.wait({task}, timeout=0.3)
            assert not done, "delete did not block on the concurrent activation lock"

            await session_a.commit()
            # Lock released: the delete re-reads is_active=true and refuses.
            with pytest.raises(ActiveProviderSettingsProtectedError):
                await task

        assert await _active_names(pg_session) == ["openai_compatible"]

    async def test_activate_matches_no_row_when_the_delete_commits_first(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_providers(pg_session, cipher, activate="local_llama")

        async with session_factory() as session_a, session_factory() as session_b:
            repo_b = TranslationProviderSettingsRepository(session_b, cipher)
            # Uncommitted locked read: the delete transaction owns the row.
            locked = await repo_b.lock_by_provider_name("openai_compatible")
            assert locked is not None and not locked.is_active

            repo_a = TranslationProviderSettingsRepository(session_a, cipher)
            task = asyncio.create_task(repo_a.activate("openai_compatible"))
            done, _ = await asyncio.wait({task}, timeout=0.3)
            assert not done, "activate did not block on the delete's row lock"

            # The delete proceeds and commits while activation waits.
            assert await repo_b.delete_by_provider_name("openai_compatible") is True
            await session_b.commit()

            # Activation resumes; its target update matches no row: None.
            assert await task is None

        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_by_provider_name("openai_compatible") is None
        # No corruption: the other provider keeps its active choice.
        assert await _active_names(pg_session) == ["local_llama"]

    async def test_concurrent_activates_keep_exactly_one_active_row(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_providers(pg_session, cipher, activate=None)

        async def _activate(name: str) -> None:
            async with session_factory() as session:
                repository = TranslationProviderSettingsRepository(session, cipher)
                assert await repository.activate(name) is not None
                await session.commit()

        # Row locks serialize the two transactions; neither may violate the
        # partial unique index.
        await asyncio.gather(_activate("openai_compatible"), _activate("local_llama"))

        assert len(await _active_names(pg_session)) == 1

    async def test_partial_unique_index_rejects_a_second_active_row(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        await _seed_providers(pg_session, cipher, activate="openai_compatible")

        with pytest.raises(IntegrityError):
            await pg_session.execute(
                text("UPDATE translation_provider_settings SET is_active = true")
            )
            await pg_session.commit()
        await pg_session.rollback()
        assert await _active_names(pg_session) == ["openai_compatible"]


class TestDeleteGuardApi:
    """The HTTP contract: 409 with the fixed safe message."""

    @pytest.fixture
    async def api_client(
        self, migrated_test_database: str
    ) -> AsyncGenerator[tuple[AsyncClient, AsyncSession], None]:
        engine = create_async_engine(migrated_test_database, poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        app = create_app()

        async def override_get_session() -> AsyncGenerator[AsyncSession, None]:
            async with factory() as session:
                yield session

        app.dependency_overrides[get_session] = override_get_session
        # The helper session stays open for the test body (seeding is done on
        # ``pg_session``) and is closed before the engine is disposed.
        async with (
            factory() as helper,
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            yield client, helper
        app.dependency_overrides.clear()
        await engine.dispose()

    async def test_delete_answers_409_while_a_pending_run_references_the_provider(
        self,
        api_client: tuple[AsyncClient, AsyncSession],
        pg_session: AsyncSession,
        cipher: SecretCipher,
    ) -> None:
        client, _ = api_client
        await _seed_providers(pg_session, cipher, activate="local_llama")
        await _insert_run(pg_session, "openai_compatible", TranslationRunStatus.PENDING)

        response = await client.delete(f"{_PROVIDERS_URL}/openai_compatible/config")

        assert response.status_code == 409
        assert response.json() == {"detail": _IN_USE_DETAIL}
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_by_provider_name("openai_compatible") is not None

    async def test_delete_answers_204_when_nothing_needs_the_provider(
        self,
        api_client: tuple[AsyncClient, AsyncSession],
        pg_session: AsyncSession,
        cipher: SecretCipher,
    ) -> None:
        client, _ = api_client
        await _seed_providers(pg_session, cipher, activate="local_llama")

        response = await client.delete(f"{_PROVIDERS_URL}/openai_compatible/config")

        assert response.status_code == 204
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_by_provider_name("openai_compatible") is None
