"""API request/response schemas of the translation provider settings
endpoints (Task T4.2-A).

These Pydantic models form the HTTP contract of the settings CRUD and
test-connection endpoints. They are deliberately secret-free: responses
expose only non-secret runtime material plus the boolean ``api_key_set``
flag — neither ciphertext nor plaintext ever crosses this boundary. The
request model accepts the API key as :class:`SecretStr` (masked in
``repr``/logs) and an omitted or empty key preserves the stored key.
"""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class TestConnectionResult(StrEnum):
    """Stable outcome codes of ``POST .../test-connection``.

    The code set is part of the API contract: values must never be renamed
    or repurposed. ``disabled`` reports a locally disabled provider without
    any network call.
    """

    SUCCESS = "success"
    UNAUTHORIZED = "unauthorized"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    UNEXPECTED_STATUS = "unexpected_status"
    DISABLED = "disabled"


class ProviderSettingsRequest(BaseModel):
    """PUT body creating or fully replacing one provider's settings.

    Closed key set. ``base_url``/``default_model_name`` requirements are
    enforced per provider inside the service (``openai_compatible`` requires
    both; ``local_llama`` pins its model and rejects endpoints/keys).
    ``api_key`` omitted or empty preserves the previously stored key;
    ``timeout_seconds`` is bounded to a sane per-request range.
    """

    model_config = ConfigDict(extra="forbid")

    base_url: str | None = Field(default=None, max_length=512)
    default_model_name: str | None = Field(default=None, min_length=1, max_length=128)
    timeout_seconds: float = Field(default=60.0, gt=0, le=3600)
    api_key: SecretStr | None = None


class ProviderSettingsResponse(BaseModel):
    """One provider's settings as returned by the public API.

    Non-secret runtime material only, plus ``api_key_set`` — the encrypted
    token and the plaintext key are absent by construction. Unconfigured
    providers are reported with ``configured=false`` and ``None`` fields.
    """

    model_config = ConfigDict(from_attributes=True)

    provider_name: str
    provider_version: str
    configured: bool
    is_active: bool
    base_url: str | None = None
    default_model_name: str | None = None
    timeout_seconds: float | None = None
    api_key_set: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ProviderSettingsListResponse(BaseModel):
    """Provider listing envelope: every registered provider plus the active one.

    ``active_provider`` names the provider selected by the persisted
    ``is_active`` choice (Task T4.2-B) and is ``null`` until a provider is
    explicitly activated — it is no longer derived from
    ``LOCAL_TRANSLATION_ENABLED``; the listing always contains exactly one
    entry per registered provider, configured or not.
    """

    active_provider: str | None = None
    providers: list[ProviderSettingsResponse]


class TestConnectionRequest(BaseModel):
    """Optional JSON body of ``POST .../test-connection``.

    A partial candidate configuration used to probe an endpoint **without
    saving it**; when omitted the stored configuration is probed instead.
    ``api_key`` omitted falls back to the stored key (if any).
    """

    model_config = ConfigDict(extra="forbid")

    base_url: str | None = Field(default=None, max_length=512)
    timeout_seconds: float | None = Field(default=None, gt=0, le=3600)
    api_key: SecretStr | None = None


class TestConnectionResponse(BaseModel):
    """Outcome of a connectivity probe.

    ``result`` is a stable :class:`TestConnectionResult` code and ``message``
    a fixed, safe explanation; raw provider response bodies, endpoints with
    credentials and key material are never included.
    """

    provider_name: str
    ok: bool
    result: TestConnectionResult
    message: str
