"""DNS-pinned HTTP clients for URLs validated by the SSRF safety policy.

:safety_func:`validate_url_safe_detailed` proves at validation time that every
DNS answer for the target hostname is a globally routable public address, but
a plain ``httpx.AsyncClient`` resolves the hostname **again** when it opens
the socket: a hostile authoritative DNS server could flip its answer between
the check and the connect (DNS rebinding). This module closes that window by
pinning the connection — the client built here connects its TCP socket
straight to the already-validated IP address, so no second DNS lookup ever
happens.

What stays untouched (and why it matters):

- TLS: ``start_tls`` still runs on the socket with ``server_hostname`` set to
  the original URL hostname, so SNI and certificate verification are
  unchanged;
- Host header: httpx builds it from the request URL, which is never rewritten;
- the safety policy itself: the pin map only redirects the TCP connect to an
  address that already passed the public-IP checks — every hostname outside
  the pin map fails closed with a connect error.

httpx 0.29 does not expose a way to inject a custom network backend, but the
httpcore pool it builds reads ``_network_backend`` lazily when the first
connection opens. Replacing that attribute before the first request is the
smallest seam that achieves pinning without reimplementing request/response
conversion, TLS setup or exception mapping (httpcore/httpx versions are
pinned by ``uv.lock``; the attribute is asserted at construction time in the
tests, so an upgrade that removes it fails loudly).
"""

from __future__ import annotations

import typing
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpcore
import httpx
from httpcore import SOCKET_OPTION, AnyIOBackend, AsyncNetworkStream

from .safety import ValidatedUrl


class PinnedNetworkBackend(AnyIOBackend):
    """Network backend that connects only to explicitly pinned addresses.

    ``pins`` maps a lowercase hostname to the single public IP that DNS
    validation proved safe for it. Any other host (including loopback,
    link-local and unvalidated names) is refused before any socket work.
    """

    def __init__(self, pins: Mapping[str, str]) -> None:
        super().__init__()
        self._pins: dict[str, str] = dict(pins)

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[SOCKET_OPTION] | None = None,
    ) -> AsyncNetworkStream:
        pinned_ip = self._pins.get(host.lower())
        if pinned_ip is None:
            raise httpcore.ConnectError(
                "connection to a host outside the validated pin map was blocked"
            )
        return await super().connect_tcp(pinned_ip, port, timeout, local_address, socket_options)


class PinnedHTTPTransport(httpx.AsyncHTTPTransport):
    """``httpx.AsyncHTTPTransport`` whose TCP connects go only to pinned IPs.

    Everything above the socket layer (URL, headers, TLS/SNI, exception
    mapping) behaves exactly like the standard transport; only address
    resolution is replaced by the pin map.
    """

    def __init__(self, pins: Mapping[str, str]) -> None:
        super().__init__()
        # httpx constructs the httpcore pool without exposing the network
        # backend; the pool reads it lazily on the first connection, so
        # swapping it here — before any request — is the pinning seam.
        self._pool._network_backend = PinnedNetworkBackend(pins)


def build_pinned_client(
    validated: ValidatedUrl, *, timeout: httpx.Timeout | None = None
) -> httpx.AsyncClient:
    """Build a client pinned to the validated IP of *validated*.

    ``timeout`` is optional and only configures the client's default request
    timeout (``None`` keeps the httpx default, exactly like before this
    parameter existed); it never changes what the pin map does.

    Raises:
        ValueError: when the validated URL has no hostname or no resolved
            addresses (literal-IP hosts need no pinning — build a plain
            client for those instead).
    """
    hostname = urlsplit(validated.url).hostname
    if hostname is None or not validated.addresses:
        raise ValueError("a pinned client needs a hostname and validated addresses")
    return httpx.AsyncClient(
        transport=PinnedHTTPTransport({hostname.lower(): validated.addresses[0]}),
        timeout=timeout,
    )


__all__ = ["PinnedHTTPTransport", "PinnedNetworkBackend", "build_pinned_client"]
