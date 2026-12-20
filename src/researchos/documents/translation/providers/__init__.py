"""Translation provider implementations (design contract §7).

The package owns the provider-facing contract (:mod:`.base`) and the concrete
implementations. The first implementation (Task 06.3) is an OpenAI-compatible
HTTP provider built on ``httpx`` without any vendor SDK (§7.1, §7.2): model,
base URL and key come from settings, so switching provider/model is a
configuration change, not a code change. The second (Task T3) serves the
hash-verified local Qwen3-1.7B Q8_0 checkpoint through a long-lived
loopback ``llama-server`` process (:mod:`.local_llama`); it reuses the same
OpenAI-compatible contract and is only reachable when
``LOCAL_TRANSLATION_ENABLED=true``.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from pydantic import SecretStr

from ..exceptions import ProviderConfigurationError
from .base import TranslationProvider, TranslationSegmentRequest
from .local_llama import (
    LOCAL_MODEL_NAME,
    LOCAL_PROVIDER_NAME,
    LOCAL_PROVIDER_VERSION,
    LocalLlamaServerTranslationProvider,
    LocalModelServerManager,
    get_local_server_manager,
    shutdown_local_translation_server,
)
from .openai_compatible import (
    PROMPT_TEMPLATE_VERSION,
    PROVIDER_NAME,
    PROVIDER_VERSION,
    OpenAICompatibleTranslationProvider,
)


@dataclass(frozen=True, slots=True)
class ProviderRuntimeConfig:
    """Runtime-only material of one provider's stored settings (Task T4.2-B).

    Carries exactly the values :func:`resolve_provider` needs beyond the
    run's frozen generation identity: the endpoint base URL, the decrypted
    API key (a :class:`SecretStr`, masked in ``repr``/logs) and the
    per-request timeout, all read from the persisted provider settings row.
    Runtime-only by contract (§8.2.1): never persisted into any run snapshot
    or hash and never logged. ``local_llama`` runs ignore this material —
    the local provider keeps resolving its own loopback runtime (and the
    ``LOCAL_TRANSLATION_ENABLED`` opt-in) from the application settings.
    """

    base_url: str | None = None
    api_key: SecretStr | None = None
    timeout_seconds: float | None = None


def resolve_provider(
    provider_name: str,
    provider_version: str,
    model_name: str,
    provider_params: Mapping[str, Any],
    runtime: ProviderRuntimeConfig | None = None,
) -> TranslationProvider:
    """Resolve the provider implementation for one claimed run (§7.1).

    Exact ``(name, version)`` match in the in-module registry and exact
    prompt-template-version match — there is no "use the latest/closest"
    fallback: a run whose frozen generation identity is not present in the
    current build fails with :class:`ProviderConfigurationError` (run error
    code ``provider_configuration``, non-retryable). The instance is built
    from the run's persisted model only; the runtime-only material (base
    URL, API key, timeout) comes from the persisted provider settings via
    *runtime* (Task T4.2-B) and is never persisted. An ``openai_compatible``
    run without a stored base URL fails as a configuration error: there is
    no fallback to environment variables, so ambient ``TRANSLATION_PROVIDER_*``
    values can never silently serve a run.
    """
    persisted_template = provider_params.get("prompt_template_version")
    if persisted_template is not None and persisted_template != PROMPT_TEMPLATE_VERSION:
        raise ProviderConfigurationError(
            "the run's persisted prompt template version is not present in this build"
        )
    if provider_name == PROVIDER_NAME:
        if provider_version != PROVIDER_VERSION:
            raise ProviderConfigurationError(
                "no translation provider implementation is registered for the run's "
                "persisted (provider_name, provider_version)"
            )
        if runtime is None or runtime.base_url is None or not runtime.base_url.strip():
            raise ProviderConfigurationError(
                "no stored provider settings with a base_url are available for the "
                "openai_compatible provider"
            )
        return OpenAICompatibleTranslationProvider(
            base_url=runtime.base_url,
            # An absent stored key is pinned to an empty value so an ambient
            # TRANSLATION_PROVIDER_API_KEY can never leak into a request whose
            # stored settings carry no key.
            api_key=runtime.api_key.get_secret_value() if runtime.api_key is not None else "",
            model=model_name,
            timeout_seconds=runtime.timeout_seconds,
        )
    if provider_name == LOCAL_PROVIDER_NAME:
        if provider_version != LOCAL_PROVIDER_VERSION:
            raise ProviderConfigurationError(
                "no translation provider implementation is registered for the run's "
                "persisted (provider_name, provider_version)"
            )
        # Local runs always target the single frozen checkpoint; a persisted
        # model name from another model cannot be served by this build.
        if model_name != LOCAL_MODEL_NAME:
            raise ProviderConfigurationError(
                "the run's persisted model is not the checkpoint served by the "
                "local llama-server build"
            )
        return LocalLlamaServerTranslationProvider()
    raise ProviderConfigurationError(
        "no translation provider implementation is registered for the run's "
        "persisted (provider_name, provider_version)"
    )


#: Registry mapping of the stable provider identities to their exact
#: implementation versions (Task T4.2-B: the enqueue path resolves the
#: version from the persisted provider name through this single map).
PROVIDER_VERSION_BY_NAME: Final[dict[str, str]] = {
    PROVIDER_NAME: PROVIDER_VERSION,
    LOCAL_PROVIDER_NAME: LOCAL_PROVIDER_VERSION,
}

__all__ = [
    "LOCAL_MODEL_NAME",
    "LOCAL_PROVIDER_NAME",
    "LOCAL_PROVIDER_VERSION",
    "PROMPT_TEMPLATE_VERSION",
    "PROVIDER_NAME",
    "PROVIDER_VERSION",
    "PROVIDER_VERSION_BY_NAME",
    "LocalLlamaServerTranslationProvider",
    "LocalModelServerManager",
    "OpenAICompatibleTranslationProvider",
    "ProviderRuntimeConfig",
    "TranslationProvider",
    "TranslationSegmentRequest",
    "get_local_server_manager",
    "resolve_provider",
    "shutdown_local_translation_server",
]
