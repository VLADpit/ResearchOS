"""SSRF + DNS-pinning tests for the real request path of
:class:`OpenAICompatibleTranslationProvider` (production client, not the
test-connection probe).

Every test uses an injected ``url_resolver`` (deterministic DNS answers) and
stubs ``anyio.connect_tcp`` so no socket is ever opened. Covers:

- first use of a provider-owned client validates the base URL through the
  shared SSRF policy and swaps in a DNS-pinned client whose connects target
  the validated IP only (rebinding regression);
- non-public / unresolvable / mixed DNS answers and non-public literal IPs
  fail closed with a non-retryable ``ProviderConfigurationError`` without any
  connection attempt;
- validation happens exactly once per provider instance (the pin survives
  across segments);
- literal public IPs need no pinning;
- injected clients (tests, local loopback provider) bypass the policy.
"""

import socket

import httpx
import pytest

from researchos.documents.openaccess.pinned_transport import PinnedNetworkBackend
from researchos.documents.openaccess.safety import HostResolver
from researchos.documents.translation import (
    ProviderConfigurationError,
    ProviderTransportError,
    TranslationRunErrorCode,
    compute_paragraph_id,
    run_error_code,
)
from researchos.documents.translation.providers import (
    LocalLlamaServerTranslationProvider,
    OpenAICompatibleTranslationProvider,
    TranslationSegmentRequest,
)

SOURCE_ID = 42
PARAGRAPH_ID = compute_paragraph_id(SOURCE_ID, "sec-1", "paragraph", 0)
HOSTNAME = "llm.example.test"
BASE_URL = f"https://{HOSTNAME}/v1"
PUBLIC_IP = "93.184.216.34"
MODEL = "test-model"
SECRET_KEY = "sk-secret-0123456789"


def _segment_request() -> TranslationSegmentRequest:
    return TranslationSegmentRequest(
        paragraph_id=PARAGRAPH_ID,
        kind="paragraph",
        text="The sample size was 12 [12].",
        source_language="en",
        target_language="ru",
        context=None,
        glossary=(),
    )


async def _stub_connect(monkeypatch: pytest.MonkeyPatch, seen: list[str]) -> None:
    """Replace ``anyio.connect_tcp`` with a recorder that never opens a socket.

    System proxies (Windows registry / env) are neutralized as well: an
    ambient proxy must never change what these tests observe, and the pin
    map already fails closed against unvalidated proxy hosts in production.
    """
    import anyio

    async def _fake_connect_tcp(
        remote_host: str, remote_port: int, *, local_host: str | None = None
    ) -> None:
        seen.append(remote_host)
        raise OSError("network is stubbed in tests")

    monkeypatch.setattr(anyio, "connect_tcp", _fake_connect_tcp)
    # httpx reads env proxies on client construction (trust_env); NO_PROXY=*
    # makes it skip any ambient registry/env proxy deterministically.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)


def _make_owned_provider(
    resolver: HostResolver | None = None,
) -> OpenAICompatibleTranslationProvider:
    """Production-shaped provider: it owns its HTTP client (client=None)."""
    return OpenAICompatibleTranslationProvider(
        base_url=BASE_URL,
        api_key=SECRET_KEY,
        model=MODEL,
        url_resolver=resolver,
    )


class TestRealRequestPathPinning:
    async def test_first_request_pins_the_validated_hostname(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The connect targets the validated IP; the URL keeps the hostname."""
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        resolutions: list[str] = []

        async def resolver(host: str) -> tuple[str, ...]:
            resolutions.append(host)
            return (PUBLIC_IP,)

        provider = _make_owned_provider(resolver)
        try:
            # The stubbed connect fails: the provider maps it to a typed
            # transport error, but the pin guarantee is what we assert.
            with pytest.raises(ProviderTransportError):
                await provider.translate_segment(_segment_request())
            # Exactly one DNS resolution, for the original hostname.
            assert resolutions == [HOSTNAME]
            # The TCP connect went to the validated IP, never the hostname.
            assert seen == [PUBLIC_IP]
            # The pin map is hostname -> validated IP; the request URL (and
            # therefore TLS SNI/certificate and the Host header) keeps the
            # original hostname untouched.
            backend = provider._client._transport._pool._network_backend  # noqa: SLF001
            assert isinstance(backend, PinnedNetworkBackend)
            assert backend._pins == {HOSTNAME: PUBLIC_IP}  # noqa: SLF001
            assert provider._endpoint.startswith(f"https://{HOSTNAME}/")
        finally:
            await provider.aclose()

    async def test_validation_happens_once_and_the_pin_survives(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Rebinding regression: a later DNS answer can never redirect the connect."""
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        call_count = 0

        async def flipping_resolver(host: str) -> tuple[str, ...]:
            # Hostile authoritative server: first answer public, later
            # answers rebind to loopback.
            nonlocal call_count
            call_count += 1
            return (PUBLIC_IP,) if call_count == 1 else ("127.0.0.1",)

        provider = _make_owned_provider(flipping_resolver)
        try:
            for _ in range(2):
                with pytest.raises(ProviderTransportError):
                    await provider.translate_segment(_segment_request())
            # Validation ran exactly once; both connects went to the same
            # validated IP even though DNS would now answer 127.0.0.1.
            assert call_count == 1
            assert seen == [PUBLIC_IP, PUBLIC_IP]
        finally:
            await provider.aclose()


class TestRealRequestPathFailClosed:
    @pytest.mark.parametrize(
        "addresses",
        [
            ("127.0.0.1",),  # loopback answer
            (PUBLIC_IP, "10.0.0.5"),  # mixed public/private answer
            (PUBLIC_IP, "169.254.169.254"),  # mixed public/link-local answer
            (),  # unresolvable hostname
        ],
    )
    async def test_unsafe_dns_answers_refuse_without_connecting(
        self, monkeypatch: pytest.MonkeyPatch, addresses: tuple[str, ...]
    ) -> None:
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)

        async def resolver(host: str) -> tuple[str, ...]:
            return addresses

        provider = _make_owned_provider(resolver)
        try:
            with pytest.raises(ProviderConfigurationError):
                await provider.translate_segment(_segment_request())
            # Fail closed: no socket was ever opened.
            assert seen == []
        finally:
            await provider.aclose()

    async def test_unsafe_answer_maps_to_non_retryable_configuration_code(self) -> None:
        """The stable §11.2 mapping: SSRF refusal is provider_configuration."""
        assert run_error_code(ProviderConfigurationError("probe")) == (
            TranslationRunErrorCode.PROVIDER_CONFIGURATION
        )
        # Regression guard: the mapping must not silently become transient.
        assert not ProviderConfigurationError.retryable

    async def test_non_public_literal_ip_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        provider = OpenAICompatibleTranslationProvider(
            base_url="http://127.0.0.1:9/v1",
            api_key=SECRET_KEY,
            model=MODEL,
        )
        try:
            with pytest.raises(ProviderConfigurationError):
                await provider.translate_segment(_segment_request())
            assert seen == []
        finally:
            await provider.aclose()

    async def test_embedded_credentials_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        provider = OpenAICompatibleTranslationProvider(
            base_url=f"https://user:pass@{HOSTNAME}/v1",
            api_key=SECRET_KEY,
            model=MODEL,
        )
        try:
            with pytest.raises(ProviderConfigurationError):
                await provider.translate_segment(_segment_request())
            assert seen == []
        finally:
            await provider.aclose()


class TestRealRequestPathDnsResolverFailures:
    async def test_transient_dns_resolver_failure_is_retryable_transport_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A resolver ``socket.gaierror`` is a network failure, not a policy
        violation: it maps to the retryable ``ProviderTransportError``
        (``provider_transient``) without any connection attempt."""
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)

        async def failing_resolver(host: str) -> tuple[str, ...]:
            raise socket.gaierror(-2, "Name or service not known")

        provider = _make_owned_provider(failing_resolver)
        try:
            with pytest.raises(ProviderTransportError) as exc_info:
                await provider.translate_segment(_segment_request())
            # Fail closed: the unpinned request was never sent.
            assert seen == []
            # Typed retry semantics for the worker's bounded budget.
            assert ProviderTransportError.retryable
            assert run_error_code(exc_info.value) == TranslationRunErrorCode.PROVIDER_TRANSIENT
            # SSRF posture is unchanged: the DNS failure is not a policy
            # refusal, so it must never degrade into the non-retryable
            # configuration error.
            assert not isinstance(exc_info.value, ProviderConfigurationError)
        finally:
            await provider.aclose()

    async def test_dns_recovery_revalidates_and_pins_on_retry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """After a transient DNS failure the next attempt re-validates and
        pins normally — the placeholder client survives the gaierror."""
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        dns_recovered = False

        async def eventually_resolving(host: str) -> tuple[str, ...]:
            if not dns_recovered:
                raise socket.gaierror(-3, "Temporary failure in name resolution")
            return (PUBLIC_IP,)

        provider = _make_owned_provider(eventually_resolving)
        try:
            with pytest.raises(ProviderTransportError):
                await provider.translate_segment(_segment_request())
            assert seen == []
            # DNS recovers; the retry validates and pins like any first use.
            dns_recovered = True
            with pytest.raises(ProviderTransportError):
                await provider.translate_segment(_segment_request())
            assert seen == [PUBLIC_IP]
        finally:
            await provider.aclose()


class TestRealRequestPathBypasses:
    async def test_literal_public_ip_needs_no_pinning(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A public literal IP already passed the policy; no pin map, plain client."""
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        provider = OpenAICompatibleTranslationProvider(
            base_url=f"http://{PUBLIC_IP}/v1",
            api_key=SECRET_KEY,
            model=MODEL,
        )
        try:
            with pytest.raises(ProviderTransportError):
                await provider.translate_segment(_segment_request())
            assert seen == [PUBLIC_IP]
            # No pinned backend was installed.
            assert not isinstance(
                provider._client._transport._pool._network_backend,  # noqa: SLF001
                PinnedNetworkBackend,
            )
        finally:
            await provider.aclose()

    async def test_injected_client_bypasses_validation(self) -> None:
        """An injected client owns its transport decisions (test doubles)."""
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": (
                                    '{"translated_text": "\\u0422\\u0435\\u043a\\u0441\\u0442.", '
                                    '"preservation": {"numbers_preserved": true, '
                                    '"citations_preserved": true, "formulas_preserved": true, '
                                    '"unicode_preserved": true}, "warnings": []}'
                                ),
                            }
                        }
                    ]
                },
            )

        # BASE_URL is a .test hostname that real DNS could never validate;
        # the injected MockTransport client must be used untouched.
        provider = OpenAICompatibleTranslationProvider(
            base_url=BASE_URL,
            api_key=SECRET_KEY,
            model=MODEL,
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        result = await provider.translate_segment(_segment_request())
        assert result.paragraph_id == PARAGRAPH_ID
        assert len(captured) == 1

    def test_local_provider_disables_the_policy(self) -> None:
        """The loopback local provider never passes the public-IP policy."""
        assert LocalLlamaServerTranslationProvider._ssrf_enforced is False
        assert OpenAICompatibleTranslationProvider._ssrf_enforced is True
