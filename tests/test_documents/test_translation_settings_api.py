"""PostgreSQL integration tests for the provider settings API (Task T4.2-A).

Requires the shared TEST_DATABASE_URL infrastructure from tests/conftest.py
(skipped when unset). Every probe HTTP call goes through a fake client, every
DNS resolution through a fake resolver — no test touches the network. The
central security assertions: the plaintext API key never reaches the database
(only the Fernet ciphertext), responses carry only ``api_key_set``, and both
PUT and test-connection finish their database transactions before any network
call (asserted via the session's transaction state observed from the fake
resolver/client).
"""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import patch

import anyio
import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.api.deps import get_provider_settings_service
from researchos.core.auth import TOKEN_HEADER
from researchos.core.config import Settings, get_settings
from researchos.documents.translation.crypto import SecretCipher, generate_master_key
from researchos.documents.translation.exceptions import MasterKeyUnavailableError
from researchos.documents.translation.models import TranslationProviderSettings
from researchos.documents.translation.providers import LOCAL_MODEL_NAME
from researchos.documents.translation.settings_service import ProviderSettingsService
from researchos.main import create_app

PROVIDERS_URL = "/api/v1/documents/translation/providers"
_PUBLIC_IP = "93.184.216.34"
_TEST_KEY = "sk-***"


async def _public_resolver(host: str) -> tuple[str, ...]:
    """Fake DNS resolver answering a single globally routable address."""
    return (_PUBLIC_IP,)


class FakeResponse:
    """Minimal httpx response double."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class FakeHttpClient:
    """Probe client double recording requests and replaying a canned result.

    When *session* is provided, every ``get()`` records whether a database
    transaction was open at call time — the test-connection transaction rule
    (no open transaction during network I/O) is asserted from this record.
    """

    def __init__(
        self,
        *,
        status_code: int = 200,
        exc: BaseException | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        self._status_code = status_code
        self._exc = exc
        self._session = session
        self.requests: list[tuple[str, dict[str, str], float | None]] = []
        self.open_transactions: list[bool] = []
        self.closed = False

    async def get(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> FakeResponse:
        self.requests.append((url, dict(headers or {}), timeout))
        if self._session is not None:
            self.open_transactions.append(self._session.get_transaction() is not None)
        if self._exc is not None:
            raise self._exc
        return FakeResponse(self._status_code)

    async def aclose(self) -> None:
        self.closed = True


def _local_settings(tmp_path: Any) -> Settings:
    """Settings with local translation enabled (validator needs real files)."""
    server = tmp_path / "llama-server.exe"
    model = tmp_path / "Qwen3-1.7B-Q8_0.gguf"
    server.write_bytes(b"stub")
    model.write_bytes(b"stub")
    return Settings(
        local_translation_enabled=True,
        local_translation_server_path=server,
        local_translation_model_path=model,
    )


def _unavailable_cipher_factory() -> SecretCipher:
    """Stand-in for :meth:`SecretCipher.from_environment` without a key."""
    raise MasterKeyUnavailableError("no master key provisioned in this test")


@pytest.fixture
def build_client(
    pg_session: AsyncSession,
) -> Callable[..., tuple[ProviderSettingsService, list[FakeHttpClient], AsyncClient]]:
    """Build a fresh ASGI client wired to a service on the migrated test DB.

    Keyword knobs let each test inject the runtime settings, the cipher, the
    SSRF resolver and the canned probe result; the fake probe client records
    requests and observes the session transaction state on every call.
    """

    def build(
        *,
        settings: Settings | None = None,
        cipher: SecretCipher | None = None,
        resolver: Callable[[str], Awaitable[tuple[str, ...]]] | None = None,
        http_status: int = 200,
        http_exc: BaseException | None = None,
        default_http_client: bool = False,
    ) -> tuple[ProviderSettingsService, list[FakeHttpClient], AsyncClient]:
        clients: list[FakeHttpClient] = []

        def factory() -> FakeHttpClient:
            client = FakeHttpClient(status_code=http_status, exc=http_exc, session=pg_session)
            clients.append(client)
            return client

        service = ProviderSettingsService(
            pg_session,
            settings=settings
            if settings is not None
            else Settings(local_translation_enabled=False),
            cipher=cipher,
            url_resolver=resolver if resolver is not None else _public_resolver,
            # default_http_client exercises the production client-building
            # path (DNS pinning); every other test injects the fake client.
            http_client_factory=None if default_http_client else factory,
        )
        app = create_app()
        app.dependency_overrides[get_provider_settings_service] = lambda: service
        return (
            service,
            clients,
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test"),
        )

    return build


class TestProviderListing:
    async def test_empty_listing_reports_both_providers(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.get(PROVIDERS_URL)
        assert response.status_code == 200
        data = response.json()
        # Task T4.2-B: no provider is active until one is persisted.
        assert data["active_provider"] is None
        names = [item["provider_name"] for item in data["providers"]]
        assert names == ["openai_compatible", "local_llama"]
        for item in data["providers"]:
            assert item["configured"] is False
            assert item["is_active"] is False
            assert item["api_key_set"] is False
            assert item["base_url"] is None
            assert item["default_model_name"] is None

    async def test_listing_marks_the_persisted_active_provider(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            await client.put(f"{PROVIDERS_URL}/local_llama/config", json={})
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
            # LOCAL_TRANSLATION_ENABLED no longer drives the listing; the
            # active flag comes from the persisted choice (T4.2-B).
            activated = await client.post(f"{PROVIDERS_URL}/local_llama/activate")
            assert activated.status_code == 200
            response = await client.get(PROVIDERS_URL)
        data = response.json()
        assert data["active_provider"] == "local_llama"
        by_name = {item["provider_name"]: item for item in data["providers"]}
        assert by_name["local_llama"]["is_active"] is True
        assert by_name["openai_compatible"]["is_active"] is False


class TestProviderActivation:
    async def test_activate_unknown_provider_returns_404(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.post(f"{PROVIDERS_URL}/unknown_provider/activate")
        assert response.status_code == 404

    async def test_activate_unconfigured_provider_returns_404(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.post(f"{PROVIDERS_URL}/openai_compatible/activate")
        assert response.status_code == 404

    async def test_activate_moves_the_choice_between_providers(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            await client.put(f"{PROVIDERS_URL}/local_llama/config", json={})
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
            first = await client.post(f"{PROVIDERS_URL}/openai_compatible/activate")
            second = await client.post(f"{PROVIDERS_URL}/local_llama/activate")
            listing = await client.get(PROVIDERS_URL)
        assert first.status_code == 200
        assert first.json()["is_active"] is True
        assert second.status_code == 200
        assert second.json()["is_active"] is True
        data = listing.json()
        assert data["active_provider"] == "local_llama"
        by_name = {item["provider_name"]: item for item in data["providers"]}
        # Exactly one provider stays active after the switch.
        assert by_name["openai_compatible"]["is_active"] is False
        assert by_name["local_llama"]["is_active"] is True


class TestProviderSettingsUpsert:
    async def test_put_openai_settings_stores_only_ciphertext(
        self, build_client: Any, pg_session: AsyncSession
    ) -> None:
        cipher = SecretCipher(generate_master_key())
        _, _, client = build_client(cipher=cipher)
        body = {
            "base_url": "https://api.example.com/v1",
            "default_model_name": "gpt-4o-mini",
            "timeout_seconds": 30.0,
            "api_key": _TEST_KEY,
        }
        async with client:
            response = await client.put(f"{PROVIDERS_URL}/openai_compatible/config", json=body)
            listing = await client.get(PROVIDERS_URL)
        assert response.status_code == 200
        data = response.json()
        assert data["configured"] is True
        assert data["api_key_set"] is True
        assert data["base_url"] == "https://api.example.com/v1"
        assert data["default_model_name"] == "gpt-4o-mini"
        assert data["timeout_seconds"] == 30.0
        # The response contract never carries key material in any form.
        assert "api_key" not in data
        assert "api_key_encrypted" not in data
        listed = next(
            item
            for item in listing.json()["providers"]
            if item["provider_name"] == "openai_compatible"
        )
        assert listed["api_key_set"] is True
        # Database holds only ciphertext; it round-trips through the cipher.
        row = (
            await pg_session.execute(
                select(TranslationProviderSettings).where(
                    TranslationProviderSettings.provider_name == "openai_compatible"
                )
            )
        ).scalar_one()
        assert row.api_key_encrypted is not None
        assert _TEST_KEY not in row.api_key_encrypted
        assert cipher.decrypt_secret(row.api_key_encrypted).get_secret_value() == _TEST_KEY

    async def test_put_without_key_preserves_the_stored_key(self, build_client: Any) -> None:
        cipher = SecretCipher(generate_master_key())
        _, _, client = build_client(cipher=cipher)
        async with client:
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": _TEST_KEY,
                },
            )
            # Omitted key: everything else is replaced, the key survives.
            response = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api2.example.com/v1",
                    "default_model_name": "gpt-4o",
                },
            )
        assert response.status_code == 200
        data = response.json()
        assert data["api_key_set"] is True
        assert data["base_url"] == "https://api2.example.com/v1"

    async def test_put_empty_key_preserves_the_stored_key(self, build_client: Any) -> None:
        cipher = SecretCipher(generate_master_key())
        _, _, client = build_client(cipher=cipher)
        async with client:
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": _TEST_KEY,
                },
            )
            response = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": "",
                },
            )
        assert response.status_code == 200
        assert response.json()["api_key_set"] is True

    async def test_put_openai_requires_base_url_and_model(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            missing_url = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={"default_model_name": "gpt-4o-mini"},
            )
            missing_model = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={"base_url": "https://api.example.com/v1"},
            )
        assert missing_url.status_code == 422
        assert missing_model.status_code == 422

    @pytest.mark.parametrize("timeout", [0, -5.0, 99999.0])
    async def test_put_rejects_invalid_timeout(self, build_client: Any, timeout: float) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "timeout_seconds": timeout,
                },
            )
        assert response.status_code == 422

    async def test_put_unknown_provider_returns_404(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.put(
                f"{PROVIDERS_URL}/unknown_provider/config",
                json={"base_url": "https://api.example.com/v1"},
            )
        assert response.status_code == 404

    async def test_put_local_llama_pins_model_and_rejects_endpoints_and_keys(
        self, build_client: Any
    ) -> None:
        _, _, client = build_client()
        async with client:
            with_base_url = await client.put(
                f"{PROVIDERS_URL}/local_llama/config",
                json={"base_url": "http://example.com"},
            )
            with_key = await client.put(
                f"{PROVIDERS_URL}/local_llama/config",
                json={"api_key": _TEST_KEY},
            )
            with_foreign_model = await client.put(
                f"{PROVIDERS_URL}/local_llama/config",
                json={"default_model_name": "gpt-4o-mini"},
            )
            valid = await client.put(
                f"{PROVIDERS_URL}/local_llama/config",
                json={"timeout_seconds": 120.0},
            )
        assert with_base_url.status_code == 422
        assert with_key.status_code == 422
        assert with_foreign_model.status_code == 422
        assert valid.status_code == 200
        data = valid.json()
        assert data["default_model_name"] == LOCAL_MODEL_NAME
        assert data["base_url"] is None
        assert data["api_key_set"] is False


class TestSsrfProtection:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8080/v1",
            "http://169.254.169.254/latest",
            "http://10.0.0.1/v1",
            "http://[::1]/v1",
        ],
    )
    async def test_put_rejects_private_literal_ips(self, build_client: Any, url: str) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={"base_url": url, "default_model_name": "gpt-4o-mini"},
            )
        assert response.status_code == 400

    async def test_put_rejects_hostnames_resolving_to_private_ips(self, build_client: Any) -> None:
        async def _private_resolver(host: str) -> tuple[str, ...]:
            return ("192.168.1.10",)

        _, _, client = build_client(resolver=_private_resolver)
        async with client:
            response = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://internal.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
        assert response.status_code == 400

    async def test_put_rejects_embedded_credentials(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://user:password@api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
        assert response.status_code == 400

    async def test_put_rejects_non_http_scheme_and_query(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            ftp = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "ftp://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
            queried = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1?key=secret",
                    "default_model_name": "gpt-4o-mini",
                },
            )
        assert ftp.status_code == 400
        assert queried.status_code == 422

    async def test_put_validates_url_before_opening_a_transaction(
        self, build_client: Any, pg_session: AsyncSession
    ) -> None:
        """The SSRF DNS check runs while no database transaction is open."""
        observed: list[bool] = []

        async def _spy_resolver(host: str) -> tuple[str, ...]:
            observed.append(pg_session.get_transaction() is not None)
            return (_PUBLIC_IP,)

        _, _, client = build_client(resolver=_spy_resolver)
        async with client:
            response = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
        assert response.status_code == 200
        assert observed == [False]


class TestProviderSettingsDelete:
    async def test_delete_protects_the_active_provider(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
            await client.put(f"{PROVIDERS_URL}/local_llama/config", json={})
            # The persisted active provider (T4.2-B) is protected.
            await client.post(f"{PROVIDERS_URL}/openai_compatible/activate")
            protected = await client.delete(f"{PROVIDERS_URL}/openai_compatible/config")
            # The inactive provider is configurable and deletable.
            deleted = await client.delete(f"{PROVIDERS_URL}/local_llama/config")
            missing = await client.delete(f"{PROVIDERS_URL}/local_llama/config")
            unknown = await client.delete(f"{PROVIDERS_URL}/unknown_provider/config")
        assert protected.status_code == 409
        assert deleted.status_code == 204
        assert missing.status_code == 404
        assert unknown.status_code == 404

    async def test_delete_active_protection_follows_the_persisted_choice(
        self, build_client: Any
    ) -> None:
        _, _, client = build_client()
        async with client:
            await client.put(f"{PROVIDERS_URL}/local_llama/config", json={})
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                },
            )
            # local_llama is the persisted active provider now;
            # openai_compatible became deletable.
            await client.post(f"{PROVIDERS_URL}/local_llama/activate")
            protected = await client.delete(f"{PROVIDERS_URL}/local_llama/config")
            deleted = await client.delete(f"{PROVIDERS_URL}/openai_compatible/config")
        assert protected.status_code == 409
        assert deleted.status_code == 204

    async def test_delete_one_provider_leaves_the_other_untouched(self, build_client: Any) -> None:
        """Deleting a settings row never affects the other provider's row."""
        cipher = SecretCipher(generate_master_key())
        _, _, client = build_client(cipher=cipher)
        async with client:
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": _TEST_KEY,
                },
            )
            await client.put(f"{PROVIDERS_URL}/local_llama/config", json={})
            await client.delete(f"{PROVIDERS_URL}/local_llama/config")
            listing = await client.get(PROVIDERS_URL)
        by_name = {item["provider_name"]: item for item in listing.json()["providers"]}
        assert by_name["local_llama"]["configured"] is False
        assert by_name["openai_compatible"]["configured"] is True
        assert by_name["openai_compatible"]["api_key_set"] is True


class TestConnection:
    async def test_candidate_probe_succeeds_and_persists_nothing(self, build_client: Any) -> None:
        _, clients, client = build_client()
        async with client:
            response = await client.post(
                f"{PROVIDERS_URL}/openai_compatible/test-connection",
                json={
                    "base_url": "https://api.example.com/v1",
                    "api_key": _TEST_KEY,
                    "timeout_seconds": 5.0,
                },
            )
            listing = await client.get(PROVIDERS_URL)
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is True
        assert data["result"] == "success"
        assert data["provider_name"] == "openai_compatible"
        # Nothing was saved: the listing still reports both providers unconfigured.
        assert all(item["configured"] is False for item in listing.json()["providers"])
        # The probe hit the cheap /models endpoint with the candidate key and
        # ran after the database transaction was finished.
        probe = clients[0]
        url, headers, timeout = probe.requests[0]
        assert url == "https://api.example.com/v1/models"
        assert headers["Authorization"] == f"Bearer {_TEST_KEY}"
        assert timeout == 5.0
        assert probe.open_transactions == [False]
        assert probe.closed is True

    async def test_stored_probe_uses_the_decrypted_stored_key(self, build_client: Any) -> None:
        cipher = SecretCipher(generate_master_key())
        _, clients, client = build_client(cipher=cipher)
        async with client:
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": _TEST_KEY,
                    "timeout_seconds": 12.5,
                },
            )
            response = await client.post(f"{PROVIDERS_URL}/openai_compatible/test-connection")
        assert response.status_code == 200
        assert response.json()["result"] == "success"
        # The last client instance is the probe (earlier ones belong to PUT).
        probe = clients[-1]
        url, headers, timeout = probe.requests[0]
        assert url == "https://api.example.com/v1/models"
        assert headers["Authorization"] == f"Bearer {_TEST_KEY}"
        assert timeout == 12.5
        assert probe.open_transactions == [False]

    @pytest.mark.parametrize(
        ("status_code", "expected"),
        [(401, "unauthorized"), (403, "unauthorized"), (500, "unexpected_status")],
    )
    async def test_probe_maps_http_failures_to_stable_codes(
        self, build_client: Any, status_code: int, expected: str
    ) -> None:
        _, _, client = build_client(http_status=status_code)
        async with client:
            response = await client.post(
                f"{PROVIDERS_URL}/openai_compatible/test-connection",
                json={"base_url": "https://api.example.com/v1"},
            )
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is False
        assert data["result"] == expected

    async def test_probe_timeout_and_unreachable_map_to_safe_codes(self, build_client: Any) -> None:
        _, _, timeout_client = build_client(http_exc=httpx.ConnectTimeout("slow"))
        async with timeout_client:
            response = await timeout_client.post(
                f"{PROVIDERS_URL}/openai_compatible/test-connection",
                json={"base_url": "https://api.example.com/v1"},
            )
        assert response.json()["result"] == "timeout"

        _, _, unreachable_client = build_client(http_exc=httpx.ConnectError("down"))
        async with unreachable_client:
            response = await unreachable_client.post(
                f"{PROVIDERS_URL}/openai_compatible/test-connection",
                json={"base_url": "https://api.example.com/v1"},
            )
        assert response.json()["result"] == "unreachable"

    async def test_probe_without_any_configuration_is_422(self, build_client: Any) -> None:
        _, clients, client = build_client()
        async with client:
            response = await client.post(f"{PROVIDERS_URL}/openai_compatible/test-connection")
        assert response.status_code == 422
        assert clients == []  # no network call was attempted

    async def test_probe_rejects_unsafe_urls(self, build_client: Any) -> None:
        _, clients, client = build_client()
        async with client:
            response = await client.post(
                f"{PROVIDERS_URL}/openai_compatible/test-connection",
                json={"base_url": "http://169.254.169.254/latest"},
            )
        assert response.status_code == 400
        assert clients == []

    async def test_probe_unknown_provider_returns_404(self, build_client: Any) -> None:
        _, _, client = build_client()
        async with client:
            response = await client.post(f"{PROVIDERS_URL}/unknown_provider/test-connection")
        assert response.status_code == 404

    async def test_local_probe_disabled_without_network(self, build_client: Any) -> None:
        _, clients, client = build_client()
        async with client:
            response = await client.post(f"{PROVIDERS_URL}/local_llama/test-connection")
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is False
        assert data["result"] == "disabled"
        assert clients == []

    async def test_local_probe_hits_loopback_health_when_enabled(
        self, build_client: Any, tmp_path: Any
    ) -> None:
        _, clients, client = build_client(settings=_local_settings(tmp_path))
        async with client:
            response = await client.post(f"{PROVIDERS_URL}/local_llama/test-connection")
        assert response.status_code == 200
        assert response.json()["result"] == "success"
        url, _headers, _timeout = clients[0].requests[0]
        assert url == "http://127.0.0.1:8765/health"
        assert clients[0].open_transactions == [False]


class TestAuthorizationAndSecrets:
    async def test_endpoints_are_covered_by_the_api_token_middleware(
        self, build_client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The existing X-ROS-Token gate protects the settings endpoints."""
        monkeypatch.setenv("ROS_API_TOKEN", "test-token")
        get_settings.cache_clear()
        try:
            _, _, client = build_client()
            async with client:
                unauthenticated = await client.get(PROVIDERS_URL)
                authenticated = await client.get(
                    PROVIDERS_URL, headers={TOKEN_HEADER: "test-token"}
                )
            assert unauthenticated.status_code == 401
            assert authenticated.status_code == 200
        finally:
            get_settings.cache_clear()

    async def test_readonly_operations_work_without_a_master_key(
        self, build_client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Listing/deleting never touch the secret store."""
        monkeypatch.delenv("TRANSLATION_SETTINGS_MASTER_KEY", raising=False)
        _, _, client = build_client(cipher=None)
        with patch.object(
            SecretCipher, "from_environment", staticmethod(_unavailable_cipher_factory)
        ):
            async with client:
                listing = await client.get(PROVIDERS_URL)
        assert listing.status_code == 200

    async def test_storing_a_key_without_a_master_key_is_503(
        self, build_client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("TRANSLATION_SETTINGS_MASTER_KEY", raising=False)
        _, _, client = build_client(cipher=None)
        with patch.object(
            SecretCipher, "from_environment", staticmethod(_unavailable_cipher_factory)
        ):
            async with client:
                response = await client.put(
                    f"{PROVIDERS_URL}/openai_compatible/config",
                    json={
                        "base_url": "https://api.example.com/v1",
                        "default_model_name": "gpt-4o-mini",
                        "api_key": _TEST_KEY,
                    },
                )
        assert response.status_code == 503
        assert "sk-" not in response.text


class TestApiKeyPreservation:
    """T4.2-A regression: preserving the key never touches the cipher."""

    async def test_updating_other_fields_without_key_needs_no_master_key(
        self, build_client: Any, pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The stored ciphertext survives an unchanged-key update byte-for-byte,
        even when the master key is completely unavailable."""
        cipher = SecretCipher(generate_master_key())
        _, _, first_client = build_client(cipher=cipher)
        async with first_client:
            stored_put = await first_client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": _TEST_KEY,
                },
            )
        assert stored_put.status_code == 200
        first_row = (
            await pg_session.execute(
                select(TranslationProviderSettings).where(
                    TranslationProviderSettings.provider_name == "openai_compatible"
                )
            )
        ).scalar_one()
        stored_token = first_row.api_key_encrypted
        assert stored_token is not None

        # Simulate a fresh request session: drop the identity-map copy so the
        # second upsert's RETURNING reflects committed database state.
        pg_session.expire_all()

        # Master key now unavailable: the cipher can neither decrypt nor encrypt.
        monkeypatch.delenv("TRANSLATION_SETTINGS_MASTER_KEY", raising=False)
        _, _, second_client = build_client(cipher=None)
        with patch.object(
            SecretCipher, "from_environment", staticmethod(_unavailable_cipher_factory)
        ):
            async with second_client:
                response = await second_client.put(
                    f"{PROVIDERS_URL}/openai_compatible/config",
                    json={
                        "base_url": "https://api2.example.com/v1",
                        "default_model_name": "gpt-4o",
                    },
                )
        assert response.status_code == 200
        data = response.json()
        assert data["api_key_set"] is True
        assert data["base_url"] == "https://api2.example.com/v1"
        assert data["default_model_name"] == "gpt-4o"
        pg_session.expire_all()
        preserved = (
            (
                await pg_session.execute(
                    select(TranslationProviderSettings).where(
                        TranslationProviderSettings.provider_name == "openai_compatible"
                    )
                )
            )
            .scalar_one()
            .api_key_encrypted
        )
        # No re-encryption happened: the exact previous Fernet token is stored.
        assert preserved == stored_token
        assert cipher.decrypt_secret(stored_token).get_secret_value() == _TEST_KEY

    async def test_explicit_new_key_still_encrypts_through_the_cipher(
        self, build_client: Any, pg_session: AsyncSession
    ) -> None:
        """A supplied (replaced) key is encrypted anew — the preserve path is
        only for omitted/empty keys."""
        cipher = SecretCipher(generate_master_key())
        _, _, client = build_client(cipher=cipher)
        async with client:
            await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": _TEST_KEY,
                },
            )
            first_token = (
                (
                    await pg_session.execute(
                        select(TranslationProviderSettings).where(
                            TranslationProviderSettings.provider_name == "openai_compatible"
                        )
                    )
                )
                .scalar_one()
                .api_key_encrypted
            )
            rotated = await client.put(
                f"{PROVIDERS_URL}/openai_compatible/config",
                json={
                    "base_url": "https://api.example.com/v1",
                    "default_model_name": "gpt-4o-mini",
                    "api_key": "sk-***",
                },
            )
        assert rotated.status_code == 200
        pg_session.expire_all()
        second_token = (
            (
                await pg_session.execute(
                    select(TranslationProviderSettings).where(
                        TranslationProviderSettings.provider_name == "openai_compatible"
                    )
                )
            )
            .scalar_one()
            .api_key_encrypted
        )
        assert first_token is not None
        assert second_token is not None
        assert second_token != first_token
        assert cipher.decrypt_secret(second_token).get_secret_value() == "sk-***"


class TestProbeDnsRebinding:
    """The probe connects straight to the validated IP — no re-bindable lookup."""

    async def test_probe_connects_only_to_the_validated_ip(
        self, build_client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A resolver that would flip its answer to loopback on a second lookup
        (classic DNS rebinding) cannot win: DNS is resolved once during
        validation and the pinned client connects to that IP directly."""
        connected_hosts: list[str] = []
        resolution_count = 0

        async def _flipping_resolver(host: str) -> tuple[str, ...]:
            nonlocal resolution_count
            resolution_count += 1
            return (_PUBLIC_IP,) if resolution_count == 1 else ("127.0.0.1",)

        async def _fake_connect_tcp(
            remote_host: str, remote_port: int, *, local_host: str | None = None
        ) -> None:
            connected_hosts.append(remote_host)
            raise OSError("network is stubbed in tests")

        monkeypatch.setattr(anyio, "connect_tcp", _fake_connect_tcp)
        _, _, client = build_client(resolver=_flipping_resolver, default_http_client=True)
        async with client:
            response = await client.post(
                f"{PROVIDERS_URL}/openai_compatible/test-connection",
                json={"base_url": "https://api.example.com/v1"},
            )
        assert response.status_code == 200
        data = response.json()
        # The stubbed connect fails, mapped to the stable safe code.
        assert data["result"] == "unreachable"
        # The only connect attempt targets the validated public IP — never the
        # rebound loopback answer.
        assert connected_hosts == [_PUBLIC_IP]
        # Exactly one DNS lookup happened (validation); the connect pinned it.
        assert resolution_count == 1
