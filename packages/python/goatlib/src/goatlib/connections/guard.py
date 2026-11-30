"""Refuse user-supplied URLs that would make the server fetch from inside.

A WFS import runs in the worker, a saved connection is fetched by geoapi or a
worker, and geoapi and processes read raster files, so whatever address a user
types in is fetched from our network, not theirs: without a check,
`http://169.254.169.254/` or a cluster-internal service name reads back through
the server. Only http(s) addresses whose every resolved IP is globally routable
pass, and hosts a deployment lists on purpose.

`resolve_checked` hands back the IPs it checked, so a caller that connects to
one of them itself (the connections gateway) leaves no second lookup for a
rebinding DNS to answer differently. Hosts an administrator lists skip the
public-address check; they must still resolve. The two lists stay apart:
connections read only `CONNECTION_PRIVATE_HOSTS`
(`private_hosts_from_env`), the admin's intranet map services, while
`RASTER_PRIVATE_HOSTS` serves GOAT's own raster reads (it lists GOAT's
internal object store) and is never read or joined for connections, which
would let any user aim a connection at that store.

Every request of a saved connection and of a WFS copy goes through
`connections.fetch.UpstreamClient`, which connects to the checked IPs and
checks every redirect hop itself. Residuals of raster reads
(`goatlib.raster.source`), accepted for now: the name is resolved again when
GDAL connects (DNS rebinding), and GDAL follows HTTP redirects without asking
us.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import unicodedata
from collections.abc import Callable, Collection
from typing import Any
from urllib.parse import urlparse

from urllib3.util import parse_url


class UnsafeUrlError(ValueError):
    """The URL is not an http(s) address that resolves to public IPs only."""


class UnresolvableUrlError(UnsafeUrlError):
    """The URL's host did not resolve (no answer, or a name the resolver cannot
    encode): a network failure rather than a refused address. A subclass, so
    callers that only refuse catch it as `UnsafeUrlError`."""


# IPv6 forms that carry an IPv4 address in their last 32 bits and reach it (a
# NAT64 gateway translates them, a dual stack maps them): checked as that IPv4.
_CARRIES_IPV4 = tuple(
    ipaddress.IPv6Network(network)
    for network in (
        "::ffff:0:0/96",  # IPv4-mapped
        "::/96",  # IPv4-compatible
        "::ffff:0:0:0/96",  # IPv4-translated
        "64:ff9b::/96",  # NAT64, well-known prefix
    )
)
# NAT64's local-use prefix: where it carries the IPv4 depends on the prefix
# length a network chose, so no address in it counts as public.
_NAT64_LOCAL_USE = ipaddress.IPv6Network("64:ff9b:1::/48")


def _client_host(host: str | None) -> str | None:
    """`urllib.parse`'s host as urllib3 writes it: an IPv6 address in brackets,
    a zone id unquoted, a non-ASCII name in punycode."""
    if host is None:
        return None
    return parse_url(f"http://[{host}]" if ":" in host else f"http://{host}").host


def assert_unambiguous_url(url: str) -> None:
    """Raise `UnsafeUrlError` unless `url`, without the whitespace around it,
    reads the same to `urllib.parse` (this guard, GDAL) and to urllib3 (the
    HTTP client): no backslash, whitespace or control character inside it, and
    the same scheme, host and port for both. Resolves nothing."""
    text = url.strip()
    if any(c == "\\" or c.isspace() or unicodedata.category(c) == "Cc" for c in text):
        raise UnsafeUrlError(
            "The service address holds a backslash, a space or a control character"
        )
    try:
        parsed = urlparse(text)
        read = (parsed.scheme or None, _client_host(parsed.hostname), parsed.port)
        client = parse_url(text)
    except ValueError as exc:
        raise UnsafeUrlError("The service address is not a valid URL") from exc
    if read != (client.scheme, client.host, client.port):
        raise UnsafeUrlError("The service address is not a valid URL")


def _is_public(ip: str) -> bool:
    address = ipaddress.ip_address(ip)
    if isinstance(address, ipaddress.IPv6Address):
        if address in _NAT64_LOCAL_USE:
            return False
        if any(address in network for network in _CARRIES_IPV4):
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF).is_global
    return address.is_global


def _canonical_host(host: str) -> str:
    """A host as the allowlist compares it: lower case, without IPv6 brackets
    or a trailing dot, an IP literal in its canonical form."""
    host = host.strip().lower().removeprefix("[").removesuffix("]").removesuffix(".")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return host


def parse_private_hosts(value: str | None) -> frozenset[str]:
    """The comma separated hosts of a `CONNECTION_PRIVATE_HOSTS` value, in
    canonical form (`[FD00::1]` is `fd00::1`, `host.example.` is
    `host.example`); empty entries are ignored."""
    hosts = (_canonical_host(host) for host in (value or "").split(","))
    return frozenset(host for host in hosts if host)


def private_hosts_from_env() -> frozenset[str]:
    """`parse_private_hosts` of the `CONNECTION_PRIVATE_HOSTS` variable."""
    return parse_private_hosts(os.environ.get("CONNECTION_PRIVATE_HOSTS"))


def resolve_checked(
    url: str,
    *,
    private_hosts: Collection[str] = (),
    getaddrinfo: Callable[..., list[Any]] | None = None,
) -> list[str]:
    """The IPs `url`'s host resolves to, each once, in resolver order.

    Raises `UnsafeUrlError` unless `url` is http(s), reads the same to every
    parser (`assert_unambiguous_url`) and every IP is public (an
    IPv6 answer that carries an IPv4 address is checked as that IPv4), its
    subclass `UnresolvableUrlError` when the host does not resolve. A host
    in `private_hosts`, matched by the host the URL names (never by an IP it
    resolves to) with both sides in canonical form (`parse_private_hosts`),
    skips the public check but must still resolve. `getaddrinfo` defaults to
    `socket.getaddrinfo` as it is at the time of the call. Connect to a
    returned IP, not to the name, so that what was checked is what is reached.
    """
    if isinstance(private_hosts, str):
        # `host in "a.example.org"` would be a substring test allowing "a".
        raise TypeError("private_hosts must be a collection of host names")
    try:
        parsed = urlparse(url.strip())
    except ValueError as exc:  # an unclosed IPv6 bracket
        raise UnsafeUrlError("The service address cannot be read") from exc
    if parsed.scheme not in ("http", "https"):
        raise UnsafeUrlError("Only http and https service addresses can be used")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlError("The service address has no host")
    try:
        port = parsed.port
    except ValueError as exc:
        # Also a tile template's subdomain list (`{switch:a,b}`) in the host.
        raise UnsafeUrlError("The service address has an invalid port") from exc
    assert_unambiguous_url(url)

    try:
        infos = (getaddrinfo or socket.getaddrinfo)(
            host, port, proto=socket.IPPROTO_TCP
        )
    except (socket.gaierror, UnicodeError) as exc:
        raise UnresolvableUrlError(f"Could not resolve {host}") from exc

    # Strip an IPv6 zone id (`fe80::1%eth0`) before parsing.
    resolved = list(dict.fromkeys(str(info[4][0]).split("%", 1)[0] for info in infos))
    if not resolved:
        raise UnresolvableUrlError(f"Could not resolve {host}")
    allowed = {_canonical_host(name) for name in private_hosts}
    if _canonical_host(host) not in allowed and not all(map(_is_public, resolved)):
        raise UnsafeUrlError(f"{host} resolves to a non-public address")
    return resolved


def assert_public_http_url(url: str, private_hosts: Collection[str] = ()) -> None:
    """Raise `UnsafeUrlError` unless `url` is http(s), reads the same to every
    parser and resolves to public IPs (any IPs for a host in `private_hosts`)."""
    resolve_checked(url, private_hosts=private_hosts)
