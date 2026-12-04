"""The upstream client: pinned addresses, redirects, limits and the sign-in."""

import asyncio
import contextlib
import datetime
import gzip
import inspect
import ipaddress
import logging
import socket
import ssl
import threading
import time
import tracemalloc
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from goatlib.connections import fetch
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import (
    DOCUMENT_LIMITS,
    FEATURE_LIMITS,
    LEGEND_LIMITS,
    RANGE_LIMITS,
    TILE_LIMITS,
    VECTOR_TILE_LIMITS,
    Limits,
    UpstreamClient,
    UpstreamError,
    UpstreamResponse,
    document_from_error,
)
from goatlib.connections.guard import resolve_checked
from goatlib.connections.model import FetchedDocument

pytestmark = pytest.mark.unit

PUBLIC = "93.184.216.34"
PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"
URL = "https://geo.example.org/wms?x=1"
OK = b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 3\r\n\r\nPNG"

NONE = UpstreamAuth("none", "geo.example.org")
BASIC = UpstreamAuth("basic", "geo.example.org", "u", "s3cr3t")
QUERY_KEY = UpstreamAuth("api_key", "geo.example.org", key="s3cr3t")
HEADER_KEY = UpstreamAuth(
    "api_key", "geo.example.org", key="s3cr3t", key_in="header", key_name="X-Api-Key"
)

Answer = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


class FakeDns:
    """`resolve_checked` on a table instead of DNS: a host's answers are
    used one per lookup (the last one again; an empty answer fails the
    lookup), any other name resolves to PUBLIC and an IP literal to itself."""

    def __init__(
        self,
        answers: dict[str, list[list[str]]] | None = None,
        *,
        private_hosts: frozenset[str] = frozenset(),
    ) -> None:
        self.answers = {host: list(queue) for host, queue in (answers or {}).items()}
        self.private_hosts = private_hosts
        self.urls: list[str] = []

    def _getaddrinfo(
        self, host: str, port: int | None, proto: int = 0
    ) -> list[tuple[object, ...]]:
        queue = self.answers.get(host)
        if queue:
            ips = queue.pop(0) if len(queue) > 1 else queue[0]
            if not ips:
                raise socket.gaierror("no such host")
        else:
            try:
                ips = [str(ipaddress.ip_address(host))]
            except ValueError:
                ips = [PUBLIC]
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, 1, proto, "", (ip, 0))
            for ip in ips
        ]

    async def __call__(self, url: str) -> list[str]:
        self.urls.append(url)
        return resolve_checked(
            url, private_hosts=self.private_hosts, getaddrinfo=self._getaddrinfo
        )


class FakeStream(httpcore.AsyncNetworkStream):
    """One connection: records what is written and answers every request
    with the network's next canned response."""

    def __init__(self, network: "FakeNetwork", ip: str, port: int) -> None:
        self.network = network
        self.ip = ip
        self.port = port
        self.requests: list[bytes] = []
        self.server_hostname: str | None = None
        self.ssl_context: ssl.SSLContext | None = None
        self._pending: list[bytes] = []

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._pending.pop(0) if self._pending else b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if buffer.startswith(b"GET "):
            self.requests.append(buffer)
            self._pending.append(self.network.respond(buffer))

    async def aclose(self) -> None:
        pass

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.server_hostname = server_hostname
        self.ssl_context = ssl_context
        return self


class FakeNetwork(httpcore.AsyncNetworkBackend):
    """The sockets behind the pinned backend: records the address every
    connection is opened to."""

    def __init__(self, *responses: bytes) -> None:
        self.responses = list(responses) or [OK]
        self.streams: list[FakeStream] = []
        self._answered = 0

    def respond(self, request: bytes) -> bytes:
        self._answered += 1
        return self.responses[min(self._answered, len(self.responses)) - 1]

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = FakeStream(self, host, port)
        self.streams.append(stream)
        return stream

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise AssertionError("no unix sockets")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def head_line(request: bytes, name: bytes) -> bytes:
    """A header's value in a raw request."""
    for line in request.split(b"\r\n")[1:]:
        key, _, value = line.partition(b":")
        if key.strip().lower() == name:
            return value.strip()
    raise AssertionError(f"no {name!r} header")


class Upstream:
    """A MockTransport handler: answers in order (the last one again), every
    request recorded."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers[min(len(self.requests), len(self.answers)) - 1]
        response = answer(request)
        return await response if inspect.isawaitable(response) else response


def png(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"Content-Type": "image/png"}, content=b"PNG")


def answer(
    status: int = 200,
    content_type: str = "image/png",
    content: bytes = b"PNG",
    headers: dict[str, str] | None = None,
) -> Answer:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            headers={"Content-Type": content_type, **(headers or {})},
            content=content,
        )

    return respond


def redirect(location: str, status: int = 302) -> Answer:
    return lambda request: httpx.Response(status, headers={"Location": location})


def raw_redirect(location: str, status: int = 302) -> bytes:
    return (
        f"HTTP/1.1 {status} Found\r\nLocation: {location}\r\n"
        "Content-Length: 0\r\n\r\n"
    ).encode()


def chunks(total: int, size: int = 2**20) -> AsyncIterator[bytes]:
    """`total` bytes in pieces, without a Content-Length."""

    async def generate() -> AsyncIterator[bytes]:
        sent = 0
        while sent < total:
            piece = min(size, total - sent)
            sent += piece
            yield b"0" * piece

    return generate()


@asynccontextmanager
async def open_client(
    upstream: Upstream, *, private_hosts: frozenset[str] = frozenset()
) -> AsyncIterator[UpstreamClient]:
    """A client on a MockTransport: the HTTP side (redirects, sign-in,
    limits, errors) without the connection layer, so nothing is resolved."""
    client = UpstreamClient(
        private_hosts=private_hosts, _transport=httpx.MockTransport(upstream)
    )
    try:
        yield client
    finally:
        await client.aclose()


@asynccontextmanager
async def open_pinned(
    network: FakeNetwork,
    *,
    dns: Callable[[str], Awaitable[list[str]]] | None = None,
    private_hosts: frozenset[str] = frozenset(),
) -> AsyncIterator[UpstreamClient]:
    """A client on the real transport and connection pool, its sockets
    replaced by `network`."""
    client = UpstreamClient(
        private_hosts=private_hosts,
        resolve=dns or FakeDns(private_hosts=private_hosts),
        network_backend=network,
    )
    try:
        yield client
    finally:
        await client.aclose()


async def get(
    client: UpstreamClient,
    url: str = URL,
    *,
    auth: UpstreamAuth = NONE,
    limits: Limits = TILE_LIMITS,
    connection_id: object = None,
) -> UpstreamResponse:
    return await client.get(
        url,
        auth=auth,
        limits=limits,
        connection_id=connection_id,  # type: ignore[arg-type]
    )


def signed(request: httpx.Request) -> bool:
    """Whether the request carries any form of the test sign-in."""
    return (
        "authorization" in request.headers
        or "x-api-key" in request.headers
        or "s3cr3t" in str(request.url)
    )


# The address and the pinned connection


async def test_private_address_refused() -> None:
    network = FakeNetwork()
    dns = FakeDns({"geo.example.org": [["10.0.0.5"]]})
    async with open_pinned(network, dns=dns) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "refused")
    assert caught.value.network is True
    assert network.streams == []


async def test_dns_failure_is_a_network_failure() -> None:
    network = FakeNetwork()
    dns = FakeDns({"geo.example.org": [[]]})
    async with open_pinned(network, dns=dns) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "upstream_error")
    assert caught.value.network is True
    assert document_from_error(URL, caught.value).failure == "network"
    assert network.streams == []


async def test_connects_to_checked_ip_once() -> None:
    # The second answer would be refused: the connection, opened to the first
    # checked address, is reused for the same host without a second lookup.
    dns = FakeDns({"geo.example.org": [[PUBLIC], ["10.0.0.1"]]})
    network = FakeNetwork()
    async with open_pinned(network, dns=dns) as client:
        first = await get(client)
        second = await get(client, "https://geo.example.org/wms?x=2")
    assert len(dns.urls) == 1
    (stream,) = network.streams
    assert (stream.ip, stream.port) == (PUBLIC, 443)
    # The URL, the TLS server name and the certificate check keep the name.
    assert stream.server_hostname == "geo.example.org"
    assert stream.ssl_context is not None
    assert stream.ssl_context.check_hostname is True
    assert stream.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert [request.split(b"\r\n")[0] for request in stream.requests] == [
        b"GET /wms?x=1 HTTP/1.1",
        b"GET /wms?x=2 HTTP/1.1",
    ]
    assert head_line(stream.requests[0], b"host") == b"geo.example.org"
    assert (first.status, first.body, first.content_type) == (200, b"PNG", "image/png")
    assert second.body == b"PNG"
    assert first.seconds >= 0


async def test_a_connection_lives_on_while_the_host_now_resolves_privately() -> None:
    # Reuse never resolves again, so a host whose next answer is private keeps
    # its first, checked connection while that connection lives; once it is
    # closed, the next connection is resolved and checked again.
    dns = FakeDns({"geo.example.org": [[PUBLIC], ["10.0.0.1"]]})
    closes = OK.replace(b"Content-Length", b"Connection: close\r\nContent-Length")
    network = FakeNetwork(OK, closes, OK)
    async with open_pinned(network, dns=dns) as client:
        await get(client)
        await get(client)
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert caught.value.outcome == "refused"
    assert len(dns.urls) == 2
    (stream,) = network.streams
    assert stream.ip == PUBLIC
    assert len(stream.requests) == 2


async def test_two_host_names_on_one_address_never_share_a_connection() -> None:
    network = FakeNetwork()
    async with open_pinned(network) as client:
        await get(client, "https://a.example.org/")
        await get(client, "https://b.example.org/")
        await get(client, "https://a.example.org/")
    assert [(s.ip, s.server_hostname) for s in network.streams] == [
        (PUBLIC, "a.example.org"),
        (PUBLIC, "b.example.org"),
    ]
    assert [len(s.requests) for s in network.streams] == [2, 1]


async def test_ipv6_answer_and_port_are_kept() -> None:
    dns = FakeDns({"geo.example.org": [[PUBLIC_V6]]})
    network = FakeNetwork()
    async with open_pinned(network, dns=dns) as client:
        await get(client, "https://geo.example.org:8443/wms")
    (stream,) = network.streams
    assert (stream.ip, stream.port) == (PUBLIC_V6, 8443)
    assert stream.server_hostname == "geo.example.org"
    assert head_line(stream.requests[0], b"host") == b"geo.example.org:8443"


async def test_resolver_gets_only_the_host_and_port() -> None:
    dns = FakeDns()
    async with open_pinned(FakeNetwork(), dns=dns) as client:
        await get(client, auth=QUERY_KEY)
        await get(client, "http://[2606:2800:220:1:248:1893:25c8:1946]:8080/")
    assert dns.urls == [
        "http://geo.example.org:443/",
        f"http://[{PUBLIC_V6}]:8080/",
    ]


async def test_the_host_checked_is_the_host_sent() -> None:
    # An IDN host is checked, named in TLS and sent in the form httpx sends.
    dns = FakeDns()
    network = FakeNetwork()
    async with open_pinned(network, dns=dns) as client:
        await get(client, "https://Bücher.example/wms")
    assert dns.urls == ["http://xn--bcher-kva.example:443/"]
    (stream,) = network.streams
    assert stream.server_hostname == "xn--bcher-kva.example"
    assert head_line(stream.requests[0], b"host") == b"xn--bcher-kva.example"


@pytest.mark.parametrize(
    "url",
    [
        "http://[v1.x]/",  # IPvFuture: urllib reads the host v1.x
        "http://geo%20example.org/",  # percent-encoded host
        "http://[fe80::1%25eth0]/",  # IPv6 zone id
        # A parser differential: urllib reads the host 93.184.216.34, httpx
        # the user info "127.0.0.1\" before it. Refused for its user info, so
        # nothing is resolved and no connection is opened.
        "http://127.0.0.1\\@93.184.216.34/",
        "https://u:p@geo.example.org/",  # user info would become a sign-in
        "http://a b.example.org/",
        "http://evil.example.com\\.geo.example.org/",
        "http://geo.example.org\t/x",
        "http://geo.example.org:99999/",
        "ftp://geo.example.org/",
        "file:///etc/passwd",
        "geo.example.org/wms",
        "http:///wms",
    ],
)
async def test_unreadable_or_ambiguous_address_refused(url: str) -> None:
    network = FakeNetwork()
    dns = FakeDns()
    async with open_pinned(network, dns=dns) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client, url)
    assert (caught.value.status, caught.value.outcome) == (502, "refused")
    assert caught.value.network is True
    assert dns.urls == []
    assert network.streams == []


async def test_default_resolver_refuses_nat64_internal_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 64:ff9b::a00:5 carries 10.0.0.5: checked as that IPv4.
    def nat64(
        host: str, port: int | None, **kwargs: object
    ) -> list[tuple[object, ...]]:
        return [(socket.AF_INET6, 1, 6, "", ("64:ff9b::a00:5", 0, 0, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", nat64)
    network = FakeNetwork()
    client = UpstreamClient(private_hosts=frozenset(), network_backend=network)
    try:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    finally:
        await client.aclose()
    assert (caught.value.outcome, caught.value.network) == ("refused", True)
    assert network.streams == []


def test_private_hosts_must_be_a_collection() -> None:
    with pytest.raises(TypeError):
        UpstreamClient(private_hosts="wms.internal.example")


async def test_resolve_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "CONNECT_TIMEOUT", 0.05)

    async def hanging(url: str) -> list[str]:
        await asyncio.sleep(5)
        return [PUBLIC]

    network = FakeNetwork()
    async with open_pinned(network, dns=hanging) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (504, "timeout")
    assert caught.value.network is True
    assert network.streams == []


async def test_lookups_run_on_their_own_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A lookup outlives its timeout until the system resolver gives up. On
    # the default executor, a flood of slow names would hold every thread
    # geoapi's other work (layer metadata, tiles) runs on.
    monkeypatch.setattr(fetch, "CONNECT_TIMEOUT", 0.05)
    release = threading.Event()
    threads: set[str] = set()

    def slow(host: str, port: int | None, **kwargs: object) -> list[object]:
        threads.add(threading.current_thread().name)
        release.wait(10)
        raise socket.gaierror("no answer")

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    client = UpstreamClient(private_hosts=frozenset(), network_backend=FakeNetwork())
    try:
        results = await asyncio.gather(
            *(get(client, f"https://h{n}.example.org/") for n in range(40)),
            return_exceptions=True,
        )
        assert all(isinstance(result, UpstreamError) for result in results)
        started = time.monotonic()
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 2)
        assert time.monotonic() - started < 0.5
    finally:
        release.set()
        await client.aclose()
    assert threads
    assert all(name.startswith("connection-dns") for name in threads)
    assert len(threads) <= fetch.DNS_THREADS


# Redirects


async def test_redirect_to_private_refused() -> None:
    network = FakeNetwork(raw_redirect("http://10.0.0.1/"), OK)
    async with open_pinned(network) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "refused")
    assert caught.value.network is True
    assert [stream.ip for stream in network.streams] == [PUBLIC]


@pytest.mark.parametrize(
    ("location", "outcome"),
    [
        ("https://u:p@other.example.org/", "refused"),
        ("file:///etc/passwd", "refused"),
        # httpx reads the Location itself and calls this a protocol error.
        ("http://[v1.x]/", "upstream_error"),
    ],
)
async def test_redirect_to_unusable_address_refused(
    location: str, outcome: str
) -> None:
    upstream = Upstream(redirect(location), png)
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, outcome)
    assert len(upstream.requests) == 1


@pytest.mark.parametrize(
    ("auth", "location"),
    [
        (BASIC, "https://other.example.org/wms"),
        # A service that echoes the key into a redirect to another host.
        (QUERY_KEY, "https://other.example.org/wms?apikey=s3cr3t&x=1"),
    ],
    ids=["basic", "query_key"],
)
async def test_cross_host_redirect_drops_credentials(
    auth: UpstreamAuth, location: str
) -> None:
    upstream = Upstream(redirect(location), png)
    async with open_client(upstream) as client:
        await get(client, auth=auth)
    first, second = upstream.requests
    assert signed(first)
    assert "authorization" not in second.headers
    assert "apikey" not in str(second.url)
    assert not signed(second)
    assert second.headers["host"] == "other.example.org"


@pytest.mark.parametrize(
    ("auth", "location"),
    [
        (BASIC, "http://geo.example.org/wms"),
        (QUERY_KEY, "http://geo.example.org/wms?apikey=s3cr3t"),
    ],
    ids=["basic", "query_key"],
)
async def test_https_to_http_redirect_drops_credentials(
    auth: UpstreamAuth, location: str
) -> None:
    upstream = Upstream(redirect(location), png)
    async with open_client(upstream) as client:
        await get(client, auth=auth)
    first, second = upstream.requests
    assert signed(first)
    assert second.url.scheme == "http"
    assert "authorization" not in second.headers
    assert "apikey" not in str(second.url)


async def test_https_only_sign_in_never_follows_to_http_on_a_listed_host() -> None:
    """A grant seals an https sign-in as https only: a redirect to plain
    http on the same host goes unsigned, even when the administrator lists
    the host for plain http; without the seal it would be signed."""
    location = "http://geo.example.org/wms"
    listed = frozenset({"geo.example.org"})
    sealed = replace(BASIC, https_only=True)
    upstream = Upstream(redirect(location), png)
    async with open_client(upstream, private_hosts=listed) as client:
        await get(client, auth=sealed)
    first, second = upstream.requests
    assert signed(first)
    assert second.url.scheme == "http"
    assert not signed(second)
    unsealed = Upstream(redirect(location), png)
    async with open_client(unsealed, private_hosts=listed) as client:
        await get(client, auth=BASIC)
    assert signed(unsealed.requests[1])


async def test_relative_redirect_keeps_the_sign_in() -> None:
    upstream = Upstream(redirect("/other?apikey=old&y=2", 301), png)
    async with open_client(upstream) as client:
        await get(client, auth=QUERY_KEY)
    _, second = upstream.requests
    assert second.headers["host"] == "geo.example.org"
    assert second.url.host == "geo.example.org"
    # The stale key is replaced by the sign-in's, exactly once.
    assert second.url.query == b"y=2&apikey=s3cr3t"


async def test_every_hop_is_resolved_and_pinned() -> None:
    dns = FakeDns({"other.example.org": [[PUBLIC_V6]]})
    network = FakeNetwork(
        raw_redirect("https://other.example.org/a", 307),
        raw_redirect("https://third.example.org/b", 308),
        OK,
    )
    async with open_pinned(network, dns=dns) as client:
        await get(client)
    assert dns.urls == [
        "http://geo.example.org:443/",
        "http://other.example.org:443/",
        "http://third.example.org:443/",
    ]
    assert [(s.ip, s.server_hostname) for s in network.streams] == [
        (PUBLIC, "geo.example.org"),
        (PUBLIC_V6, "other.example.org"),
        (PUBLIC, "third.example.org"),
    ]


async def test_too_many_redirects() -> None:
    upstream = Upstream(redirect("https://geo.example.org/again"))
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "upstream_error")
    assert caught.value.network is False
    assert len(upstream.requests) == fetch.MAX_REDIRECTS + 1


# Limits


@pytest.mark.parametrize("declared", [True, False], ids=["length", "chunked"])
async def test_size_cap(declared: bool) -> None:
    size = 11 * 2**20

    def big(request: httpx.Request) -> httpx.Response:
        content = b"0" * size if declared else chunks(size)
        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=content
        )

    async with open_client(Upstream(big)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "upstream_error")
    assert caught.value.network is False


async def test_content_type_checked() -> None:
    async with open_client(Upstream(answer(content_type="text/html"))) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client, limits=TILE_LIMITS)
    assert (caught.value.status, caught.value.network) == (502, False)

    # Only the media type counts, not its parameters.
    sneaky = answer(content_type="text/html; x=image/")
    async with open_client(Upstream(sneaky)) as client:
        with pytest.raises(UpstreamError):
            await get(client, limits=TILE_LIMITS)

    for content_type in ("application/vnd.ogc.wms_xml", "text/html; charset=utf-8"):
        upstream = Upstream(answer(content_type=content_type, content=b"<html/>"))
        async with open_client(upstream) as client:
            response = await get(client, limits=DOCUMENT_LIMITS)
        assert response.body == b"<html/>"
        assert response.content_type == content_type
        assert response.to_document(URL) == FetchedDocument(
            url=URL, status=200, body=b"<html/>"
        )


@pytest.mark.parametrize("limits", [TILE_LIMITS, LEGEND_LIMITS], ids=["tile", "legend"])
@pytest.mark.parametrize(
    "content_type", ["image/svg+xml", "IMAGE/SVG+XML; charset=utf-8", "image/svg"]
)
async def test_svg_is_no_tile_or_legend(limits: Limits, content_type: str) -> None:
    # The gateway serves tiles and legends from its own origin, and an SVG
    # can carry script.
    svg = answer(content_type=content_type, content=b"<svg/>")
    async with open_client(Upstream(svg)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client, limits=limits)
    assert (caught.value.status, caught.value.network) == (502, False)
    async with open_client(Upstream(png)) as client:
        assert (await get(client, limits=limits)).body == b"PNG"


@pytest.mark.parametrize("limits", [TILE_LIMITS, LEGEND_LIMITS], ids=["tile", "legend"])
@pytest.mark.parametrize(
    "content_type",
    [
        # A browser takes the last valid type of a list: HTML here.
        "image/png, text/html",
        "image/png,application/xhtml+xml",
        # The list hides behind a parameter; the media type alone looks fine.
        "image/png;q=1, text/html",
        "x-image/html",
        "image/png html",
        "image/",
    ],
)
async def test_content_type_must_be_one_image_type(
    limits: Limits, content_type: str
) -> None:
    upstream = Upstream(answer(content_type=content_type))
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client, limits=limits)
    assert (caught.value.status, caught.value.network) == (502, False)


@pytest.mark.parametrize("limits", [TILE_LIMITS, LEGEND_LIMITS], ids=["tile", "legend"])
async def test_two_content_type_headers_refused(limits: Limits) -> None:
    def two(request: httpx.Request) -> httpx.Response:
        headers = [("Content-Type", "image/png"), ("Content-Type", "text/html")]
        return httpx.Response(200, headers=headers, content=b"PNG")

    async with open_client(Upstream(two)) as client:
        with pytest.raises(UpstreamError):
            await get(client, limits=limits)


@pytest.mark.parametrize(
    ("content_type", "taken"),
    [
        ("application/vnd.mapbox-vector-tile", True),
        ("application/x-protobuf", True),
        ("application/octet-stream", True),
        ("image/png", False),
        ("text/html", False),
        ("application/x-protobuf, text/html", False),
    ],
)
async def test_vector_tiles_take_vector_tile_types_only(
    content_type: str, taken: bool
) -> None:
    upstream = Upstream(answer(content_type=content_type, content=b"\x1a\x00"))
    async with open_client(upstream) as client:
        if taken:
            response = await get(client, limits=VECTOR_TILE_LIMITS)
            assert response.body == b"\x1a\x00"
        else:
            with pytest.raises(UpstreamError):
                await get(client, limits=VECTOR_TILE_LIMITS)
    assert upstream.requests[0].headers["accept"] == VECTOR_TILE_LIMITS.accept
    # An image tile is never a vector tile either.
    upstream = Upstream(answer(content_type="application/x-protobuf"))
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError):
            await get(client, limits=TILE_LIMITS)


async def test_a_range_takes_any_type_and_names_its_etag() -> None:
    upstream = Upstream(
        answer(
            status=206,
            content_type="binary/octet-stream",
            content=b"PMTiles",
            headers={"ETag": '"abc"'},
        )
    )
    async with open_client(upstream) as client:
        response = await client.get(
            URL,
            auth=NONE,
            limits=RANGE_LIMITS,
            connection_id=None,
            extra_headers={"Range": "bytes=0-6", "Accept-Encoding": "identity"},
        )
    assert (response.status, response.body, response.etag) == (206, b"PMTiles", '"abc"')
    sent = upstream.requests[0].headers
    assert (sent["range"], sent["accept-encoding"]) == ("bytes=0-6", "identity")
    async with open_client(Upstream(png)) as client:
        assert (await get(client)).etag is None


async def test_the_checked_media_type_is_what_comes_back() -> None:
    upstream = Upstream(answer(content_type="Image/PNG; charset=binary"))
    async with open_client(upstream) as client:
        response = await get(client, limits=TILE_LIMITS)
    assert response.content_type == "image/png"


# Compressed answers: decoded here, in steps no larger than the cap allows.
# Their bodies are streams: httpx reads (and decodes) a response built from
# bytes when it is made, so only a stream reaches the client's decoder.


def gzipped(data: bytes) -> bytes:
    return gzip.compress(data, 1)


def gzipped_zeros(total: int) -> bytes:
    """`total` zero bytes, gzip-compressed without holding them at once."""
    compressor = zlib.compressobj(9, zlib.DEFLATED, zlib.MAX_WBITS | 16)
    block = b"\0" * 2**20
    parts = [compressor.compress(block) for _ in range(total // 2**20)]
    return b"".join([*parts, compressor.flush()])


def encoded(
    body: bytes | AsyncIterator[bytes],
    coding: str | list[tuple[str, str]],
    content_type: str = "image/png",
) -> Answer:
    headers = coding if isinstance(coding, list) else [("Content-Encoding", coding)]

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers=[("Content-Type", content_type), *headers], content=body
        )

    return respond


def pieces(data: bytes, size: int) -> AsyncIterator[bytes]:
    async def generate() -> AsyncIterator[bytes]:
        for start in range(0, len(data), size):
            yield data[start : start + size]

    return generate()


async def peak_while(call: Awaitable[object]) -> tuple[int, BaseException | None]:
    """The highest traced allocation while `call` runs, and what it raised."""
    tracemalloc.start()
    try:
        await call
        raised = None
    except Exception as exc:
        raised = exc
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak, raised


@pytest.mark.parametrize(
    "coding",
    ["gzip, gzip", [("Content-Encoding", "gzip"), ("Content-Encoding", "gzip")]],
    ids=["list", "two_headers"],
)
async def test_stacked_codings_refused_without_decoding(
    coding: str | list[tuple[str, str]],
) -> None:
    # Each layer multiplies: a few hundred bytes would decode to gigabytes.
    body = pieces(gzipped(gzipped_zeros(64 * 2**20)), 2**16)
    async with open_client(Upstream(encoded(body, coding))) as client:
        peak, raised = await peak_while(get(client))
    assert isinstance(raised, UpstreamError)
    assert (raised.status, raised.outcome, raised.network) == (
        502,
        "upstream_error",
        False,
    )
    assert peak < 2**20


async def test_one_gzip_layer_over_the_cap_is_cut_in_bounded_steps() -> None:
    # 64 MiB of zeros in one compressed chunk of a few dozen KiB.
    body = pieces(gzipped_zeros(64 * 2**20), 2**16)
    async with open_client(Upstream(encoded(body, "gzip"))) as client:
        peak, raised = await peak_while(get(client, limits=TILE_LIMITS))
    assert isinstance(raised, UpstreamError)
    assert (raised.status, raised.outcome) == (502, "upstream_error")
    # The body collected up to the cap plus one decoded step of at most the
    # cap, never the whole 64 MiB.
    assert peak < 3 * TILE_LIMITS.max_bytes


@pytest.mark.parametrize(
    ("coding", "compress"),
    [
        ("gzip", gzipped),
        ("deflate", zlib.compress),
        # Raw deflate without the zlib wrapper, which servers also send.
        ("deflate", lambda data: zlib.compress(data)[2:-4]),
        ("identity, gzip", gzipped),
        ("GZIP", gzipped),
    ],
    ids=["gzip", "deflate", "raw_deflate", "identity_gzip", "upper_case"],
)
async def test_a_compressed_body_under_the_cap_is_decoded(
    coding: str, compress: Callable[[bytes], bytes]
) -> None:
    data = bytes(range(256)) * 4096  # 1 MiB
    body = pieces(compress(data), 1000)
    upstream = Upstream(encoded(body, coding))
    async with open_client(upstream) as client:
        response = await get(client, limits=TILE_LIMITS)
    assert response.body == data
    # Only the codings this client decodes are asked for.
    assert upstream.requests[0].headers["accept-encoding"] == "gzip, deflate"


@pytest.mark.parametrize("coding", ["br", "zstd", "compress", "x-gzip", "gzip;q=1"])
async def test_an_unknown_coding_refused(coding: str) -> None:
    async with open_client(Upstream(encoded(pieces(b"PNG", 3), coding))) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "upstream_error")
    assert caught.value.network is False


async def test_a_broken_compressed_body_refused() -> None:
    broken = encoded(pieces(b"not gzip at all", 4), "gzip")
    async with open_client(Upstream(broken)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "upstream_error")
    assert caught.value.network is False
    assert caught.value.__cause__ is None


async def test_raw_bytes_are_capped_too() -> None:
    # After the end of the compressed stream nothing decodes, so only a cap
    # on the bytes received stops it.
    body = gzipped(b"PNG") + b"\0" * (TILE_LIMITS.max_bytes + 1)
    upstream = Upstream(encoded(pieces(body, 2**20), "gzip"))
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (502, "upstream_error")


async def test_concurrency_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "PER_CONNECTION", 8)
    monkeypatch.setattr(fetch, "QUEUE_TIMEOUT", 0.05)
    release = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        await release.wait()
        return png(request)

    upstream = Upstream(slow)
    connection = uuid4()
    async with open_client(upstream) as client:
        held = [
            asyncio.create_task(get(client, connection_id=connection)) for _ in range(8)
        ]
        async with asyncio.timeout(2):
            while len(upstream.requests) < 8:
                await asyncio.sleep(0)
        with pytest.raises(UpstreamError) as caught:
            await get(client, connection_id=connection)
        # Another connection, and a request for no connection, still go out.
        others = [
            asyncio.create_task(get(client, connection_id=uuid4())),
            asyncio.create_task(get(client, connection_id=None)),
        ]
        async with asyncio.timeout(2):
            while len(upstream.requests) < 10:
                await asyncio.sleep(0)
        release.set()
        await asyncio.gather(*held, *others)
        assert client._slots == {}
    assert (caught.value.status, caught.value.outcome) == (503, "refused")
    assert caught.value.network is False


async def test_download_streams_to_file(tmp_path: Path) -> None:
    size = 3 * 2**20

    def page(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Type": "application/json"}, content=chunks(size)
        )

    async with open_client(Upstream(page)) as client:
        dest = tmp_path / "page.json"
        response = await client.download(
            "https://geo.example.org/wfs", dest, auth=NONE, limits=FEATURE_LIMITS
        )
        assert dest.stat().st_size == size
        assert (response.status, response.body) == (200, b"")
        assert response.content_type == "application/json"

        capped = tmp_path / "capped.json"
        with pytest.raises(UpstreamError) as caught:
            await client.download(
                "https://geo.example.org/wfs",
                capped,
                auth=NONE,
                limits=Limits(2 * 2**20, 120, ("json",)),
            )
    assert caught.value.status == 502
    assert not capped.exists()


async def test_real_transport_opens_and_closes() -> None:
    client = UpstreamClient(private_hosts=frozenset())
    await client.aclose()


def write_ca(
    path: Path, common_name: str
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """A throwaway self-signed CA certificate (PEM) at ``path``, and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return certificate, key


def write_server_certificate(
    directory: Path, ca: x509.Certificate, ca_key: ec.EllipticCurvePrivateKey
) -> tuple[Path, Path]:
    """A certificate for ``localhost`` signed by ``ca``: the files of the
    certificate and of its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_file = directory / "server.pem"
    key_file = directory / "server-key.pem"
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


@asynccontextmanager
async def tls_server(cert_file: Path, key_file: Path) -> AsyncIterator[int]:
    """A TLS server on a free local port, which closes every connection once
    the handshake is done; yields the port."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)

    async def close(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()

    server = await asyncio.start_server(close, "127.0.0.1", 0, ssl=context)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


async def handshake(port: int, context: ssl.SSLContext) -> None:
    """Connects to ``localhost`` on ``port`` with ``context``; raises
    ``ssl.SSLCertVerificationError`` when the certificate is not trusted."""
    _, writer = await asyncio.open_connection(
        "127.0.0.1", port, ssl=context, server_hostname="localhost"
    )
    with contextlib.suppress(OSError):
        writer.close()
        await writer.wait_closed()


def trusted_names(context: ssl.SSLContext) -> set[str]:
    """The common names of the CAs a context trusts."""
    return {
        value
        for certificate in context.get_ca_certs()
        for rdn in certificate["subject"]
        for key, value in rdn
        if key == "commonName"
    }


async def test_the_company_ca_is_trusted_on_top_of_the_system_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "company-ca.pem"
    write_ca(bundle, "GOAT test company CA")
    system = trusted_names(httpx.create_ssl_context(trust_env=True))
    assert system and "GOAT test company CA" not in system
    monkeypatch.setenv("GOAT_CA_BUNDLE", str(bundle))
    network = FakeNetwork()
    async with open_pinned(network) as client:
        await get(client)
    (stream,) = network.streams
    assert stream.ssl_context is not None
    assert stream.ssl_context.check_hostname is True
    assert stream.ssl_context.verify_mode == ssl.CERT_REQUIRED
    trusted = trusted_names(stream.ssl_context)
    assert "GOAT test company CA" in trusted
    assert system <= trusted


async def test_a_server_signed_by_the_company_ca_is_trusted_with_the_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca, ca_key = write_ca(tmp_path / "company-ca.pem", "GOAT test company CA")
    cert_file, key_file = write_server_certificate(tmp_path, ca, ca_key)
    monkeypatch.setenv("GOAT_CA_BUNDLE", str(tmp_path / "company-ca.pem"))
    async with tls_server(cert_file, key_file) as port:
        await handshake(port, fetch._ssl_context())
        # Without the bundle the same server is refused.
        monkeypatch.delenv("GOAT_CA_BUNDLE")
        with pytest.raises(ssl.SSLCertVerificationError):
            await handshake(port, fetch._ssl_context())


@pytest.mark.parametrize("value", [None, ""])
async def test_without_a_company_ca_only_the_usual_store_is_trusted(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("GOAT_CA_BUNDLE", raising=False)
    else:
        monkeypatch.setenv("GOAT_CA_BUNDLE", value)
    network = FakeNetwork()
    async with open_pinned(network) as client:
        await get(client)
    (stream,) = network.streams
    assert stream.ssl_context is not None
    assert trusted_names(stream.ssl_context) == trusted_names(
        httpx.create_ssl_context(trust_env=True)
    )


async def check_unusable_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bundle: Path,
) -> str:
    """Sets ``bundle`` (which cannot be loaded) as GOAT_CA_BUNDLE and checks
    that the client still starts and verifies against the usual store, that
    one error names the path, and that a server signed by the CA the bundle
    should have held is refused. Returns the logged message."""
    ca, ca_key = write_ca(tmp_path / "real-ca.pem", "GOAT test company CA")
    cert_file, key_file = write_server_certificate(tmp_path, ca, ca_key)
    monkeypatch.setenv("GOAT_CA_BUNDLE", str(bundle))
    caplog.set_level(logging.ERROR)
    network = FakeNetwork()
    async with open_pinned(network) as client:
        await get(client)
    (stream,) = network.streams
    context = stream.ssl_context
    assert context is not None
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert trusted_names(context) == trusted_names(
        httpx.create_ssl_context(trust_env=True)
    )
    errors = [r for r in caplog.records if r.name == fetch.logger.name]
    assert [r.levelno for r in errors] == [logging.ERROR]
    message = errors[0].getMessage()
    assert str(bundle) in message
    async with tls_server(cert_file, key_file) as port:
        with pytest.raises(ssl.SSLCertVerificationError):
            await handshake(port, context)
    return message


async def test_a_missing_company_ca_file_is_logged_and_never_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    message = await check_unusable_bundle(
        tmp_path, monkeypatch, caplog, tmp_path / "missing.pem"
    )
    assert "No such file or directory" in message


async def test_a_company_ca_file_without_certificates_is_logged_and_never_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bundle = tmp_path / "empty.pem"
    bundle.write_text("not a certificate\n")
    message = await check_unusable_bundle(tmp_path, monkeypatch, caplog, bundle)
    assert "not a certificate" not in message


async def test_connections_are_reused_per_host_name_only() -> None:
    # Real sockets: the same host name reuses its connection, another host
    # name on the same address gets its own.
    connections: list[list[bytes]] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        hosts: list[bytes] = []
        connections.append(hosts)
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"host:"):
                        hosts.append(line.split(b":", 1)[1].strip())
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n"
                    b"Content-Length: 3\r\n\r\nPNG"
                )
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def loopback(url: str) -> list[str]:
        return ["127.0.0.1"]

    client = UpstreamClient(private_hosts=frozenset(), resolve=loopback)
    try:
        for host in ("a.example.org", "a.example.org", "b.example.org"):
            response = await get(client, f"http://{host}:{port}/")
            assert response.body == b"PNG"
    finally:
        await client.aclose()
        server.close()
        await server.wait_closed()
    assert connections == [
        [f"a.example.org:{port}".encode()] * 2,
        [f"b.example.org:{port}".encode()],
    ]


async def test_open_connections_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    # Requests without a connection (inspect, downloads) share one pool: past
    # its cap a request waits QUEUE_TIMEOUT for a free connection, then 503.
    monkeypatch.setattr(fetch, "MAX_CONNECTIONS", 1)
    monkeypatch.setattr(fetch, "QUEUE_TIMEOUT", 0.05)
    received = asyncio.Event()
    release = asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            received.set()
            await release.wait()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n"
                b"Content-Length: 3\r\n\r\nPNG"
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def loopback(url: str) -> list[str]:
        return ["127.0.0.1"]

    client = UpstreamClient(private_hosts=frozenset(), resolve=loopback)
    try:
        held = asyncio.create_task(get(client, f"http://a.example.org:{port}/"))
        async with asyncio.timeout(2):
            await received.wait()
        with pytest.raises(UpstreamError) as caught:
            await get(client, f"http://b.example.org:{port}/")
        release.set()
        assert (await held).body == b"PNG"
    finally:
        await client.aclose()
        server.close()
        await server.wait_closed()
    assert (caught.value.status, caught.value.outcome) == (503, "refused")
    assert caught.value.network is False


# Upstream answers and failures


@pytest.mark.parametrize(
    ("raised", "status", "outcome"),
    [
        (httpx.ReadTimeout, 504, "timeout"),
        (httpx.ConnectTimeout, 504, "timeout"),
        (httpx.ConnectError, 502, "upstream_error"),
        (httpx.RemoteProtocolError, 502, "upstream_error"),
    ],
)
async def test_timeout_is_504_and_network(
    raised: type[httpx.TransportError], status: int, outcome: str
) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise raised("failed", request=request)

    async with open_client(Upstream(fail)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client, auth=QUERY_KEY)
    assert (caught.value.status, caught.value.outcome) == (status, outcome)
    assert caught.value.network is True
    # Nothing that holds the request (its URL carries the key) rides along.
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    assert "s3cr3t" not in str(caught.value)


async def test_timeout_while_reading_the_body() -> None:
    def stalls(request: httpx.Request) -> httpx.Response:
        async def body() -> AsyncIterator[bytes]:
            yield b"PNG"
            raise httpx.ReadTimeout("timed out", request=request)

        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=body()
        )

    async with open_client(Upstream(stalls)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert (caught.value.status, caught.value.outcome) == (504, "timeout")
    assert caught.value.network is True


@pytest.mark.parametrize(
    ("raised", "retryable"),
    [
        (httpx.ReadError, True),
        (httpx.RemoteProtocolError, True),
        (httpx.ConnectError, False),
        (httpx.ConnectTimeout, False),
        (httpx.ReadTimeout, False),
    ],
)
async def test_dropped_connection_is_retryable(
    raised: type[httpx.TransportError], retryable: bool
) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise raised("failed", request=request)

    async with open_client(Upstream(fail)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert caught.value.retryable is retryable


@pytest.mark.parametrize(("sent", "retryable"), [(b"", True), (b"PNG", False)])
async def test_dropped_while_reading_the_body(
    tmp_path: Path, sent: bytes, retryable: bool
) -> None:
    # A retry rewrites the whole answer, so only a connection dropped before
    # the first byte of the body counts.
    def drops(request: httpx.Request) -> httpx.Response:
        async def body() -> AsyncIterator[bytes]:
            if sent:
                yield sent
            raise httpx.ReadError("Connection reset by peer", request=request)

        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=body()
        )

    async with open_client(Upstream(drops)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
        assert caught.value.retryable is retryable
        dest = tmp_path / "answer.png"
        with pytest.raises(UpstreamError) as downloaded:
            await client.download(URL, dest, auth=NONE, limits=TILE_LIMITS)
        assert downloaded.value.retryable is retryable
        assert not dest.exists()


async def test_pool_timeout_is_not_a_network_failure() -> None:
    def full(request: httpx.Request) -> httpx.Response:
        raise httpx.PoolTimeout("no connection free", request=request)

    async with open_client(Upstream(full)) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert caught.value.status == 503
    assert caught.value.network is False


@pytest.mark.parametrize("status", [404, 401, 403, 500])
async def test_http_error_is_not_network(status: int) -> None:
    # An HTML error page: the status counts, not the content type.
    upstream = Upstream(
        answer(status, content_type="text/html", content=b"<h1>No</h1>")
    )
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client, auth=QUERY_KEY)
    assert (caught.value.status, caught.value.outcome) == (502, "upstream_error")
    assert caught.value.upstream_status == status
    assert caught.value.network is False
    assert "s3cr3t" not in str(caught.value)


@pytest.mark.parametrize("status", [429, 503])
async def test_429_passes_retry_after(status: int) -> None:
    upstream = Upstream(answer(status, headers={"Retry-After": "7"}))
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client)
    assert caught.value.status == status
    assert caught.value.upstream_status == status
    assert caught.value.retry_after == "7"
    assert caught.value.network is False


def test_document_from_error() -> None:
    refused = UpstreamError(502, "refused", network=True)
    timeout = UpstreamError(504, "timeout", network=True)
    connect = UpstreamError(502, "upstream_error", network=True)
    unauthorized = UpstreamError(502, "upstream_error", upstream_status=401)
    queue_full = UpstreamError(503, "refused")
    too_large = UpstreamError(502, "upstream_error", upstream_status=200)
    url = "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities"

    assert document_from_error(url, refused) == FetchedDocument(
        url=url, failure="refused"
    )
    assert document_from_error(url, timeout) == FetchedDocument(
        url=url, failure="timeout"
    )
    assert document_from_error(url, connect) == FetchedDocument(
        url=url, failure="network"
    )
    assert document_from_error(url, unauthorized) == FetchedDocument(
        url=url, status=401
    )
    assert document_from_error(url, queue_full) == FetchedDocument(url=url, status=503)
    assert document_from_error(url, too_large) == FetchedDocument(url=url, status=502)


# The sign-in


async def test_header_key() -> None:
    upstream = Upstream(png)
    async with open_client(upstream) as client:
        await get(client, auth=HEADER_KEY)
    (request,) = upstream.requests
    assert request.headers["X-Api-Key"] == "s3cr3t"
    assert "s3cr3t" not in str(request.url)
    assert "apikey" not in str(request.url)


@pytest.mark.parametrize(
    ("key", "key_name"), [("schlüssel", "X-Api-Key"), ("s3cr3t", "X-Schlüssel")]
)
async def test_header_key_that_is_not_ascii(key: str, key_name: str) -> None:
    # httpx cannot encode it; the error it raises quotes the character.
    auth = UpstreamAuth(
        "api_key", "geo.example.org", key=key, key_in="header", key_name=key_name
    )
    upstream = Upstream(png)
    async with open_client(upstream) as client:
        with pytest.raises(UpstreamError) as caught:
            await get(client, auth=auth)
    assert (caught.value.status, caught.value.network) == (502, False)
    assert "ü" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert upstream.requests == []


async def test_query_key() -> None:
    upstream = Upstream(png)
    async with open_client(upstream) as client:
        await get(client, auth=QUERY_KEY)
    (request,) = upstream.requests
    assert request.url.query == b"x=1&apikey=s3cr3t"


async def test_a_first_address_on_another_host_loses_the_key() -> None:
    # The key goes only where the sign-in goes, even when an address already
    # carries it (a stale copy, a resource URL from a description).
    upstream = Upstream(png)
    async with open_client(upstream) as client:
        await get(
            client, "https://other.example.org/wms?apikey=s3cr3t&x=1", auth=QUERY_KEY
        )
        await get(client, "https://geo.example.org/wms?apikey=old&x=1", auth=QUERY_KEY)
    other, own = upstream.requests
    assert other.url.query == b"x=1"
    assert own.url.query == b"x=1&apikey=s3cr3t"


async def test_extra_headers_go_with_every_hop_and_never_name_the_host() -> None:
    upstream = Upstream(redirect("https://other.example.org/wms"), png)
    async with open_client(upstream) as client:
        await client.get(
            URL,
            auth=NONE,
            limits=TILE_LIMITS,
            connection_id=None,
            extra_headers={"Accept": "image/png", "host": "internal.example.org"},
        )
    first, second = upstream.requests
    assert first.headers.get_list("host") == ["geo.example.org"]
    assert second.headers.get_list("host") == ["other.example.org"]
    assert first.headers["accept"] == second.headers["accept"] == "image/png"


async def test_http_private_host_gets_sign_in() -> None:
    private = frozenset({"wms.internal.example"})
    upstream = Upstream(png)
    async with open_client(upstream, private_hosts=private) as client:
        await get(
            client,
            "http://wms.internal.example/wms",
            auth=UpstreamAuth("basic", "wms.internal.example", "u", "s3cr3t"),
        )
        await get(client, "http://geo.example.org/wms", auth=BASIC)
    internal, public = upstream.requests
    assert internal.headers["authorization"].startswith("Basic ")
    assert "authorization" not in public.headers


async def test_cookies_are_not_kept() -> None:
    # A session one service sets must never ride on another request: the
    # URL names the IP, which other hosts and connections share.
    sets_cookie = answer(headers={"Set-Cookie": "session=abc; Path=/"})
    upstream = Upstream(sets_cookie, png)
    async with open_client(upstream) as client:
        await get(client, auth=BASIC)
        await get(client, "https://other.example.org/wms")
        await get(client)
    for request in upstream.requests[1:]:
        assert "cookie" not in request.headers


# Logs


@pytest.mark.parametrize("key_name", ["apikey", "license"])
async def test_httpx_log_has_no_key(
    caplog: pytest.LogCaptureFixture, key_name: str
) -> None:
    caplog.set_level(logging.INFO, logger="httpx")
    auth = UpstreamAuth("api_key", "geo.example.org", key="s3cr3t", key_name=key_name)
    upstream = Upstream(png)
    async with open_client(upstream) as client:
        await get(client, auth=auth)
    assert "s3cr3t" in str(upstream.requests[0].url)
    assert "HTTP Request" in caplog.text
    assert "s3cr3t" not in caplog.text


async def test_httpcore_debug_log_has_no_echoed_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # httpcore's DEBUG trace lists every response header; a service that
    # echoes the key into a Location would put it there, under a name the
    # pattern redaction does not know.
    caplog.set_level(logging.DEBUG, logger="httpcore")
    auth = UpstreamAuth("api_key", "geo.example.org", key="s3cr3t", key_name="license")
    network = FakeNetwork(
        raw_redirect("https://other.example.org/second?license=s3cr3t"), OK
    )
    async with open_pinned(network) as client:
        await get(client, auth=auth)
    assert b"license=s3cr3t" in network.streams[0].requests[0]
    assert "receive_response_headers.complete" in caplog.text
    assert "s3cr3t" not in caplog.text


def test_log_filters_are_on_the_loggers_records_are_logged_on() -> None:
    for name in ("httpx", "httpcore", "httpcore.http11", "httpcore.connection"):
        filters = logging.getLogger(name).filters
        assert any(type(f).__name__ == "RedactingLogFilter" for f in filters), name
