"""HTTP routes of the translation provider settings API (Task T4.2-A).

Handlers stay thin: they validate the provider name from the URL path and
delegate every database access, secret handling, SSRF validation and
connectivity probe to :class:`ProviderSettingsService`. Responses expose only
non-secret settings material plus the ``api_key_set`` flag — neither the
encrypted token nor the plaintext key is ever serialized or logged here.

Protection: the endpoints live under ``/api/v1/`` and are therefore covered
by the existing ``ApiTokenAuthMiddleware`` (``ROS_API_TOKEN``) like every
other API route; no separate authorization layer is introduced.
"""

from fastapi import APIRouter, Depends, status

from researchos.api.deps import get_provider_settings_service

from .settings_schemas import (
    ProviderSettingsListResponse,
    ProviderSettingsRequest,
    ProviderSettingsResponse,
    TestConnectionRequest,
    TestConnectionResponse,
)
from .settings_service import ProviderSettingsService

# Settings routes mounted under the /documents prefix in ``main.py``.
translation_settings_router = APIRouter()


@translation_settings_router.get(
    "/translation/providers",
    response_model=ProviderSettingsListResponse,
)
async def list_translation_providers(
    settings_service: ProviderSettingsService = Depends(  # noqa: B008
        get_provider_settings_service
    ),
) -> ProviderSettingsListResponse:
    """List every registered provider and which one is currently active.

    Each entry carries only non-secret runtime material (base URL, default
    model, timeout) plus the boolean ``api_key_set`` flag; unconfigured
    providers are reported with ``configured=false``. ``active_provider`` is
    the persisted ``is_active`` choice (Task T4.2-B) and is ``null`` until a
    provider is activated.
    """
    views = await settings_service.list_providers()
    return ProviderSettingsListResponse(
        active_provider=await settings_service.get_active_provider_name(),
        providers=[ProviderSettingsResponse.model_validate(view) for view in views],
    )


@translation_settings_router.post(
    "/translation/providers/{provider_name}/activate",
    response_model=ProviderSettingsResponse,
)
async def activate_translation_provider(
    provider_name: str,
    settings_service: ProviderSettingsService = Depends(  # noqa: B008
        get_provider_settings_service
    ),
) -> ProviderSettingsResponse:
    """Persist the active-provider choice (Task T4.2-B).

    The activated provider is the one fresh translation enqueues use; the
    choice is stored in ``translation_provider_settings.is_active`` and no
    longer derived from ``LOCAL_TRANSLATION_ENABLED``. 404 when the provider
    name is unknown or unconfigured. Activation never rewrites existing
    ``translation_runs`` rows: their frozen generation identity is untouched.
    """
    view = await settings_service.set_active_provider(provider_name)
    return ProviderSettingsResponse.model_validate(view)


@translation_settings_router.put(
    "/translation/providers/{provider_name}/config",
    response_model=ProviderSettingsResponse,
)
async def upsert_translation_provider_config(
    provider_name: str,
    body: ProviderSettingsRequest,
    settings_service: ProviderSettingsService = Depends(  # noqa: B008
        get_provider_settings_service
    ),
) -> ProviderSettingsResponse:
    """Create or fully replace one provider's settings row.

    An omitted or empty ``api_key`` preserves the previously stored key.
    Unknown provider names answer 404; ``openai_compatible`` base URLs pass
    the SSRF safety policy (400 on violation, 422 on domain-rule problems);
    ``local_llama`` pins its model and rejects user-supplied endpoints/keys.
    """
    view = await settings_service.upsert_provider_settings(provider_name, body)
    return ProviderSettingsResponse.model_validate(view)


@translation_settings_router.delete(
    "/translation/providers/{provider_name}/config",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_translation_provider_config(
    provider_name: str,
    settings_service: ProviderSettingsService = Depends(  # noqa: B008
        get_provider_settings_service
    ),
) -> None:
    """Delete one provider's settings row.

    404 when the provider is unknown or unconfigured; 409 when the provider
    is the currently active one **or** when pending/processing
    ``translation_runs`` still reference it (the worker resolves their runtime
    material from this settings row at claim time). Deleting never touches
    ``translation_runs`` rows.
    """
    await settings_service.delete_provider_settings(provider_name)


@translation_settings_router.post(
    "/translation/providers/{provider_name}/test-connection",
    response_model=TestConnectionResponse,
)
async def test_translation_provider_connection(
    provider_name: str,
    body: TestConnectionRequest | None = None,
    settings_service: ProviderSettingsService = Depends(  # noqa: B008
        get_provider_settings_service
    ),
) -> TestConnectionResponse:
    """Probe provider connectivity cheaply, without running a translation.

    ``openai_compatible`` issues ``GET {base_url}/models``; ``local_llama``
    probes the loopback ``/health`` endpoint (or reports ``disabled`` without
    any network call). An optional body probes a candidate configuration
    **without saving it**; with no body the stored configuration is probed.
    """
    outcome = await settings_service.test_connection(provider_name, body)
    return TestConnectionResponse(
        provider_name=outcome.provider_name,
        ok=outcome.ok,
        result=outcome.result,
        message=outcome.message,
    )
