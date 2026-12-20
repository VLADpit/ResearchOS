"""Application service for persisted translation provider settings (T4.2-A).

Owns the settings CRUD and connectivity-probe workflow on top of the T4.1
persistence primitives (:class:`TranslationProviderSettingsRepository` and
:class:`SecretCipher`). The provider vocabulary is the fixed registry set
(``openai_compatible``, ``local_llama``) shared with ``translation_runs`` —
no profile names and no schema change, so existing run contracts stay
untouched (multi-profile configurations are a separate future task).

Security posture:

- plaintext API keys exist only as :class:`SecretStr` in memory and are
  encrypted by the repository before they reach the database; responses and
  error messages carry only the ``api_key_set`` flag;
- the master key is resolved lazily (first encrypt/decrypt) and is required
  only when a key is actually stored or decrypted: updating all other fields
  with an unchanged key needs **no** master key at all, because the stored
  ciphertext is preserved byte-for-byte (no decrypt/re-encrypt round trip);
- ``openai_compatible`` base URLs pass the shared SSRF safety policy
  (``documents.openaccess.safety``): http(s) only, no embedded credentials,
  every resolved address must be globally routable;
- the test-connection probe additionally **pins** its connection to the
  validated IP (:mod:`documents.openaccess.pinned_transport`), closing the
  DNS-rebinding window between validation and connect while TLS/SNI and the
  Host header stay on the original hostname;
- every database transaction is committed **before** any network call: PUT
  validates (including DNS) before opening a transaction, and
  test-connection reads the stored row, commits, and only then probes.

Test connection never persists anything: a request body probes a candidate
configuration transiently, and an omitted body probes the stored one.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from researchos.core.config import Settings, get_settings
from researchos.documents.openaccess.pinned_transport import build_pinned_client
from researchos.documents.openaccess.safety import (
    HostResolver,
    ValidatedUrl,
    validate_url_safe,
    validate_url_safe_detailed,
)

from .crypto import LazySecretCipher, SecretCipher
from .exceptions import (
    ActiveProviderSettingsProtectedError,
    InvalidProviderSettingsInputError,
    ProviderSettingsInUseError,
    ProviderSettingsNotFoundError,
)
from .models import TranslationProviderSettings, TranslationRun, TranslationRunStatus
from .providers import (
    LOCAL_MODEL_NAME,
    LOCAL_PROVIDER_NAME,
    LOCAL_PROVIDER_VERSION,
    PROVIDER_NAME,
    PROVIDER_VERSION,
)
from .settings_repository import ProviderSettingsInput, TranslationProviderSettingsRepository
from .settings_schemas import (
    ProviderSettingsRequest,
    TestConnectionRequest,
    TestConnectionResult,
)

logger = logging.getLogger(__name__)

#: The fixed provider vocabulary of this milestone: strictly the registered
#: run vocabulary, no profile names (Task T4.2-A contract decision).
KNOWN_PROVIDER_NAMES: Final[tuple[str, ...]] = (PROVIDER_NAME, LOCAL_PROVIDER_NAME)

#: Registry metadata exposed alongside each settings entry.
_PROVIDER_VERSIONS: Final[dict[str, str]] = {
    PROVIDER_NAME: PROVIDER_VERSION,
    LOCAL_PROVIDER_NAME: LOCAL_PROVIDER_VERSION,
}

#: Default per-request timeout for a probe when nothing else is configured.
_PROBE_TIMEOUT_SECONDS: Final[float] = 10.0

#: Cheap, non-generating probe paths (no full translation is ever run here).
_MODELS_PATH: Final[str] = "/models"
_HEALTH_PATH: Final[str] = "/health"

#: HTTP client factory contract; tests inject a fake transport. When absent,
#: the service builds its own probe client (DNS-pinned for hostname targets).
HttpClientFactory = Callable[[], httpx.AsyncClient]


@dataclass(frozen=True, slots=True)
class ProviderSettingsView:
    """Non-secret view of one provider's settings for API serialization."""

    provider_name: str
    provider_version: str
    configured: bool
    is_active: bool
    base_url: str | None
    default_model_name: str | None
    timeout_seconds: float | None
    api_key_set: bool
    created_at: datetime | None
    updated_at: datetime | None


@dataclass(frozen=True, slots=True)
class TestConnectionOutcome:
    """Result of one connectivity probe (never carries secrets or raw bodies)."""

    provider_name: str
    ok: bool
    result: TestConnectionResult
    message: str


class ProviderSettingsService:
    """Settings CRUD and connectivity probes for the translation providers.

    One instance is bound to one request session. The active provider is the
    persisted ``is_active`` choice of Task T4.2-B (no longer derived from
    ``LOCAL_TRANSLATION_ENABLED``, which remains only the local model's spawn
    opt-in), mirroring the provider selection the enqueue/worker paths read
    from the same persisted settings.
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        cipher: SecretCipher | None = None,
        url_resolver: HostResolver | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._session = session
        self._settings = settings if settings is not None else get_settings()
        self._cipher: SecretCipher | None = cipher
        self._url_resolver = url_resolver
        # None means "build the production probe client" (DNS-pinned for
        # hostname targets); tests inject a fake factory here.
        self._http_client_factory = http_client_factory

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_cipher(self) -> SecretCipher:
        if self._cipher is None:
            self._cipher = LazySecretCipher()
        return self._cipher

    def _repository(self) -> TranslationProviderSettingsRepository:
        return TranslationProviderSettingsRepository(self._session, self._get_cipher())

    async def get_active_provider_name(self) -> str | None:
        """Provider selected by the persisted active-provider choice (T4.2-B).

        The active selection lives in ``translation_provider_settings.is_active``
        — it is no longer derived from ``LOCAL_TRANSLATION_ENABLED`` (that flag
        remains only the local model's spawn opt-in). ``None`` means no
        provider is active yet; enqueue then fails with a clear configuration
        error instead of falling back to anything.
        """
        row = await self._repository().get_active()
        return row.provider_name if row is not None else None

    @staticmethod
    def _require_known_provider(provider_name: str) -> None:
        if provider_name not in KNOWN_PROVIDER_NAMES:
            raise ProviderSettingsNotFoundError(
                "no translation provider settings exist for the requested provider name"
            )

    @staticmethod
    def _view(
        provider_name: str,
        row: TranslationProviderSettings | None,
        active_provider: str | None,
    ) -> ProviderSettingsView:
        return ProviderSettingsView(
            provider_name=provider_name,
            provider_version=_PROVIDER_VERSIONS[provider_name],
            configured=row is not None,
            is_active=provider_name == active_provider,
            base_url=row.base_url if row is not None else None,
            default_model_name=row.default_model_name if row is not None else None,
            timeout_seconds=row.timeout_seconds if row is not None else None,
            api_key_set=row is not None and row.api_key_encrypted is not None,
            created_at=row.created_at if row is not None else None,
            updated_at=row.updated_at if row is not None else None,
        )

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    async def list_providers(self) -> list[ProviderSettingsView]:
        """Return one non-secret view per registered provider, registry order.

        Unconfigured providers appear with ``configured=false`` and ``None``
        fields; the listing never includes key material (only ``api_key_set``).
        The active provider is the persisted ``is_active`` choice (T4.2-B).
        """
        rows = {row.provider_name: row for row in await self._repository().list_all()}
        active = await self.get_active_provider_name()
        return [self._view(name, rows.get(name), active) for name in KNOWN_PROVIDER_NAMES]

    async def set_active_provider(self, provider_name: str) -> ProviderSettingsView:
        """Persist the active-provider choice (Task T4.2-B).

        Activation is an explicit operator action: the repository moves the
        choice atomically inside this service's transaction (every row is
        deactivated first, then the target is activated; the partial unique
        index guarantees a single active provider). The settings row must
        exist — activating an unconfigured provider is refused with
        ``ProviderSettingsNotFoundError``. Activation never touches
        ``translation_runs``: existing runs keep their frozen generation
        identity, and only subsequent enqueues pick up the new choice.
        """
        self._require_known_provider(provider_name)
        existing = await self._repository().get_by_provider_name(provider_name)
        if existing is None:
            raise ProviderSettingsNotFoundError(
                "no translation provider settings exist for the requested provider name"
            )
        row = await self._repository().activate(provider_name)
        if row is None:
            # Unreachable once ``existing`` was found (no concurrent delete is
            # expected inside this request's transaction); fail loudly.
            raise ProviderSettingsNotFoundError(
                "no translation provider settings exist for the requested provider name"
            )
        await self._session.commit()
        logger.info("translation active provider set to %s", provider_name)
        return self._view(provider_name, row, provider_name)

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    async def upsert_provider_settings(
        self, provider_name: str, request: ProviderSettingsRequest
    ) -> ProviderSettingsView:
        """Create or fully replace one provider's settings row.

        Validation order matters for the transaction rule: all input
        validation (including the SSRF DNS check) runs **before** any database
        transaction opens. An omitted or empty ``api_key`` preserves the
        previously stored key: the repository keeps the stored ciphertext
        byte-for-byte on conflict, so this path never decrypts, never
        re-encrypts and never needs the master key. A supplied key is the
        only write path that touches the cipher.
        """
        self._require_known_provider(provider_name)
        timeout_seconds = request.timeout_seconds

        if provider_name == PROVIDER_NAME:
            base_url = await self._validate_openai_base_url(request.base_url)
            if request.default_model_name is None or not request.default_model_name.strip():
                raise InvalidProviderSettingsInputError(
                    "openai_compatible settings require a non-empty default_model_name"
                )
            default_model_name = request.default_model_name.strip()
        else:
            # local_llama: the loopback endpoint and the frozen checkpoint are
            # fixed; the operator cannot point it anywhere or hand it a key.
            if request.base_url is not None:
                raise InvalidProviderSettingsInputError(
                    "local_llama settings do not accept a user-supplied base_url"
                )
            if request.api_key is not None:
                raise InvalidProviderSettingsInputError(
                    "local_llama settings do not accept an api_key"
                )
            if (
                request.default_model_name is not None
                and request.default_model_name != LOCAL_MODEL_NAME
            ):
                raise InvalidProviderSettingsInputError(
                    "local_llama settings pin the frozen local checkpoint model"
                )
            base_url = None
            default_model_name = LOCAL_MODEL_NAME

        request_key = request.api_key
        if request_key is not None and request_key.get_secret_value():
            api_key: SecretStr | None = request_key
            preserve_stored_key = False
        else:
            # Omitted/empty key: keep the stored ciphertext untouched — no
            # decryption, no re-encryption, no master key required.
            api_key = None
            preserve_stored_key = True

        row = await self._repository().upsert(
            ProviderSettingsInput(
                provider_name=provider_name,
                base_url=base_url,
                default_model_name=default_model_name,
                timeout_seconds=timeout_seconds,
                api_key=api_key,
                preserve_api_key=preserve_stored_key,
            )
        )
        await self._session.commit()
        logger.info("translation provider settings updated for provider %s", provider_name)
        # The upsert never changes the persisted active choice; the view
        # reflects the row's own ``is_active`` flag (T4.2-B).
        active = row.provider_name if row.is_active else None
        return self._view(provider_name, row, active)

    async def delete_provider_settings(self, provider_name: str) -> None:
        """Delete one provider's settings row, never one still needed.

        Deleting a row leaves every ``translation_runs`` row untouched (runs
        keep their frozen generation identity; the settings table is purely
        additive with no foreign keys). Two deletion guards protect the state
        the rest of the pipeline depends on:

        - the persisted active provider (the ``is_active`` choice of Task
          T4.2-B) is protected: switching providers is an explicit
          reconfiguration, not a delete;
        - a provider with queued (``pending``) or running (``processing``)
          ``translation_runs`` is protected too: the worker resolves the
          runtime material of those runs from this settings row at claim
          time, so deleting it would strand them with a terminal
          ``provider_configuration`` failure.

        Race safety: the settings row is locked (``SELECT ... FOR UPDATE``)
        before the guards run, inside this service's transaction. A
        concurrent ``activate`` on the same provider therefore either wins
        the lock first (the locked re-read then sees ``is_active=true`` and
        the delete is refused with 409) or blocks until this delete commits
        (its target update then matches no row and activation fails with
        404). No interleaving can delete a provider that became active.

        The enqueue path is serialized by the same row lock: its run-creation
        transaction locks and re-verifies the active settings row before the
        run INSERT (``active_provider.assert_active_provider``), so a delete
        of a provider that is (or becomes) the enqueue target either blocks
        until the enqueue commits — and then sees the new pending run and is
        refused with 409 — or commits first and the enqueue's locked re-read
        then rejects the stale provider identity instead of stranding a run.
        """
        self._require_known_provider(provider_name)
        row = await self._repository().lock_by_provider_name(provider_name)
        if row is None:
            raise ProviderSettingsNotFoundError(
                "no translation provider settings exist for the requested provider name"
            )
        if row.is_active:
            raise ActiveProviderSettingsProtectedError(
                "the settings of the currently active translation provider cannot be deleted"
            )
        if await self._has_non_terminal_runs(provider_name):
            raise ProviderSettingsInUseError(
                "translation provider settings cannot be deleted while pending or "
                "processing translation runs reference the provider"
            )
        await self._repository().delete_by_provider_name(provider_name)
        await self._session.commit()
        logger.info("translation provider settings deleted for provider %s", provider_name)

    async def _has_non_terminal_runs(self, provider_name: str) -> bool:
        """Whether queued/running translation runs still reference *provider_name*.

        Read inside the delete transaction that already holds the settings row
        write lock: a fresh enqueue can only pick the *active* provider (which
        is refused above) and a concurrent ``activate`` is blocked by that same
        row lock, so no new run for this provider can appear between this check
        and the delete commit.
        """
        result = await self._session.execute(
            select(TranslationRun.id)
            .where(
                TranslationRun.provider_name == provider_name,
                TranslationRun.status.in_(
                    [TranslationRunStatus.PENDING.value, TranslationRunStatus.PROCESSING.value]
                ),
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------

    async def _validate_openai_base_url(self, value: str | None) -> str:
        """Validate the ``openai_compatible`` base URL including SSRF policy.

        Runs before any database transaction opens (the DNS resolution inside
        :func:`validate_url_safe` is a network call). Rejects empty values and
        query/fragment components (the provider appends ``/chat/completions``
        to the base URL) with :class:`InvalidProviderSettingsInputError`;
        safety-policy violations (scheme, embedded credentials, non-public
        literal or resolved IPs) raise ``UnsafeUrlError`` and are mapped to
        HTTP 400 by the centralized handlers.
        """
        if value is None or not value.strip():
            raise InvalidProviderSettingsInputError(
                "openai_compatible settings require a non-empty base_url"
            )
        candidate = value.strip()
        parts = urlsplit(candidate)
        if parts.query or parts.fragment:
            raise InvalidProviderSettingsInputError(
                "translation provider base_url must not carry a query or fragment"
            )
        return await validate_url_safe(candidate, resolver=self._url_resolver)

    # ------------------------------------------------------------------
    # Test connection (never persists anything)
    # ------------------------------------------------------------------

    async def test_connection(
        self, provider_name: str, request: TestConnectionRequest | None
    ) -> TestConnectionOutcome:
        """Probe one provider's connectivity without running a translation.

        The stored row is read and the transaction is committed **before** any
        network call; nothing is written by this operation. An
        ``openai_compatible`` probe issues a cheap ``GET {base_url}/models``
        (no token generation); the ``local_llama`` probe hits the loopback
        ``/health`` endpoint of the configured server and reports ``disabled``
        without any network call when local translation is not enabled.
        """
        self._require_known_provider(provider_name)
        row = await self._repository().get_by_provider_name(provider_name)
        # Transaction rule: the DB transaction must be finished before the
        # probe performs any network I/O.
        await self._session.commit()
        if provider_name == LOCAL_PROVIDER_NAME:
            return await self._probe_local(row, request)
        return await self._probe_openai_compatible(row, request)

    async def _probe_local(
        self, row: TranslationProviderSettings | None, request: TestConnectionRequest | None
    ) -> TestConnectionOutcome:
        if not self._settings.local_translation_enabled:
            return TestConnectionOutcome(
                provider_name=LOCAL_PROVIDER_NAME,
                ok=False,
                result=TestConnectionResult.DISABLED,
                message=(
                    "local translation is disabled "
                    "(LOCAL_TRANSLATION_ENABLED=false); no probe was sent"
                ),
            )
        # Loopback-only endpoint from the operator's runtime configuration;
        # the SSRF policy does not apply here (it rejects loopback by design)
        # because the host/port are never user-supplied through this API.
        timeout = self._probe_timeout(row, request)
        url = (
            f"http://{self._settings.local_translation_host}"
            f":{self._settings.local_translation_port}{_HEALTH_PATH}"
        )
        return await self._http_probe(LOCAL_PROVIDER_NAME, url, headers={}, timeout=timeout)

    async def _probe_openai_compatible(
        self, row: TranslationProviderSettings | None, request: TestConnectionRequest | None
    ) -> TestConnectionOutcome:
        base_url: str | None = None
        if request is not None and request.base_url is not None and request.base_url.strip():
            base_url = request.base_url.strip()
        elif row is not None and row.base_url is not None:
            base_url = row.base_url
        if base_url is None:
            raise InvalidProviderSettingsInputError(
                "no base_url is configured for openai_compatible; "
                "save settings or provide base_url in the request body"
            )
        api_key: SecretStr | None = None
        if (
            request is not None
            and request.api_key is not None
            and request.api_key.get_secret_value()
        ):
            api_key = request.api_key
        elif row is not None and row.api_key_encrypted is not None:
            api_key = self._get_cipher().decrypt_secret(row.api_key_encrypted)
        timeout = self._probe_timeout(row, request)
        # Full SSRF validation (structure + single DNS resolution) before the
        # probe request; the resolved public IPs are pinned into the client so
        # the connect never performs a second, re-bindable DNS lookup.
        validated = await validate_url_safe_detailed(base_url, resolver=self._url_resolver)
        headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"} if api_key else {}
        return await self._http_probe(
            PROVIDER_NAME,
            f"{validated.url.rstrip('/')}{_MODELS_PATH}",
            headers=headers,
            timeout=timeout,
            validated=validated,
        )

    @staticmethod
    def _probe_timeout(
        row: TranslationProviderSettings | None, request: TestConnectionRequest | None
    ) -> float:
        if request is not None and request.timeout_seconds is not None:
            return request.timeout_seconds
        if row is not None:
            return row.timeout_seconds
        return _PROBE_TIMEOUT_SECONDS

    def _make_probe_client(self, validated: ValidatedUrl | None) -> httpx.AsyncClient:
        """Build the probe client for one request.

        An injected test factory always wins. Otherwise hostname targets with
        validated addresses get a DNS-pinned client (connect straight to the
        validated public IP — no second DNS lookup, so rebinding cannot win);
        literal-IP targets (including the loopback local provider) need no
        pinning and use a plain client.
        """
        if self._http_client_factory is not None:
            return self._http_client_factory()
        if validated is not None and validated.addresses:
            return build_pinned_client(validated)
        return httpx.AsyncClient()

    async def _http_probe(
        self,
        provider_name: str,
        url: str,
        *,
        headers: dict[str, str],
        timeout: float,
        validated: ValidatedUrl | None = None,
    ) -> TestConnectionOutcome:
        """Issue one cheap GET probe; every failure maps to a stable safe code.

        Raw response bodies, endpoints and key material are never included in
        the outcome; only the HTTP status class is reported.
        """
        client = self._make_probe_client(validated)
        try:
            response = await client.get(url, headers=headers, timeout=timeout)
        except httpx.TimeoutException:
            return TestConnectionOutcome(
                provider_name=provider_name,
                ok=False,
                result=TestConnectionResult.TIMEOUT,
                message="the provider did not respond within the configured timeout",
            )
        except httpx.TransportError:
            return TestConnectionOutcome(
                provider_name=provider_name,
                ok=False,
                result=TestConnectionResult.UNREACHABLE,
                message="the provider endpoint could not be reached",
            )
        finally:
            await client.aclose()
        if response.status_code == 200:
            return TestConnectionOutcome(
                provider_name=provider_name,
                ok=True,
                result=TestConnectionResult.SUCCESS,
                message="the provider endpoint answered successfully",
            )
        if response.status_code in (401, 403):
            return TestConnectionOutcome(
                provider_name=provider_name,
                ok=False,
                result=TestConnectionResult.UNAUTHORIZED,
                message="the provider rejected the credentials (HTTP 401/403)",
            )
        return TestConnectionOutcome(
            provider_name=provider_name,
            ok=False,
            result=TestConnectionResult.UNEXPECTED_STATUS,
            message=f"the provider endpoint returned HTTP {response.status_code}",
        )
