"""Persisted active-provider selection (Task T4.2-B).

The active translation provider is a persisted operator choice stored in
``translation_provider_settings.is_active`` — it is no longer derived from
``LOCAL_TRANSLATION_ENABLED``. This module is the DB-backed entry point used
by the enqueue dependency (:mod:`researchos.api.deps`) and, for the runtime
material, by the worker:

- :func:`resolve_active_provider` reads the active settings row in a short
  read transaction, ends it, and builds the provider from the stored
  material through :func:`~researchos.documents.translation.providers.
  resolve_provider` — the same construction path the worker uses. A missing
  or invalid configuration raises ``ProviderConfigurationError`` **before**
  any ``translation_runs`` row is created, so a failed enqueue never leaves
  a hung pending run;
- :func:`decrypt_api_key` is the shared secret boundary: ciphertext from the
  database becomes a :class:`SecretStr` here and nowhere else; secret-store
  failures are reported as non-retryable configuration errors without ever
  embedding key material, ciphertext or master-key provenance.

Compatibility (Task T4.2-B requirement 6): the active choice only steers
*fresh* enqueues and the runtime material of claims. Existing runs keep their
frozen ``(provider_name, provider_version, model_name)`` identity forever; a
settings change or a provider switch never rewrites or revalidates them.
"""

from __future__ import annotations

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from .crypto import LazySecretCipher, SecretCipher
from .exceptions import ProviderConfigurationError, ProviderSettingsSecretError
from .providers import (
    LOCAL_MODEL_NAME,
    LOCAL_PROVIDER_NAME,
    PROVIDER_NAME,
    PROVIDER_VERSION_BY_NAME,
    ProviderRuntimeConfig,
    TranslationProvider,
    resolve_provider,
)
from .settings_repository import TranslationProviderSettingsRepository


async def get_active_provider_name(session: AsyncSession) -> str | None:
    """Return the persisted active provider name, or ``None`` when unset.

    Read-only lookup of the ``is_active`` flag (Task T4.2-B); the cipher
    facade is never used here, so no master key is required. Does not commit.
    """
    row = await TranslationProviderSettingsRepository(session, LazySecretCipher()).get_active()
    return row.provider_name if row is not None else None


async def assert_active_provider(session: AsyncSession, provider_name: str) -> None:
    """Verify under a row lock that *provider_name* is still the active provider.

    Atomicity guard of the enqueue path: it must run **inside the transaction
    that inserts the ``translation_runs`` row** (the enqueue dependency wires
    it in as ``TranslationService.enqueue_guard``). The ``SELECT ... FOR
    UPDATE`` on the active settings row serializes the run creation against
    concurrent ``activate``/``delete`` of provider settings: a delete that
    committed before the locked read re-evaluates removes the enqueued
    provider from the active row (or from the table entirely), so the run is
    refused with ``ProviderConfigurationError`` instead of stranding a pending
    run with a deleted configuration. A delete racing a held lock instead
    blocks until the enqueue transaction commits and then observes the new
    pending run through its own in-use guard.

    Performs no network I/O: only the locked read and the identity check.
    Does not commit — the caller's transaction owns the commit/rollback.
    """
    repository = TranslationProviderSettingsRepository(session, LazySecretCipher())
    row = await repository.lock_active()
    if row is None or row.provider_name != provider_name:
        raise ProviderConfigurationError(
            "the active translation provider changed while a translation run "
            "was being enqueued; enqueue again to pick up the current provider"
        )


def decrypt_api_key(api_key_encrypted: str | None, *, cipher: SecretCipher) -> SecretStr | None:
    """Decrypt one stored ciphertext into a :class:`SecretStr`.

    ``None`` passes through unchanged ("no key configured"). Secret-store
    failures (missing master key, undecryptable token) are reported as
    :class:`ProviderConfigurationError` — a non-retryable run failure — and
    never embed key material, ciphertext or master-key provenance
    (AGENTS.md §8).
    """
    if api_key_encrypted is None:
        return None
    try:
        return cipher.decrypt_secret(api_key_encrypted)
    except ProviderSettingsSecretError as exc:
        raise ProviderConfigurationError(
            "the stored translation provider API key could not be decrypted "
            "with the resolved master key"
        ) from exc


async def resolve_active_provider(
    session: AsyncSession,
    *,
    cipher: SecretCipher | None = None,
) -> TranslationProvider:
    """Build the provider selected by the persisted active-provider choice.

    Reads the active settings row in the injected session, ends the read
    transaction, then builds the provider from the stored material (base URL,
    decrypted API key, timeout) through :func:`resolve_provider`. The
    ``openai_compatible`` branch requires a stored base URL and default model
    and never falls back to environment variables; the ``local_llama`` branch
    keeps its existing frozen-checkpoint mechanism (and the
    ``LOCAL_TRANSLATION_ENABLED`` opt-in enforced inside the local provider).

    Raises:
        ProviderConfigurationError: no active provider is selected, the
            active provider name is unknown, an ``openai_compatible`` row is
            missing its base URL or default model, or the stored key cannot
            be decrypted. Raised before any run row is created.
    """
    repository = TranslationProviderSettingsRepository(session, LazySecretCipher())
    row = await repository.get_active()
    if row is None:
        raise ProviderConfigurationError(
            "no active translation provider is configured; save provider settings "
            "and activate one before enqueuing a translation"
        )
    # Plain values are captured inside the read transaction so no ORM
    # attribute is touched after it ends.
    provider_name = row.provider_name
    base_url = row.base_url
    default_model_name = row.default_model_name
    api_key_encrypted = row.api_key_encrypted
    timeout_seconds = row.timeout_seconds
    # End the read transaction: the enqueue's own phases must not join a
    # transaction this resolver opened implicitly (a no-op when the session
    # carries no transaction of its own).
    if session.in_transaction():
        await session.rollback()

    if provider_name == PROVIDER_NAME:
        if base_url is None or not base_url.strip():
            raise ProviderConfigurationError(
                "the stored openai_compatible provider settings lack a base_url"
            )
        if default_model_name is None or not default_model_name.strip():
            raise ProviderConfigurationError(
                "the stored openai_compatible provider settings lack a default model"
            )
        effective_model = default_model_name.strip()
    elif provider_name == LOCAL_PROVIDER_NAME:
        # The local provider always serves its single frozen checkpoint; the
        # stored settings carry no endpoint material and the loopback runtime
        # (including the LOCAL_TRANSLATION_ENABLED opt-in) stays where it is.
        effective_model = LOCAL_MODEL_NAME
    else:
        raise ProviderConfigurationError(
            "no translation provider implementation is registered for the persisted active provider"
        )

    runtime = ProviderRuntimeConfig(
        base_url=base_url,
        api_key=decrypt_api_key(
            api_key_encrypted, cipher=cipher if cipher is not None else LazySecretCipher()
        ),
        timeout_seconds=timeout_seconds,
    )
    return resolve_provider(
        provider_name,
        PROVIDER_VERSION_BY_NAME[provider_name],
        effective_model,
        {},
        runtime,
    )
