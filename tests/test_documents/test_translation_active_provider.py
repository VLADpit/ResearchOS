"""Tests for the DB-driven active provider selection (Task T4.2-B).

Covers the persisted active-provider mechanism end to end on the shared
PostgreSQL test database (skipped when ``TEST_DATABASE_URL`` is unset):

- the repository primitives that store the active choice (``get_active`` /
  ``activate``);
- ``resolve_active_provider``: the enqueue provider is built exclusively
  from the stored settings of the persisted active provider (base URL,
  decrypted key, timeout, model) — no ``LOCAL_TRANSLATION_ENABLED`` and no
  environment fallback for ``openai_compatible``;
- the enqueue dependency: a missing or invalid active configuration answers
  503 **without creating any run row** (no hung pending runs);
- the worker: it reads the run provider's runtime config from the database
  at claim time, commits the transaction before decryption/construction and
  before any provider call, keeps the run's frozen identity untouched and
  fails runs whose stored configuration is absent;
- secret hygiene: the plaintext key and the ciphertext never reach logs or
  run rows.

No test touches the network: providers are fakes or constructed but never
called, the local provider is never spawned (the manager is only built).
"""

import logging
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from researchos.api.deps import get_session
from researchos.core.config import Settings
from researchos.documents.translation import providers as providers_pkg
from researchos.documents.translation.active_provider import (
    decrypt_api_key,
    get_active_provider_name,
    resolve_active_provider,
)
from researchos.documents.translation.crypto import SecretCipher, generate_master_key
from researchos.documents.translation.exceptions import ProviderConfigurationError
from researchos.documents.translation.models import TranslationProviderSettings, TranslationRun
from researchos.documents.translation.providers import (
    LOCAL_MODEL_NAME,
    PROMPT_TEMPLATE_VERSION,
    LocalLlamaServerTranslationProvider,
    OpenAICompatibleTranslationProvider,
    ProviderRuntimeConfig,
)
from researchos.documents.translation.service import TranslationService
from researchos.documents.translation.settings_repository import (
    ProviderSettingsInput,
    TranslationProviderSettingsRepository,
)
from researchos.documents.translation.worker import TranslationWorker
from researchos.main import create_app

from .test_translation_service import (
    FakeTranslationProvider,
    _create_artifact,
    _create_document,
)
from .test_translation_worker import (
    TrackingSessionFactory,
    TransactionCheckingProvider,
    _fetch_run,
    _run_one_attempt,
)

_TEST_BASE_URL = "https://api.example.test/v1"
_TEST_MODEL = "gpt-test"
_TEST_KEY = "sk-***"
_TRANSLATE_URL = "/api/v1/documents/{doc}/structured-extractions/{extr}/translate"


class IdentityProvider(FakeTranslationProvider):
    """Fake provider carrying a configurable frozen generation identity.

    Used to enqueue runs whose ``(provider_name, provider_version,
    model_name)`` matches a real registry identity without ever calling a
    network endpoint.
    """

    def __init__(self, name: str, version: str, model: str) -> None:
        super().__init__()
        self._name = name
        self._version = version
        self._model = model

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def provider_version(self) -> str:
        return self._version

    @property
    def model_name(self) -> str:
        return self._model

    def generation_params(self) -> dict[str, Any]:
        return {
            "model": self._model,
            "temperature": 0.0,
            "response_format": "json_object",
            "prompt_template_version": PROMPT_TEMPLATE_VERSION,
        }


class CapturingFactory:
    """Worker provider factory recording every resolution call."""

    def __init__(self, provider: FakeTranslationProvider) -> None:
        self.provider = provider
        self.calls: list[tuple[str, str, str, dict[str, Any], ProviderRuntimeConfig | None]] = []

    def __call__(
        self,
        name: str,
        version: str,
        model: str,
        params: Any,
        runtime: ProviderRuntimeConfig | None,
    ) -> FakeTranslationProvider:
        self.calls.append((name, version, model, dict(params), runtime))
        return self.provider


@pytest.fixture
async def session_factory(
    migrated_test_database: str,
) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """Zero-argument async session factory on the migrated test DB."""
    engine = create_async_engine(migrated_test_database, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
def master_key() -> str:
    return generate_master_key()


@pytest.fixture
def cipher(master_key: str) -> SecretCipher:
    return SecretCipher(master_key)


async def _seed_openai_settings(
    pg_session: AsyncSession,
    cipher: SecretCipher,
    *,
    base_url: str | None = _TEST_BASE_URL,
    model: str | None = _TEST_MODEL,
    timeout: float = 30.0,
    with_key: bool = True,
    activate: bool = True,
) -> None:
    repository = TranslationProviderSettingsRepository(pg_session, cipher)
    await repository.upsert(
        ProviderSettingsInput(
            provider_name="openai_compatible",
            base_url=base_url,
            default_model_name=model,
            timeout_seconds=timeout,
            api_key=SecretStr(_TEST_KEY) if with_key else None,
        )
    )
    if activate:
        await repository.activate("openai_compatible")
    await pg_session.commit()


async def _count_runs(pg_session: AsyncSession, source_extraction_id: int) -> int:
    return (
        await pg_session.scalar(
            select(func.count())
            .select_from(TranslationRun)
            .where(TranslationRun.source_extraction_id == source_extraction_id)
        )
    ) or 0


class TestActiveProviderRepository:
    async def test_get_active_returns_none_without_any_activation(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        await _seed_openai_settings(pg_session, cipher, activate=False)
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.get_active() is None
        assert await get_active_provider_name(pg_session) is None

    async def test_activate_moves_the_choice_between_providers(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        await _seed_openai_settings(pg_session, cipher)
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        await repository.upsert(ProviderSettingsInput(provider_name="local_llama"))
        await pg_session.commit()

        assert await get_active_provider_name(pg_session) == "openai_compatible"
        row = await repository.activate("local_llama")
        await pg_session.commit()
        assert row is not None and row.is_active is True
        assert await get_active_provider_name(pg_session) == "local_llama"
        # Exactly one row is active: the previous choice was deactivated.
        actives = (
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
        assert list(actives) == ["local_llama"]

    async def test_activate_unknown_provider_returns_none(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        assert await repository.activate("ghost") is None
        await pg_session.commit()


class TestDecryptApiKey:
    def test_none_passes_through(self, cipher: SecretCipher) -> None:
        assert decrypt_api_key(None, cipher=cipher) is None

    def test_round_trip(self, cipher: SecretCipher) -> None:
        token = cipher.encrypt_secret(SecretStr(_TEST_KEY))
        assert decrypt_api_key(token, cipher=cipher).get_secret_value() == _TEST_KEY

    def test_wrong_master_key_is_a_configuration_error_without_secrets(
        self, cipher: SecretCipher
    ) -> None:
        token = cipher.encrypt_secret(SecretStr(_TEST_KEY))
        foreign = SecretCipher(generate_master_key())
        with pytest.raises(ProviderConfigurationError) as excinfo:
            decrypt_api_key(token, cipher=foreign)
        message = str(excinfo.value)
        assert _TEST_KEY not in message
        assert token not in message


class TestResolveActiveProvider:
    async def test_without_active_provider_raises(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        await _seed_openai_settings(pg_session, cipher, activate=False)
        with pytest.raises(ProviderConfigurationError):
            await resolve_active_provider(pg_session, cipher=cipher)

    async def test_openai_provider_is_built_from_stored_settings(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        await _seed_openai_settings(pg_session, cipher, timeout=42.0)
        provider = await resolve_active_provider(pg_session, cipher=cipher)
        assert isinstance(provider, OpenAICompatibleTranslationProvider)
        assert provider.provider_name == "openai_compatible"
        assert provider.model_name == _TEST_MODEL
        # The stored runtime material reaches the provider instance.
        assert provider._base_url == _TEST_BASE_URL
        assert provider._api_key == _TEST_KEY
        await provider.aclose()

    async def test_openai_keyless_row_never_falls_back_to_env(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from researchos.core.config import get_settings

        monkeypatch.setenv("TRANSLATION_PROVIDER_API_KEY", "sk-***")
        monkeypatch.setenv("TRANSLATION_PROVIDER_BASE_URL", "https://env.example.test/v1")
        monkeypatch.setenv("TRANSLATION_PROVIDER_MODEL", "env-model")
        get_settings.cache_clear()
        try:
            await _seed_openai_settings(pg_session, cipher, with_key=False)
            provider = await resolve_active_provider(pg_session, cipher=cipher)
            assert isinstance(provider, OpenAICompatibleTranslationProvider)
            # The stored settings win: the ambient key/URL/model are ignored.
            assert provider._api_key == ""
            assert provider._base_url == _TEST_BASE_URL
            assert provider.model_name == _TEST_MODEL
            await provider.aclose()
        finally:
            get_settings.cache_clear()

    async def test_incomplete_openai_row_raises(
        self, pg_session: AsyncSession, cipher: SecretCipher
    ) -> None:
        await _seed_openai_settings(pg_session, cipher, base_url=None)
        with pytest.raises(ProviderConfigurationError):
            await resolve_active_provider(pg_session, cipher=cipher)

        await _seed_openai_settings(pg_session, cipher, model=None)
        with pytest.raises(ProviderConfigurationError):
            await resolve_active_provider(pg_session, cipher=cipher)

    async def test_local_provider_keeps_its_existing_mechanism(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
    ) -> None:
        server = tmp_path / "llama-server.exe"
        model = tmp_path / "Qwen3-1.7B-Q8_0.gguf"
        server.write_bytes(b"stub")
        model.write_bytes(b"stub")
        settings = Settings(
            local_translation_enabled=True,
            local_translation_server_path=server,
            local_translation_model_path=model,
        )
        local_module = providers_pkg.local_llama
        monkeypatch.setattr(local_module, "get_settings", lambda: settings)
        # Isolate the process-wide manager singleton for this test only.
        monkeypatch.setattr(local_module, "_manager", None)

        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        await repository.upsert(
            ProviderSettingsInput(provider_name="local_llama", default_model_name=LOCAL_MODEL_NAME)
        )
        await repository.activate("local_llama")
        await pg_session.commit()

        provider = await resolve_active_provider(pg_session, cipher=cipher)
        assert isinstance(provider, LocalLlamaServerTranslationProvider)
        # The frozen checkpoint identity is used, never a stored model name.
        assert provider.model_name == LOCAL_MODEL_NAME
        manager = local_module._manager
        assert manager is not None
        await manager.stop()

    async def test_local_provider_disabled_stays_blocked(
        self,
        pg_session: AsyncSession,
        cipher: SecretCipher,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        local_module = providers_pkg.local_llama
        monkeypatch.setattr(local_module, "get_settings", lambda: Settings())

        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        await repository.upsert(
            ProviderSettingsInput(provider_name="local_llama", default_model_name=LOCAL_MODEL_NAME)
        )
        await repository.activate("local_llama")
        await pg_session.commit()

        with pytest.raises(ProviderConfigurationError):
            await resolve_active_provider(pg_session, cipher=cipher)


class TestEnqueueDependency:
    """The real ``POST .../translate`` enqueue path with the real dependency."""

    @pytest.fixture
    async def enqueue_client(
        self, migrated_test_database: str
    ) -> AsyncGenerator[tuple[AsyncClient, AsyncSession], None]:
        engine = create_async_engine(migrated_test_database, poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        app = create_app()

        async def override_get_session() -> AsyncGenerator[AsyncSession, None]:
            async with factory() as session:
                yield session

        app.dependency_overrides[get_session] = override_get_session
        # The helper session is owned by the fixture: it must be closed
        # before the engine is disposed, or its open read transaction would
        # block the next test's table TRUNCATE.
        async with (
            factory() as helper,
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            yield client, helper
        app.dependency_overrides.clear()
        await engine.dispose()

    async def test_missing_active_configuration_answers_503_without_a_run(
        self,
        enqueue_client: tuple[AsyncClient, AsyncSession],
        pg_session: AsyncSession,
        cipher: SecretCipher,
    ) -> None:
        client, _ = enqueue_client
        document = await _create_document(pg_session, "W1")
        artifact = await _create_artifact(pg_session, document, None)
        # No provider is active at all: enqueue must fail before any row.
        response = await client.post(
            _TRANSLATE_URL.format(doc=document.id, extr=artifact.id), json={}
        )
        assert response.status_code == 503
        assert await _count_runs(pg_session, artifact.source_extraction_id) == 0

    async def test_enqueue_uses_the_active_stored_configuration(
        self,
        enqueue_client: tuple[AsyncClient, AsyncSession],
        pg_session: AsyncSession,
        cipher: SecretCipher,
        master_key: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client, _ = enqueue_client
        # The real dependency resolves the master key from the environment.
        monkeypatch.setenv("TRANSLATION_SETTINGS_MASTER_KEY", master_key)
        await _seed_openai_settings(pg_session, cipher)
        document = await _create_document(pg_session, "W1")
        artifact = await _create_artifact(pg_session, document, None)

        response = await client.post(
            _TRANSLATE_URL.format(doc=document.id, extr=artifact.id), json={}
        )
        assert response.status_code == 202
        run = response.json()["run"]
        # The run's generation identity comes from the DB, not from env.
        assert run["provider_name"] == "openai_compatible"
        assert run["provider_version"] == "1.0.0"
        assert run["model_name"] == _TEST_MODEL
        stored = await pg_session.get(TranslationRun, run["id"])
        assert stored is not None
        assert stored.provider_params["prompt_template_version"] == PROMPT_TEMPLATE_VERSION
        # Secrets never enter the run row: only the non-secret snapshot.
        assert _TEST_KEY not in str(stored.provider_params)
        assert await _count_runs(pg_session, artifact.source_extraction_id) == 1

    async def test_settings_change_steers_fresh_enqueues_only(
        self,
        enqueue_client: tuple[AsyncClient, AsyncSession],
        pg_session: AsyncSession,
        cipher: SecretCipher,
        master_key: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client, _ = enqueue_client
        monkeypatch.setenv("TRANSLATION_SETTINGS_MASTER_KEY", master_key)
        await _seed_openai_settings(pg_session, cipher)
        document = await _create_document(pg_session, "W1")
        artifact = await _create_artifact(pg_session, document, None)
        url = _TRANSLATE_URL.format(doc=document.id, extr=artifact.id)

        first = await client.post(url, json={})
        first_run_id = first.json()["run"]["id"]
        # The operator changes the stored model; the active row stays active
        # (upsert never touches ``is_active``).
        await _seed_openai_settings(pg_session, cipher, model="gpt-new")
        second = await client.post(url, json={})

        assert first.status_code == 202
        assert second.status_code == 202
        assert second.json()["run"]["model_name"] == "gpt-new"
        assert second.json()["run"]["id"] != first_run_id
        # The old queued run keeps its frozen identity untouched (T4.2-B req 6).
        old = await _fetch_run(pg_session, first_run_id)
        assert old.provider_name == "openai_compatible"
        assert old.provider_version == "1.0.0"
        assert old.model_name == _TEST_MODEL
        assert old.status == "pending"


def _make_worker(
    factory: Any,
    provider: FakeTranslationProvider,
    cipher: SecretCipher | None = None,
    **overrides: Any,
) -> TranslationWorker:
    """Worker with test-friendly defaults; the provider factory is injected."""
    defaults: dict[str, Any] = {
        "session_factory": factory,
        "provider_factory": CapturingFactory(provider),
        "poll_interval_seconds": 5.0,
        "lease_duration_seconds": 60.0,
        "heartbeat_interval_seconds": 5.0,
        "max_attempts": 3,
        "drain_timeout_seconds": 0.2,
    }
    if cipher is not None:
        defaults["cipher"] = cipher
    defaults.update(overrides)
    return TranslationWorker(**defaults)


async def _enqueue_identity_run(
    pg_session: AsyncSession,
    name: str,
    version: str,
    model: str,
    external_id: str = "W1",
) -> int:
    """Enqueue a pending run carrying the given frozen generation identity."""
    provider = IdentityProvider(name, version, model)
    document = await _create_document(pg_session, external_id)
    artifact = await _create_artifact(pg_session, document, None)
    service = TranslationService(pg_session, provider)
    result = await service.enqueue_translation(document.id, artifact.id)
    return result.run_id


class TestWorkerRuntimeConfig:
    async def test_openai_run_receives_the_stored_runtime_config(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: SecretCipher,
    ) -> None:
        await _seed_openai_settings(pg_session, cipher, timeout=42.0)
        run_id = await _enqueue_identity_run(pg_session, "openai_compatible", "1.0.0", _TEST_MODEL)
        fake = FakeTranslationProvider()
        factory = CapturingFactory(fake)
        worker = _make_worker(session_factory, fake, cipher=cipher, provider_factory=factory)

        await _run_one_attempt(worker)

        assert len(factory.calls) == 1
        name, version, model, params, runtime = factory.calls[0]
        assert (name, version, model) == ("openai_compatible", "1.0.0", _TEST_MODEL)
        assert params["prompt_template_version"] == PROMPT_TEMPLATE_VERSION
        assert runtime is not None
        assert runtime.base_url == _TEST_BASE_URL
        assert runtime.timeout_seconds == 42.0
        assert runtime.api_key is not None
        assert runtime.api_key.get_secret_value() == _TEST_KEY
        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"

    async def test_openai_run_without_settings_row_fails_configuration(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        # The default factory (resolve_provider) is used: no stored settings
        # row means no runtime material and a terminal configuration error.
        run_id = await _enqueue_identity_run(pg_session, "openai_compatible", "1.0.0", _TEST_MODEL)
        worker = TranslationWorker(
            session_factory=session_factory,
            lease_duration_seconds=60.0,
            heartbeat_interval_seconds=5.0,
            drain_timeout_seconds=0.2,
        )

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"
        assert run.error_code == "provider_configuration"
        assert run.attempts == 1
        # Non-retryable: never rescheduled, never claimed again.
        await worker._dispatch_pass()
        assert worker._active == {}

    async def test_local_run_resolves_through_the_existing_mechanism(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: SecretCipher,
    ) -> None:
        # A stored local_llama row exists but LOCAL_TRANSLATION_ENABLED stays
        # off: the default factory must still refuse to serve the run.
        repository = TranslationProviderSettingsRepository(pg_session, cipher)
        await repository.upsert(
            ProviderSettingsInput(provider_name="local_llama", default_model_name=LOCAL_MODEL_NAME)
        )
        await pg_session.commit()
        run_id = await _enqueue_identity_run(pg_session, "local_llama", "1.0.0", LOCAL_MODEL_NAME)
        worker = TranslationWorker(
            session_factory=session_factory,
            lease_duration_seconds=60.0,
            heartbeat_interval_seconds=5.0,
            drain_timeout_seconds=0.2,
        )

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "failed"
        assert run.error_code == "provider_configuration"

    async def test_queued_run_picks_up_changed_settings_without_identity_change(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: SecretCipher,
    ) -> None:
        await _seed_openai_settings(pg_session, cipher)
        run_id = await _enqueue_identity_run(pg_session, "openai_compatible", "1.0.0", _TEST_MODEL)
        # The operator changes the endpoint material while the run waits.
        await _seed_openai_settings(
            pg_session, cipher, base_url="https://api2.example.test/v1", timeout=99.0
        )
        fake = FakeTranslationProvider()
        factory = CapturingFactory(fake)
        worker = _make_worker(session_factory, fake, cipher=cipher, provider_factory=factory)

        await _run_one_attempt(worker)

        _, _, model, _, runtime = factory.calls[0]
        assert runtime is not None
        assert runtime.base_url == "https://api2.example.test/v1"
        assert runtime.timeout_seconds == 99.0
        # The run's frozen identity was never rewritten (T4.2-B req 6).
        assert model == _TEST_MODEL
        run = await _fetch_run(pg_session, run_id)
        assert run.provider_name == "openai_compatible"
        assert run.provider_version == "1.0.0"
        assert run.model_name == _TEST_MODEL
        assert run.status == "completed"

    async def test_no_database_transaction_is_open_during_provider_calls(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: SecretCipher,
    ) -> None:
        await _seed_openai_settings(pg_session, cipher)
        tracker = TrackingSessionFactory(session_factory)
        provider = TransactionCheckingProvider(tracker)
        run_id = await _enqueue_identity_run(pg_session, "openai_compatible", "1.0.0", _TEST_MODEL)
        factory = CapturingFactory(provider)
        worker = _make_worker(tracker, provider, cipher=cipher, provider_factory=factory)

        await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        assert len(provider.calls) == 5
        assert tracker.sessions

    async def test_stored_secrets_never_reach_logs_or_run_rows(
        self,
        pg_session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: SecretCipher,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await _seed_openai_settings(pg_session, cipher)
        run_id = await _enqueue_identity_run(pg_session, "openai_compatible", "1.0.0", _TEST_MODEL)
        fake = FakeTranslationProvider()
        worker = _make_worker(session_factory, fake, cipher=cipher)
        token = cipher.encrypt_secret(SecretStr(_TEST_KEY))

        with caplog.at_level(logging.INFO):
            await _run_one_attempt(worker)

        run = await _fetch_run(pg_session, run_id)
        assert run.status == "completed"
        assert _TEST_KEY not in caplog.text
        assert token not in caplog.text
        assert _TEST_KEY not in str(run.provider_params)
