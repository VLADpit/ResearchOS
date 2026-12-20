"""Tests for the DNS-pinned probe client (T4.2-A SSRF rebinding hardening).

Covers :mod:`researchos.documents.openaccess.pinned_transport`: the pin map
redirects TCP connects to the already-validated public IP only, every host
outside the pin map fails closed, and :func:`validate_url_safe_detailed`
returns the single set of addresses the pinning relies on. No test touches
the network — ``anyio.connect_tcp`` is monkeypatched to record the connect
target and fail.
"""

import anyio
import httpcore
import pytest

from researchos.documents.openaccess.exceptions import UnsafeUrlError
from researchos.documents.openaccess.pinned_transport import (
    PinnedHTTPTransport,
    PinnedNetworkBackend,
    build_pinned_client,
)
from researchos.documents.openaccess.safety import (
    ValidatedUrl,
    validate_url_safe_detailed,
)

_PUBLIC_IP = "93.184.216.34"


async def _stub_connect(monkeypatch: pytest.MonkeyPatch, seen: list[str]) -> None:
    """Replace ``anyio.connect_tcp`` with a recorder that never opens a socket."""

    async def _fake_connect_tcp(
        remote_host: str, remote_port: int, *, local_host: str | None = None
    ) -> None:
        seen.append(remote_host)
        raise OSError("network is stubbed in tests")

    monkeypatch.setattr(anyio, "connect_tcp", _fake_connect_tcp)


class TestPinnedNetworkBackend:
    async def test_connects_to_the_pinned_ip_not_the_hostname(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The rebinding window closes: connect targets the validated IP."""
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        backend = PinnedNetworkBackend({"api.example.com": _PUBLIC_IP})
        with pytest.raises(httpcore.ConnectError):
            await backend.connect_tcp("api.example.com", 443)
        assert seen == [_PUBLIC_IP]

    @pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "evil.example.com"])
    async def test_hosts_outside_the_pin_map_fail_closed(
        self, monkeypatch: pytest.MonkeyPatch, host: str
    ) -> None:
        """Loopback/link-local/unvalidated hosts never reach a socket."""
        seen: list[str] = []
        await _stub_connect(monkeypatch, seen)
        backend = PinnedNetworkBackend({"api.example.com": _PUBLIC_IP})
        with pytest.raises(httpcore.ConnectError):
            await backend.connect_tcp(host, 80)
        assert seen == []


class TestPinnedHTTPTransport:
    def test_transport_wires_the_pinned_backend(self) -> None:
        transport = PinnedHTTPTransport({"api.example.com": _PUBLIC_IP})
        backend = transport._pool._network_backend
        assert isinstance(backend, PinnedNetworkBackend)
        assert backend._pins == {"api.example.com": _PUBLIC_IP}

    def test_build_pinned_client_pins_the_validated_hostname(self) -> None:
        validated = ValidatedUrl(url="https://api.example.com/v1", addresses=(_PUBLIC_IP,))
        client = build_pinned_client(validated)
        backend = client._transport._pool._network_backend
        assert isinstance(backend, PinnedNetworkBackend)
        assert backend._pins == {"api.example.com": _PUBLIC_IP}

    def test_build_pinned_client_rejects_literal_ip_urls(self) -> None:
        validated = ValidatedUrl(url="https://93.184.216.34/v1", addresses=())
        with pytest.raises(ValueError, match="hostname and validated addresses"):
            build_pinned_client(validated)


class TestValidateUrlSafeDetailed:
    async def test_returns_the_validated_addresses(self) -> None:
        async def _resolver(host: str) -> tuple[str, ...]:
            return (_PUBLIC_IP,)

        result = await validate_url_safe_detailed("https://api.example.com/v1", resolver=_resolver)
        assert result.url == "https://api.example.com/v1"
        assert result.addresses == (_PUBLIC_IP,)

    async def test_literal_ip_host_has_no_addresses_to_pin(self) -> None:
        result = await validate_url_safe_detailed("https://93.184.216.34/v1")
        assert result.addresses == ()

    @pytest.mark.parametrize(
        "addresses",
        [
            (_PUBLIC_IP, "127.0.0.1"),  # mixed public/loopback answer
            ("10.0.0.5",),  # private-only answer
            ("169.254.169.254",),  # link-local answer
        ],
    )
    async def test_mixed_or_non_public_answers_rejected(self, addresses: tuple[str, ...]) -> None:
        """Every DNS answer must be public — no mixed answer ever validates."""

        async def _resolver(host: str) -> tuple[str, ...]:
            return addresses

        with pytest.raises(UnsafeUrlError):
            await validate_url_safe_detailed("https://evil.example.com/v1", resolver=_resolver)

    async def test_empty_answer_rejected(self) -> None:
        async def _resolver(host: str) -> tuple[str, ...]:
            return ()

        with pytest.raises(UnsafeUrlError):
            await validate_url_safe_detailed("https://nx.example.com/v1", resolver=_resolver)
