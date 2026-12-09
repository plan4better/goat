"""What a request to a source carries: GOAT's own headers and the sign-in.

The bytes are read where they leave the client, on the sockets behind the
real pinned transport. The client is instrumented on purpose, with a
propagator that injects trace context and baggage and a request hook that
adds more: none of it may reach the source. A client nobody instrumented
would send none of it anyway and prove nothing.
"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Iterable, Iterator

import httpcore
import httpx
import pytest
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import (
    ALLOWED_HEADERS,
    DOCUMENT_LIMITS,
    FEATURE_LIMITS,
    LEGEND_LIMITS,
    TILE_LIMITS,
    TRACE_HEADERS,
    USER_AGENT,
    Limits,
    UpstreamClient,
    _PinnedTransport,
)
from opentelemetry import baggage, context
from opentelemetry.baggage.propagation import W3CBaggagePropagator
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.propagate import get_global_textmap, set_global_textmap
from opentelemetry.propagators.composite import CompositePropagator
from opentelemetry.propagators.textmap import Setter, TextMapPropagator, default_setter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

pytestmark = pytest.mark.unit

HOST = "tiles.example.org"
ADDRESS = "192.0.2.10"
PNG = b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 3\r\n\r\nPNG"


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, backend: RecordingBackend) -> None:
        self._backend = backend
        self._pending: list[bytes] = []

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._pending.pop(0) if self._pending else b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if buffer.startswith(b"GET "):
            self._backend.written.append(buffer)
            self._pending.append(self._backend.next_answer())

    async def aclose(self) -> None:
        pass

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return self


class RecordingBackend(httpcore.AsyncNetworkBackend):
    """The sockets behind the pinned transport: keeps the bytes of every
    request written and answers them in order (the last answer again)."""

    def __init__(self, *answers: bytes) -> None:
        self.answers = list(answers) or [PNG]
        self.written: list[bytes] = []

    def next_answer(self) -> bytes:
        return self.answers[min(len(self.written), len(self.answers)) - 1]

    def _lines(self) -> list[tuple[str, str]]:
        head = self.written[-1].split(b"\r\n\r\n", 1)[0]
        pairs = []
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            pairs.append((name.strip().decode().lower(), value.strip().decode()))
        return pairs

    def header_names(self) -> set[str]:
        """The header names of the last request, in lower case."""
        return {name for name, _ in self._lines()}

    def header(self, name: str) -> str:
        [value] = [value for key, value in self._lines() if key == name]
        return value

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        assert host == ADDRESS
        return _Stream(self)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise AssertionError("no unix sockets")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def fake_resolve(ip: str):  # noqa: ANN201 - the resolver's own signature
    async def resolve(url: str) -> list[str]:
        return [ip]

    return resolve


class _SentryTrace(TextMapPropagator):
    """Injects what Sentry's SDK and B3 propagation put on a request."""

    def inject(
        self,
        carrier: object,
        context: context.Context | None = None,
        setter: Setter = default_setter,  # type: ignore[assignment]
    ) -> None:
        setter.set(carrier, "sentry-trace", "0" * 32 + "-" + "1" * 16 + "-1")
        setter.set(carrier, "b3", "1-2-1")
        setter.set(carrier, "x-b3-traceid", "1" * 32)

    def extract(self, carrier: object, context=None, getter=None):  # noqa: ANN001, ANN201
        return context or {}

    @property
    def fields(self) -> set[str]:
        return {"sentry-trace", "b3", "x-b3-traceid"}


@pytest.fixture
def recording_backend() -> RecordingBackend:
    return RecordingBackend()


@pytest.fixture
def propagating() -> Iterator[None]:
    """Trace context, baggage and Sentry's header injected into every
    instrumented request, as a traced service would."""
    before = get_global_textmap()
    set_global_textmap(
        CompositePropagator(
            [TraceContextTextMapPropagator(), W3CBaggagePropagator(), _SentryTrace()]
        )
    )
    try:
        yield
    finally:
        set_global_textmap(before)


async def _instrumented(
    backend: RecordingBackend, provider: TracerProvider
) -> UpstreamClient:
    client = UpstreamClient(
        private_hosts={HOST},
        network_backend=backend,
        resolve=fake_resolve(ADDRESS),
    )
    HTTPXClientInstrumentor().instrument_client(
        client._client, tracer_provider=provider
    )

    async def more(request: httpx.Request) -> None:
        request.headers.update(
            {
                "sentry-trace": "x",
                "tracestate": "vendor=v",
                "cookie": "a=b",
                "x-goat-user": "u",
                "origin": "o",
            }
        )

    client._client.event_hooks["request"].append(more)
    return client


async def _traced_get(
    client: UpstreamClient,
    provider: TracerProvider,
    url: str,
    *,
    auth: UpstreamAuth,
    limits: Limits,
) -> None:
    token = context.attach(baggage.set_baggage("user_id", "u1"))
    try:
        with provider.get_tracer("t").start_as_current_span("s"):
            await client.get(url, auth=auth, limits=limits, connection_id=None)
    finally:
        context.detach(token)


async def test_no_trace_headers_even_when_instrumented(
    recording_backend: RecordingBackend, propagating: None
) -> None:
    provider = TracerProvider()
    client = await _instrumented(recording_backend, provider)
    try:
        await _traced_get(
            client,
            provider,
            f"https://{HOST}/a.png",
            auth=UpstreamAuth(kind="none", host=HOST),
            limits=TILE_LIMITS,
        )
    finally:
        await client.aclose()

    names = recording_backend.header_names()
    assert names <= {"host", "accept", "accept-encoding", "user-agent"}
    assert recording_backend.header("user-agent").startswith("GOAT/")
    assert recording_backend.header("accept") == "image/*"
    assert recording_backend.header("host") == HOST


async def test_the_instrumentation_did_inject(
    recording_backend: RecordingBackend,
    propagating: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The instrumentation and the hook do add their headers to the request
    the transport is handed: the transport is what removes them."""
    seen: list[httpx.Headers] = []
    handle = _PinnedTransport.handle_async_request

    async def spy(self: _PinnedTransport, request: httpx.Request) -> httpx.Response:
        seen.append(httpx.Headers(request.headers))
        return await handle(self, request)

    # Before the client exists: instrument_client wraps the instance's method.
    monkeypatch.setattr(_PinnedTransport, "handle_async_request", spy)
    provider = TracerProvider()
    client = await _instrumented(recording_backend, provider)
    try:
        await _traced_get(
            client,
            provider,
            f"https://{HOST}/a.png",
            auth=UpstreamAuth(kind="none", host=HOST),
            limits=TILE_LIMITS,
        )
    finally:
        await client.aclose()

    [headers] = seen
    for name in (
        "traceparent",
        "tracestate",
        "baggage",
        "sentry-trace",
        "b3",
        "x-b3-traceid",
        "cookie",
        "x-goat-user",
    ):
        assert name in headers, name
    assert not recording_backend.header_names() & {
        "traceparent",
        "tracestate",
        "baggage",
        "sentry-trace",
        "b3",
        "x-b3-traceid",
        "cookie",
        "x-goat-user",
        "origin",
        "connection",
    }


async def test_a_header_key_arrives_under_its_own_name(
    recording_backend: RecordingBackend, propagating: None
) -> None:
    provider = TracerProvider()
    client = await _instrumented(recording_backend, provider)
    auth = UpstreamAuth(
        kind="api_key", host=HOST, key="s3cr3t", key_in="header", key_name="X-Api-Key"
    )
    try:
        await _traced_get(
            client, provider, f"https://{HOST}/a.png", auth=auth, limits=TILE_LIMITS
        )
    finally:
        await client.aclose()

    assert recording_backend.header("x-api-key") == "s3cr3t"
    assert recording_backend.header_names() <= {
        "host",
        "accept",
        "accept-encoding",
        "user-agent",
        "x-api-key",
    }


async def test_basic_sign_in_arrives(recording_backend: RecordingBackend) -> None:
    client = UpstreamClient(
        private_hosts={HOST},
        network_backend=recording_backend,
        resolve=fake_resolve(ADDRESS),
    )
    try:
        await client.get(
            f"https://{HOST}/a.png",
            auth=UpstreamAuth(kind="basic", host=HOST, username="u", password="p"),
            limits=TILE_LIMITS,
            connection_id=None,
        )
    finally:
        await client.aclose()
    assert recording_backend.header("authorization") == "Basic dTpw"


async def test_a_header_named_like_the_key_never_goes_to_another_host() -> None:
    """The key's header name passes the transport only on a hop the sign-in
    signed: a header of that name from ``extra_headers`` is dropped, here and
    after a redirect to another host."""
    backend = RecordingBackend(
        b"HTTP/1.1 302 Found\r\nLocation: https://other.example.org/b.png\r\n"
        b"Content-Length: 0\r\n\r\n",
        PNG,
    )
    client = UpstreamClient(
        private_hosts={HOST},
        network_backend=backend,
        resolve=fake_resolve(ADDRESS),
    )
    auth = UpstreamAuth(
        kind="api_key", host=HOST, key="s3cr3t", key_in="header", key_name="X-Api-Key"
    )
    try:
        await client.get(
            f"https://{HOST}/a.png",
            auth=auth,
            limits=TILE_LIMITS,
            connection_id=None,
            extra_headers={"X-Api-Key": "planted"},
        )
    finally:
        await client.aclose()

    first, second = backend.written
    assert b"X-Api-Key: s3cr3t" in first
    assert b"planted" not in first
    # Counted rather than "in": the host is no URL check here.
    assert second.count(b"other.example.org") >= 1
    assert b"s3cr3t" not in second and b"planted" not in second
    assert b"x-api-key" not in second.lower()


async def test_range_and_identity_from_the_caller_pass(
    recording_backend: RecordingBackend,
) -> None:
    client = UpstreamClient(
        private_hosts={HOST},
        network_backend=recording_backend,
        resolve=fake_resolve(ADDRESS),
    )
    try:
        await client.get(
            f"https://{HOST}/a.png",
            auth=UpstreamAuth(kind="none", host=HOST),
            limits=TILE_LIMITS,
            connection_id=None,
            extra_headers={
                "Range": "bytes=0-99",
                "Accept-Encoding": "identity",
                "X-Forwarded-For": "198.51.100.1",
            },
        )
    finally:
        await client.aclose()
    assert recording_backend.header("range") == "bytes=0-99"
    assert recording_backend.header("accept-encoding") == "identity"
    assert "x-forwarded-for" not in recording_backend.header_names()


@pytest.mark.parametrize(
    ("limits", "accept"),
    [
        (TILE_LIMITS, "image/*"),
        (LEGEND_LIMITS, "image/*"),
        (
            DOCUMENT_LIMITS,
            "application/xml, text/xml, application/json;q=0.9, */*;q=0.5",
        ),
        (
            FEATURE_LIMITS,
            "application/json, application/geo+json, application/gml+xml, "
            "text/xml;q=0.9",
        ),
        (Limits(1024, 5, ()), "*/*"),
    ],
)
async def test_accept_follows_the_kind_of_request(limits: Limits, accept: str) -> None:
    content_type = (
        b"image/png" if limits.content_types[:1] == ("image/",) else b"text/xml"
    )
    backend = RecordingBackend(
        b"HTTP/1.1 200 OK\r\nContent-Type: %s\r\nContent-Length: 3\r\n\r\nabc"
        % content_type
    )
    client = UpstreamClient(
        private_hosts={HOST}, network_backend=backend, resolve=fake_resolve(ADDRESS)
    )
    try:
        await client.get(
            f"https://{HOST}/a",
            auth=UpstreamAuth(kind="none", host=HOST),
            limits=limits,
            connection_id=None,
        )
    finally:
        await client.aclose()
    assert backend.header("accept") == accept
    assert backend.header("user-agent") == USER_AGENT


def test_connection_client_not_wrapped() -> None:
    """goatobs' ``HTTPXClientInstrumentor().instrument()`` patches httpx's own
    transport classes; the pinned transport is none of them."""
    assert not issubclass(_PinnedTransport, httpx.AsyncHTTPTransport)


def test_header_sets() -> None:
    assert TRACE_HEADERS == frozenset(
        {"traceparent", "tracestate", "baggage", "sentry-trace", "x-b3-traceid", "b3"}
    )
    assert ALLOWED_HEADERS == frozenset(
        {
            "host",
            "accept",
            "accept-encoding",
            "user-agent",
            "content-type",
            "content-length",
            "range",
            "if-none-match",
            "if-modified-since",
            "authorization",
        }
    )
    assert not TRACE_HEADERS & ALLOWED_HEADERS
    assert "cookie" not in ALLOWED_HEADERS
