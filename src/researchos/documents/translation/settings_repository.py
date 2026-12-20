"""Persistence for persisted translation provider settings (Task T4.1).

Implements the storage half of the approved §8.2.1 contract change: one
settings row per provider whose API key is persisted **only encrypted**. The
:class:`TranslationProviderSettingsRepository` injects a
:class:`~researchos.documents.translation.crypto.SecretCipher` and encrypts on
write / never decrypts on read: query methods return ORM rows whose
``api_key_encrypted`` is a Fernet token, and decryption happens exclusively
through the cipher at the call site that needs the plaintext
(:class:`SecretStr`). Plaintext never enters this module's SQL.

Like every other repository in this package, the class never commits or rolls
back; transaction boundaries belong to the caller. The table is additive and
has no foreign keys, so existing ``translation_runs`` rows and their frozen
provider identity are unaffected by any settings write.
"""

from dataclasses import dataclass

from pydantic import SecretStr
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .crypto import SecretCipher
from .models import TranslationProviderSettings

#: Default per-request timeout shared with ``core.config.Settings`` posture.
_DEFAULT_TIMEOUT_SECONDS: float = 60.0


@dataclass(frozen=True, slots=True)
class ProviderSettingsInput:
    """One provider settings row to upsert.

    ``api_key`` is a :class:`SecretStr` (masked in ``repr``/logs) and is
    encrypted by the repository before it reaches the database; ``None``
    explicitly clears a stored key on update. ``provider_name`` carries the
    stable provider identity vocabulary of ``translation_runs`` by convention.

    ``preserve_api_key=True`` keeps the currently stored ciphertext exactly
    as it is on conflict — no decrypt, no re-encrypt, so updating the other
    fields never requires the encryption master key. It is mutually exclusive
    with ``api_key`` and a no-op on insert (a fresh row simply has no key).
    """

    provider_name: str
    base_url: str | None = None
    default_model_name: str | None = None
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS
    api_key: SecretStr | None = None
    preserve_api_key: bool = False


class TranslationProviderSettingsRepository:
    """Database persistence for ``translation_provider_settings`` rows.

    All methods operate on the injected session without committing; results
    are ORM entities or plain ``bool`` — raw SQLAlchemy ``Result`` objects
    never escape this class.
    """

    def __init__(self, session: AsyncSession, cipher: SecretCipher) -> None:
        self._session = session
        self._cipher = cipher

    async def upsert(self, settings: ProviderSettingsInput) -> TranslationProviderSettings:
        """Insert or fully replace the settings row of one provider.

        A single ``INSERT ... ON CONFLICT (provider_name) DO UPDATE ...
        RETURNING`` against ``uq_translation_provider_settings_provider_name``
        keeps the operation atomic for concurrent callers: every mutable
        column is replaced, including ``api_key_encrypted`` (``None`` clears a
        previously stored key — an explicit full-row semantic, never a
        partial merge). The API key is encrypted with the injected cipher
        before the statement runs. ``preserve_api_key`` instead keeps the
        stored ``api_key_encrypted`` value untouched on conflict (the update
        clause references the existing column, so no decrypt/re-encrypt round
        trip — and no master key — is involved). Does not commit.
        """
        if settings.timeout_seconds <= 0:
            raise ValueError(f"timeout_seconds must be > 0, got {settings.timeout_seconds}")
        if settings.api_key is not None and settings.preserve_api_key:
            raise ValueError("api_key and preserve_api_key are mutually exclusive")
        row: dict[str, object] = {
            "provider_name": settings.provider_name,
            "base_url": settings.base_url,
            "default_model_name": settings.default_model_name,
            "timeout_seconds": settings.timeout_seconds,
            "api_key_encrypted": (
                self._cipher.encrypt_secret(settings.api_key)
                if settings.api_key is not None
                else None
            ),
        }
        insert_stmt = (
            pg_insert(TranslationProviderSettings)
            .values(row)
            .on_conflict_do_update(
                index_elements=["provider_name"],
                set_={
                    "base_url": row["base_url"],
                    "default_model_name": row["default_model_name"],
                    "timeout_seconds": row["timeout_seconds"],
                    "api_key_encrypted": (
                        # Preserve semantics: keep the stored ciphertext byte
                        # for byte instead of replacing it with a fresh token.
                        TranslationProviderSettings.api_key_encrypted
                        if settings.preserve_api_key
                        else row["api_key_encrypted"]
                    ),
                    "updated_at": func.now(),
                },
            )
            .returning(TranslationProviderSettings)
        )
        result = await self._session.execute(insert_stmt)
        return result.scalar_one()

    async def get_by_provider_name(self, provider_name: str) -> TranslationProviderSettings | None:
        """Return the settings row of one provider, or ``None``.

        ``api_key_encrypted`` is the stored ciphertext; decrypt it through the
        cipher only where the plaintext is actually needed. Does not commit.
        """
        result = await self._session.execute(
            select(TranslationProviderSettings).where(
                TranslationProviderSettings.provider_name == provider_name
            )
        )
        return result.scalar_one_or_none()

    async def lock_by_provider_name(self, provider_name: str) -> TranslationProviderSettings | None:
        """Return the settings row of one provider under a row write lock.

        ``SELECT ... FOR UPDATE`` serializes concurrent activate/delete
        operations on the same row inside the caller's transaction: under
        PostgreSQL READ COMMITTED the locked read re-evaluates against the
        latest committed snapshot once a competing writer releases the lock,
        so ``is_active`` observed here is race-free. Returns ``None`` when no
        row carries *provider_name*. Does not commit.
        """
        result = await self._session.execute(
            select(TranslationProviderSettings)
            .where(TranslationProviderSettings.provider_name == provider_name)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_by_id(self, settings_id: int) -> TranslationProviderSettings | None:
        """Return the settings row with the given primary key, or ``None``.

        Does not commit.
        """
        return await self._session.get(TranslationProviderSettings, settings_id)

    async def list_all(self) -> list[TranslationProviderSettings]:
        """Return all settings rows ordered by ``provider_name``. Does not commit."""
        result = await self._session.execute(
            select(TranslationProviderSettings).order_by(TranslationProviderSettings.provider_name)
        )
        return list(result.scalars())

    async def get_active(self) -> TranslationProviderSettings | None:
        """Return the currently active provider's settings row, or ``None``.

        The active choice is the persisted ``is_active`` flag of Task T4.2-B
        (no more than one row may carry it, enforced by
        ``uq_translation_provider_settings_single_active``). Does not commit.
        """
        result = await self._session.execute(
            select(TranslationProviderSettings).where(
                TranslationProviderSettings.is_active.is_(True)
            )
        )
        return result.scalar_one_or_none()

    async def lock_active(self) -> TranslationProviderSettings | None:
        """Return the active provider's settings row under a row write lock.

        ``SELECT ... FOR UPDATE`` over the ``is_active`` row serializes
        concurrent enqueue and activate/delete operations on the persisted
        active choice inside the caller's transaction: under PostgreSQL READ
        COMMITTED the locked read re-evaluates against the latest committed
        snapshot once a competing writer releases the lock, so the active row
        observed here (or its absence) is race-free. The partial unique index
        guarantees at most one matching row. Returns ``None`` when no row is
        active. Does not commit.
        """
        result = await self._session.execute(
            select(TranslationProviderSettings)
            .where(TranslationProviderSettings.is_active.is_(True))
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def activate(self, provider_name: str) -> TranslationProviderSettings | None:
        """Move the persisted active-provider choice to *provider_name*.

        Two statements run in the caller's transaction: every row is
        deactivated first (freeing the partial unique index), then the target
        row is activated. Returns ``None`` when no row carries
        *provider_name* — callers must verify existence before calling, since
        the deactivation of the previous active row would otherwise still be
        pending in the transaction. Does not commit.
        """
        await self._session.execute(update(TranslationProviderSettings).values(is_active=False))
        result = await self._session.execute(
            update(TranslationProviderSettings)
            .where(TranslationProviderSettings.provider_name == provider_name)
            .values(is_active=True, updated_at=func.now())
            .returning(TranslationProviderSettings)
        )
        return result.scalar_one_or_none()

    async def delete_by_provider_name(self, provider_name: str) -> bool:
        """Delete the settings row of one provider; ``True`` when a row existed.

        Deleting a row does not touch any ``translation_runs`` row: runs keep
        their frozen identity and resolve runtime material from the current
        configuration (§8.2.1). Does not commit.
        """
        result = await self._session.execute(
            delete(TranslationProviderSettings)
            .where(TranslationProviderSettings.provider_name == provider_name)
            .returning(TranslationProviderSettings.id)
        )
        return result.scalar_one_or_none() is not None
