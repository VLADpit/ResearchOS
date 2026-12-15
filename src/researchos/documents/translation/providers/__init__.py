"""Translation provider implementations (design contract §7).

The package owns the provider-facing contract (:mod:`.base`) and the concrete
implementations. The first implementation (Task 06.3) is an OpenAI-compatible
HTTP provider built on ``httpx`` without any vendor SDK (§7.1, §7.2): model,
base URL and key come from settings, so switching provider/model is a
configuration change, not a code change.
"""

from collections.abc import Mapping
from typing import Any

from ..exceptions import ProviderConfigurationError
from .base import TranslationProvider, TranslationSegmentRequest
from .openai_compatible import (
    PROMPT_TEMPLATE_VERSION,
    PROVIDER_NAME,
    PROVIDER_VERSION,
    OpenAICompatibleTranslationProvider,
)


def resolve_provider(
    provider_name: str,
    provider_version: str,
    model_name: str,
    provider_params: Mapping[str, Any],
) -> TranslationProvider:
    """Resolve the provider implementation for one claimed run (§7.1).

    Exact ``(name, version)`` match in the in-module registry and exact
    prompt-template-version match — there is no "use the latest/closest"
    fallback: a run whose frozen generation identity is not present in the
    current build fails with :class:`ProviderConfigurationError` (run error
    code ``provider_configuration``, non-retryable). The instance is built
    from the run's persisted model only; runtime-only material (base URL,
    API key, timeout) is resolved from the current configuration (§8.2.1)
    and never persisted.
    """
    if provider_name != PROVIDER_NAME or provider_version != PROVIDER_VERSION:
        raise ProviderConfigurationError(
            "no translation provider implementation is registered for the run's "
            "persisted (provider_name, provider_version)"
        )
    persisted_template = provider_params.get("prompt_template_version")
    if persisted_template is not None and persisted_template != PROMPT_TEMPLATE_VERSION:
        raise ProviderConfigurationError(
            "the run's persisted prompt template version is not present in this build"
        )
    return OpenAICompatibleTranslationProvider(model=model_name)


__all__ = [
    "PROMPT_TEMPLATE_VERSION",
    "PROVIDER_NAME",
    "PROVIDER_VERSION",
    "OpenAICompatibleTranslationProvider",
    "TranslationProvider",
    "TranslationSegmentRequest",
    "resolve_provider",
]
