"""SSRF safety validation for external Open Access URLs.

Every URL the backend is about to request — the initially discovered
candidate and every redirect target — passes through this validator:

- only ``http``/``https`` schemes are allowed; URLs with embedded credentials
  are rejected;
- literal IP hosts must be globally routable public addresses;
- hostnames are resolved through an injectable resolver and **every**
  returned address must be globally routable — private, loopback,
  link-local, multicast, reserved or unspecified ranges are rejected;
- the resolver is injectable so tests can simulate DNS answers that flip
  between validations (rebinding-style redirects) without real network I/O.

Limitation (documented by design): DNS is validated immediately before the
request, but the HTTP client resolves names again on connect, so a hostile
authoritative DNS server could in theory answer differently on the second
lookup (a rebinding window). The blast radius is bounded by the strict
scheme/IP policy, the absence of credentials, the 50 MiB size cap and the
PDF signature check; pinning the resolved IP into the connection would
require a custom transport and is a candidate hardening follow-up.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

from .exceptions import UnsafeUrlError

_ALLOWED_SCHEMES = frozenset({"http", "https"})

#: Resolver contract: hostname -> list of IP address strings. Tests inject
#: deterministic answers; production uses real DNS via :func:`_resolve_host`.
HostResolver = Callable[[str], Awaitable[tuple[str, ...]]]


async def _resolve_host(host: str) -> tuple[str, ...]:
    """Resolve *host* through the event loop's DNS resolver."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return tuple(addresses)


def _ip_is_public(address: str) -> bool:
    """Whether *address* is a globally routable public unicast IP."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return parsed.is_global


def validate_url_structure(url: str) -> str:
    """Validate scheme/credentials/hostname of *url*; return it unchanged.

    Raises:
        UnsafeUrlError: on a non-http(s) scheme, an empty hostname, embedded
            credentials or a literal IP host in a non-public range.
    """
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise UnsafeUrlError("URL could not be parsed") from exc
    if parts.scheme not in _ALLOWED_SCHEMES:
        raise UnsafeUrlError("only http and https URLs are allowed")
    if not parts.hostname:
        raise UnsafeUrlError("URL carries no hostname")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrlError("URLs with embedded credentials are not allowed")
    # Literal IP hosts are checked directly; hostnames are checked after DNS
    # resolution by validate_url_safe.
    try:
        literal_ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        literal_ip = None
    if literal_ip is not None and not _ip_is_public(literal_ip.compressed):
        raise UnsafeUrlError("URL points to a non-public IP address")
    return url


async def validate_url_safe(url: str, *, resolver: HostResolver | None = None) -> str:
    """Fully validate *url* (structure + DNS) before it is requested.

    Resolves the hostname (when it is not a literal IP) and rejects the URL
    when **any** resolved address is non-public, so a hostname with mixed
    public/private answers is never used.

    Raises:
        UnsafeUrlError: on any policy violation.
    """
    validate_url_structure(url)
    parts = urlsplit(url)
    hostname = parts.hostname or ""
    try:
        ipaddress.ip_address(hostname)
        return url  # literal IP already validated by structure check
    except ValueError:
        pass
    resolve = resolver if resolver is not None else _resolve_host
    addresses = await resolve(hostname)
    if not addresses:
        raise UnsafeUrlError("hostname could not be resolved")
    if not all(_ip_is_public(address) for address in addresses):
        raise UnsafeUrlError("hostname resolves to a non-public IP address")
    return url


def resolve_redirect(base_url: str, location: str) -> str:
    """Resolve a redirect ``Location`` header against *base_url*.

    Absolute and relative targets are both supported; the result is returned
    unchanged and must pass :func:`validate_url_safe` before use.
    """
    return urljoin(base_url, location.strip())


def sanitize_source_url(url: str, *, max_length: int = 2000) -> str:
    """Return a safe provenance form of *url* for persistence and display.

    Query and fragment components are stripped (they may carry access tokens
    or other sensitive parameters) and the result is truncated to *max_length*
    so it always fits the ``documents.source_url`` column.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url[:max_length]
    # Rebuild without query/fragment: scheme://netloc/path only.
    safe = f"{parts.scheme}://{parts.netloc}{parts.path}"
    return safe[:max_length]
