"""The HTTP client every upstream request of a saved connection goes through.

geoapi (the gateway, inspect, the description cache) and the tools workers
(WFS copies) fetch with it. It needs the ``connections`` extra (httpx), so
``goatlib.connections`` never imports it and core never loads it.

What it guarantees for every request:

- GET only, http and https only, and no user info in an address (httpx would
  turn it into a sign-in of its own).
- The address is read the way httpx sends it, and refused when ``urllib``
  (which the guard and ``apply_auth`` use) reads another scheme, host or port
  from it, or when its host is neither an IP literal nor a plain host name (a
  percent-encoded host, an IPv6 zone id, a backslash): the host checked is
  the host reached.
- Every connection goes to an address the guard checked. The connection
  layer under httpcore's pool (``_PinnedBackend``) resolves the host name a
  new connection is for, once, through ``guard.resolve_checked``, and opens
  the socket to the first checked IP. The URL, the pool's key, the TLS server
  name and the certificate check keep the host name, so a kept-alive
  connection is reused only for the same scheme, host and port, and reuse
  never resolves again: the connection already goes to a checked address. A
  host whose DNS answer turns private later keeps its first connection while
  that connection lives (it closes after ``_KEEPALIVE_EXPIRY`` seconds idle,
  or when the service closes it); its next connection is checked again.
- No cookies are kept: one service's session must not ride on another
  connection's request.
- A request carries GOAT's own headers and the sign-in only: the transport
  writes ``ALLOWED_HEADERS`` (``User-Agent: GOAT/<version>``, the kind of
  request's ``Accept``, the codings, a caller's ``Range``) plus a header
  key's own header on a hop it signs, and drops everything else right
  before the request is written. No trace context, baggage or cookie
  reaches a source, even when the client is instrumented; goatobs'
  ``HTTPXClientInstrumentor`` never wraps ``_PinnedTransport`` anyway, as
  it patches httpx's own transport classes.
- TLS trusts the system CAs plus the file ``GOAT_CA_BUNDLE`` names (a company
  CA), as the other services do. A file that cannot be loaded is logged as an
  error and left out: verification stays on, so a service behind that CA fails
  its certificate check while everything else keeps working.
- Redirects are followed by hand, at most ``MAX_REDIRECTS``, each hop checked
  again. ``auth.apply_auth`` signs every hop and adds nothing for another
  host or for plain http outside ``CONNECTION_PRIVATE_HOSTS``; a query key
  is removed from every ``Location`` first, so a service that echoes the key
  into a redirect to another host does not pass it on. A query key is
  removed from every hop's address before signing, so only ``apply_auth``
  puts it on, and only for the connection's own host.
- Size, time and content type limits per kind of request (``Limits``), and at
  most ``PER_CONNECTION`` requests per connection at once. The body is
  decoded here, not by httpx: one ``gzip`` or ``deflate`` coding at most
  (stacked codings multiply, so a few hundred bytes could decode to
  gigabytes), in steps no larger than the cap still allows, and the bytes
  received are capped as well.
- Name lookups run on their own few threads (``DNS_THREADS``): a lookup
  outlives its timeout until the system resolver gives up, and on the
  default executor a flood of slow names would hold the threads the rest of
  the process works on.
- Every failure is an ``UpstreamError`` with a fixed message that names no
  URL, query or header, raised without the httpx exception (which holds the
  request) as its cause. httpx's own log line loses its query (a key under a
  name ``redact_credentials`` does not know) and every httpx and httpcore
  record passes ``RedactingLogFilter``, on the loggers the records are logged
  on, so it holds with and without goatobs' structlog chain. httpcore's DEBUG
  trace keeps what each step did but not what it returned (the response
  headers, which may echo a key or carry a session cookie).
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import logging
import os
import re
import ssl
import time
import zlib
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
)
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpcore
import httpx

from goatlib import __version__
from goatlib.connections.address import strip_query_param
from goatlib.connections.auth import UpstreamAuth, apply_auth
from goatlib.connections.documents import DOCUMENT_MAX_BYTES
from goatlib.connections.guard import (
    UnresolvableUrlError,
    UnsafeUrlError,
    resolve_checked,
)
from goatlib.connections.model import FetchedDocument, Outcome
from goatlib.utils.credentials import RedactingLogFilter

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Limits:
    """What one kind of upstream request may take.

    ``read_timeout`` applies to each read from the connection.
    ``content_types`` are matched against the response's media type (the
    content type before any ``;``, in lower case): an entry ending in ``/``
    (a type such as ``image/``) must start it, any other entry be part of it.
    An empty tuple accepts any content type; otherwise the header must name
    exactly one media type. ``excluded`` parts are refused although
    ``content_types`` matches them.
    """

    max_bytes: int
    read_timeout: float
    content_types: tuple[str, ...]
    excluded: tuple[str, ...] = ()
    accept: str = "*/*"


# The gateway serves tiles and legends from its own origin, and an SVG can
# carry script: never one of those.
TILE_LIMITS = Limits(10 * 2**20, 20, ("image/",), ("image/svg",), "image/*")
LEGEND_LIMITS = Limits(2 * 2**20, 20, ("image/",), ("image/svg",), "image/*")
# A vector tile of a template (TileJSON, OGC API Tiles, a {z}/{x}/{y} path):
# the vector tile types and the generic binary one many file hosts answer
# with; never an image, never anything a browser would render.
VECTOR_TILE_LIMITS = Limits(
    10 * 2**20,
    20,
    (
        "application/vnd.mapbox-vector-tile",
        "application/x-protobuf",
        "application/octet-stream",
    ),
    (),
    accept="application/vnd.mapbox-vector-tile, application/x-protobuf;q=0.9",
)
# A byte range of a PMTiles file (its header or a directory): any content
# type, the file's own bytes.
RANGE_LIMITS = Limits(2**20, 20, (), accept="*/*")
# Any content type: an HTML page must reach inspect_step and become
# "unrecognised" (not a WMS) instead of a 502.
DOCUMENT_LIMITS = Limits(
    DOCUMENT_MAX_BYTES,
    30,
    (),
    accept="application/xml, text/xml, application/json;q=0.9, */*;q=0.5",
)
FEATURE_LIMITS = Limits(
    200 * 2**20,
    120,
    ("json", "xml", "gml"),
    accept="application/json, application/geo+json, application/gml+xml, "
    "text/xml;q=0.9",
)

# Headers that carry a trace or its baggage. A request to a source never
# carries one: the source belongs to someone else, and the ids and baggage
# (a user id among them) are GOAT's own.
TRACE_HEADERS: frozenset[str] = frozenset(
    {"traceparent", "tracestate", "baggage", "sentry-trace", "x-b3-traceid", "b3"}
)
# The only headers a request to a source carries, besides the header a
# header key is sent in (on the hops the sign-in signs).
ALLOWED_HEADERS = frozenset(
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
# goatlib's version (importlib.metadata), "0.0.0-dev" without the package.
USER_AGENT = f"GOAT/{__version__}"
# The request extension that names the header a header key is sent in, on a
# hop the sign-in signed: the transport lets it through and never sees the
# sign-in itself. httpcore never gets the extension.
_SIGN_IN_HEADER = "goat_sign_in_header"

CONNECT_TIMEOUT = 5.0
MAX_REDIRECTS = 3
PER_CONNECTION = 8
QUEUE_TIMEOUT = 10.0
# Upstream connections one client holds open at once, all connections and
# requests without one (inspect, downloads) together; a request beyond waits
# QUEUE_TIMEOUT for a free one.
MAX_CONNECTIONS = 100
# Threads name lookups run on, for every client in the process.
DNS_THREADS = 8
_DNS_EXECUTOR = ThreadPoolExecutor(
    max_workers=DNS_THREADS, thread_name_prefix="connection-dns"
)

# Seconds an idle connection is kept for its host (httpx's default).
_KEEPALIVE_EXPIRY = 5.0
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_PASSED_ON = frozenset({429, 503})
_DEFAULT_PORTS = {"http": 80, "https": 443}
# The codings this client decodes itself, and asks for.
_CODINGS = ("gzip", "deflate")
# One media type, as RFC 9110 spells a type and subtype.
_MEDIA_TYPE = re.compile(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+")
# A host name as httpx sends it (IDNA already applied): labels of letters,
# digits, "-" and "_", an optional trailing dot.
_HOST_NAME = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?")


class UpstreamError(Exception):
    """An upstream request that gave no usable answer.

    ``status`` is what the gateway answers: 502, 503 or 504, or the
    upstream's own 429 or 503 (with its ``retry_after``). ``upstream_status``
    is the status the service answered, None when it did not answer.
    ``network`` is True when no HTTP answer came (a refused or unresolvable
    address, a connect, TLS or read failure, a timeout): the inspect route
    then asks the browser to fetch the documents. ``retryable`` is True
    when the service dropped the connection (a reset, or a kept-alive
    connection it closed) before any byte of the body arrived: the same
    request may be sent once more. The message is fixed and names no URL,
    query or header.
    """

    def __init__(
        self,
        status: int,
        outcome: Outcome,
        message: str = "The service did not answer",
        *,
        upstream_status: int | None = None,
        retry_after: str | None = None,
        network: bool = False,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.outcome: Outcome = outcome
        self.upstream_status = upstream_status
        self.retry_after = retry_after
        self.network = network
        self.retryable = retryable


def _refused() -> UpstreamError:
    return UpstreamError(502, "refused", "The address was refused", network=True)


def document_from_error(url: str, error: UpstreamError) -> FetchedDocument:
    """The document an adapter gets for a request that failed: how it
    failed when no answer came, else the status with no body (an HTTP
    answer of 400 or more keeps the service's status, anything else, such
    as a size cap or a full queue, the gateway's)."""
    failure: Literal["network", "timeout", "refused"]
    if error.network and error.outcome == "refused":
        failure = "refused"
    elif error.outcome == "timeout":
        failure = "timeout"
    elif error.network:
        failure = "network"
    elif error.upstream_status is not None and error.upstream_status >= 400:
        return FetchedDocument(url=url, status=error.upstream_status)
    else:
        return FetchedDocument(url=url, status=error.status)
    return FetchedDocument(url=url, failure=failure)


@dataclass
class UpstreamResponse:
    """A successful upstream answer. ``content_type`` is the header as the
    service sent it, ``seconds`` the time from the first request to the
    end of the body, redirects included. ``etag`` is the last hop's
    ``ETag`` header as sent (a PMTiles reader compares it between range
    reads), None without one."""

    status: int
    content_type: str
    body: bytes
    seconds: float
    etag: str | None = None

    def to_document(self, url: str) -> FetchedDocument:
        return FetchedDocument(url=url, status=self.status, body=self.body)


def _read(url: str) -> httpx.URL:
    """``url`` as httpx sends it, or ``UpstreamError`` (refused) unless it is
    http(s) without user info, names a host that is an IP literal or a plain
    host name, and ``urllib`` reads the same scheme, host and port from the
    form httpx sends."""
    try:
        sent = httpx.URL(url.strip())
        split = urlsplit(str(sent))
        port = split.port
    except (httpx.InvalidURL, ValueError):
        raise _refused() from None
    scheme = sent.scheme
    host = sent.raw_host.decode("ascii").lower()
    if scheme not in _DEFAULT_PORTS or split.scheme != scheme or sent.userinfo:
        raise _refused()
    if not host or "%" in host:
        raise _refused()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not _HOST_NAME.fullmatch(host):
            raise _refused() from None
    default = _DEFAULT_PORTS[scheme]
    if split.hostname != host or (port or default) != (sent.port or default):
        raise _refused()
    return sent


def _ascii_auth(auth: UpstreamAuth) -> UpstreamAuth:
    """``auth`` with its host in the form httpx sends (IDNA, lower case), the
    form ``apply_auth`` compares with; a host httpx cannot read matches no
    address."""
    if auth.kind == "none":
        return auth
    host = f"[{auth.host}]" if ":" in auth.host else auth.host
    try:
        ascii_host = httpx.URL(f"http://{host}/").raw_host.decode("ascii").lower()
    except httpx.InvalidURL:
        ascii_host = ""
    return replace(auth, host=ascii_host)


def _error_for(exc: httpx.HTTPError, *, body_started: bool) -> UpstreamError:
    """The ``UpstreamError`` for an httpx failure; a dropped connection is
    ``retryable`` while no byte of the body has arrived."""
    if isinstance(exc, httpx.PoolTimeout):
        # Our own pool is full: the service was never asked.
        return UpstreamError(503, "refused", "Too many upstream requests")
    if isinstance(exc, httpx.TimeoutException):
        return UpstreamError(
            504, "timeout", "The service did not answer in time", network=True
        )
    if isinstance(exc, httpx.TransportError):
        dropped = isinstance(exc, httpx.ReadError | httpx.RemoteProtocolError)
        return UpstreamError(
            502,
            "upstream_error",
            f"The service could not be reached ({type(exc).__name__})",
            network=True,
            retryable=dropped and not body_started,
        )
    # An answer that cannot be read (a broken compressed body).
    return UpstreamError(
        502, "upstream_error", f"The answer could not be read ({type(exc).__name__})"
    )


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return
    if status in _PASSED_ON:
        # Passed on in the gateway's own header: a short printable value
        # only (seconds or an HTTP date).
        value = (response.headers.get("retry-after") or "").strip()
        usable = value.isascii() and value.isprintable() and 0 < len(value) <= 64
        raise UpstreamError(
            status,
            "upstream_error",
            "The service is busy",
            upstream_status=status,
            retry_after=value if usable else None,
        )
    # 401 and 403 too: the connection's status records a refused sign-in.
    raise UpstreamError(
        502,
        "upstream_error",
        "The service answered with an error",
        upstream_status=status,
    )


def _matches(media_type: str, part: str) -> bool:
    return media_type.startswith(part) if part.endswith("/") else part in media_type


def _checked_content_type(content_type: str, limits: Limits, status: int) -> str:
    """The content type to hand on: with an allowlist, the one media type the
    header names (lower case, without parameters), refused when the header
    names a list (a browser reads the last valid type of one, so
    ``image/png, text/html`` renders as HTML) or no allowed type; without
    one, the header as the service sent it."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    refused = any(part in media_type for part in limits.excluded)
    if limits.content_types:
        refused = (
            refused
            or "," in content_type
            or not _MEDIA_TYPE.fullmatch(media_type)
            or not any(_matches(media_type, part) for part in limits.content_types)
        )
    if refused:
        raise UpstreamError(
            502,
            "upstream_error",
            "The service answered with an unexpected content type",
            upstream_status=status,
        )
    return media_type if limits.content_types else content_type


def _too_large(status: int) -> UpstreamError:
    return UpstreamError(
        502,
        "upstream_error",
        "The answer is larger than allowed",
        upstream_status=status,
    )


def _unreadable(status: int) -> UpstreamError:
    return UpstreamError(
        502,
        "upstream_error",
        "The answer could not be read",
        upstream_status=status,
    )


class _Inflater:
    """One ``gzip`` or ``deflate`` coding, decoded in steps of a bounded size
    (``zlib``'s ``max_length``). A ``deflate`` body without its zlib wrapper
    is read as raw deflate, as httpx reads it."""

    def __init__(self, coding: str) -> None:
        wbits = zlib.MAX_WBITS | 16 if coding == "gzip" else zlib.MAX_WBITS
        self._decompressor = zlib.decompressobj(wbits)
        self._raw_fallback = coding == "deflate"

    def decompress(self, data: bytes, max_length: int) -> bytes:
        """At most ``max_length`` bytes of ``data`` decoded; what could not
        be decoded within that is ``tail``. Raises ``zlib.error``."""
        try:
            piece = self._decompressor.decompress(data, max_length)
        except zlib.error:
            if not self._raw_fallback:
                raise
            self._decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
            piece = self._decompressor.decompress(data, max_length)
        self._raw_fallback = False
        return piece

    @property
    def tail(self) -> bytes:
        return self._decompressor.unconsumed_tail

    def flush(self) -> bytes:
        return self._decompressor.flush()


def _inflater_for(response: httpx.Response) -> _Inflater | None:
    """The decoder the response's ``Content-Encoding`` asks for: None for no
    coding or ``identity``; one ``gzip`` or ``deflate``; anything else, and
    more than one coding, is refused (each layer would multiply what a few
    bytes decode to)."""
    codings = [
        coding.strip().lower()
        for coding in response.headers.get_list("content-encoding", split_commas=True)
    ]
    codings = [coding for coding in codings if coding and coding != "identity"]
    if not codings:
        return None
    if len(codings) > 1 or codings[0] not in _CODINGS:
        raise _unreadable(response.status_code)
    return _Inflater(codings[0])


async def _stream_body(
    response: httpx.Response, limits: Limits, write: Callable[[bytes], object]
) -> None:
    """Hands the decoded body to ``write`` piece by piece, cut at
    ``limits.max_bytes``. No decoding step yields more than one byte beyond
    what the cap still allows, and the bytes received are capped too (after
    the end of a compressed stream nothing decodes). A declared length above
    the cap refuses at once."""
    status = response.status_code
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limits.max_bytes:
        raise _too_large(status)
    inflater = _inflater_for(response)
    received = 0
    decoded = 0

    def take(piece: bytes) -> None:
        nonlocal decoded
        decoded += len(piece)
        if decoded > limits.max_bytes:
            raise _too_large(status)
        if piece:
            write(piece)

    if response.is_stream_consumed:
        # Built in memory by a test transport, which httpx reads (and
        # decodes) on construction; the pinned transport always streams.
        take(response.content)
        return
    try:
        async for chunk in response.aiter_raw():
            received += len(chunk)
            if received > limits.max_bytes:
                raise _too_large(status)
            if inflater is None:
                take(chunk)
                continue
            data = chunk
            while data:
                take(inflater.decompress(data, limits.max_bytes - decoded + 1))
                data = inflater.tail
        if inflater is not None:
            take(inflater.flush())
    except zlib.error:
        raise _unreadable(status) from None


# httpcore's exceptions as httpx's, as httpx's own transport maps them.
_HTTPX_ERRORS: dict[type[Exception], type[httpx.TransportError]] = {
    httpcore.TimeoutException: httpx.TimeoutException,
    httpcore.ConnectTimeout: httpx.ConnectTimeout,
    httpcore.ReadTimeout: httpx.ReadTimeout,
    httpcore.WriteTimeout: httpx.WriteTimeout,
    httpcore.PoolTimeout: httpx.PoolTimeout,
    httpcore.NetworkError: httpx.NetworkError,
    httpcore.ConnectError: httpx.ConnectError,
    httpcore.ReadError: httpx.ReadError,
    httpcore.WriteError: httpx.WriteError,
    httpcore.ProxyError: httpx.ProxyError,
    httpcore.UnsupportedProtocol: httpx.UnsupportedProtocol,
    httpcore.ProtocolError: httpx.ProtocolError,
    httpcore.LocalProtocolError: httpx.LocalProtocolError,
    httpcore.RemoteProtocolError: httpx.RemoteProtocolError,
}


@contextmanager
def _httpx_errors() -> Iterator[None]:
    """Raises an httpcore exception as the most specific httpx one; anything
    else (a guard refusal from the backend) passes as it is."""
    try:
        yield
    except Exception as exc:
        mapped: type[httpx.TransportError] | None = None
        for source, target in _HTTPX_ERRORS.items():
            if isinstance(exc, source) and (
                mapped is None or issubclass(target, mapped)
            ):
                mapped = target
        if mapped is None:
            raise
        raise mapped(str(exc)) from exc


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    """Opens every connection to an address the guard checked.

    httpcore's pool asks for a connection by the host name of the URL; it is
    resolved here, once per connection, and the socket goes to the first
    checked IP. httpcore keeps the host name for the pool's key, the TLS
    server name and the certificate check.
    """

    def __init__(
        self,
        resolve: Callable[[str], Awaitable[list[str]]],
        inner: httpcore.AsyncNetworkBackend,
    ) -> None:
        self._resolve = resolve
        self._inner = inner

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        name = f"[{host}]" if ":" in host else host
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                ips = await self._resolve(f"http://{name}:{port}/")
        except TimeoutError:
            raise httpcore.ConnectTimeout("Resolving took too long") from None
        try:
            ip = str(ipaddress.ip_address(ips[0]))
        except (IndexError, ValueError):
            raise UnsafeUrlError("The resolver gave no usable address") from None
        return await self._inner.connect_tcp(
            ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise UnsafeUrlError("Connections never use a unix socket")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream: AsyncIterable[bytes]) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        with _httpx_errors():
            async for part in self._stream:
                yield part

    async def aclose(self) -> None:
        aclose = getattr(self._stream, "aclose", None)
        if aclose is not None:
            await aclose()


def _ssl_context() -> ssl.SSLContext:
    """The TLS context of the upstream pool: the system CAs (SSL_CERT_FILE and
    SSL_CERT_DIR are read, so an internal CA works) plus the PEM file
    ``GOAT_CA_BUNDLE`` names, when set. A file that is missing, unreadable or
    without certificates is logged as an error (its path and the reason, never
    its content) and left out: a bad bundle must not stop geoapi, which builds
    its client at start, so verification stays on with the system store and a
    service behind the company CA fails its certificate check."""
    context = httpx.create_ssl_context(trust_env=True)
    ca_bundle = os.environ.get("GOAT_CA_BUNDLE")
    if ca_bundle:
        try:
            context.load_verify_locations(cafile=ca_bundle)
        except OSError as exc:  # ssl.SSLError is one too
            logger.error(
                "GOAT_CA_BUNDLE %s could not be loaded (%s): services behind "
                "that CA fail their certificate check",
                ca_bundle,
                exc.strerror or type(exc).__name__,
            )
    return context


class _PinnedTransport(httpx.AsyncBaseTransport):
    """What httpx's ``AsyncHTTPTransport`` does, on an httpcore pool whose
    connections ``_PinnedBackend`` opens (httpx's transport takes no network
    backend)."""

    def __init__(self, backend: httpcore.AsyncNetworkBackend) -> None:
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=_ssl_context(),
            max_connections=MAX_CONNECTIONS,
            keepalive_expiry=_KEEPALIVE_EXPIRY,
            http1=True,
            http2=False,
            network_backend=backend,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Sends only ``ALLOWED_HEADERS`` and the sign-in's header: what an
        instrumentation, an event hook or httpx itself added to the request
        on its way here (trace context, baggage, a cookie, ``Connection``)
        is removed right before the request is written. This method is the
        last code that sees the request, after any wrapper an
        instrumentation puts around it."""
        assert isinstance(request.stream, httpx.AsyncByteStream)
        extensions = dict(request.extensions)
        sign_in_header = extensions.pop(_SIGN_IN_HEADER, None)
        allowed = ALLOWED_HEADERS
        if isinstance(sign_in_header, str):
            allowed = allowed | {sign_in_header.lower()}
        headers = [
            (name, value)
            for name, value in request.headers.raw
            if (key := name.decode("latin-1").lower()) in allowed
            and key not in TRACE_HEADERS
            and key != "cookie"
        ]
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=headers,
            content=request.stream,
            extensions=extensions,
        )
        with _httpx_errors():
            response = await self._pool.handle_async_request(core_request)
        assert isinstance(response.stream, AsyncIterable)
        return httpx.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_ResponseStream(response.stream),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


@dataclass
class _Slot:
    semaphore: asyncio.Semaphore
    users: int = 0


class UpstreamClient:
    """One per process (geoapi's lifespan) or per run (a tools worker).

    ``private_hosts`` are the hosts a connection may reach although they
    resolve to a private address, and may receive a sign-in over plain
    http: ``CONNECTION_PRIVATE_HOSTS``, never the raster list.

    For tests only: ``_transport`` replaces the whole connection layer, so
    requests then bypass the guard and the pinning (nothing is resolved or
    checked); never pass one outside tests. ``resolve`` gets
    ``http://<host>:<port>/`` for every new connection and returns the
    checked IPs or raises ``UnsafeUrlError`` (``UnresolvableUrlError`` when
    the host does not resolve); ``network_backend`` opens the sockets.
    """

    def __init__(
        self,
        *,
        private_hosts: Collection[str],
        _transport: httpx.AsyncBaseTransport | None = None,
        resolve: Callable[[str], Awaitable[list[str]]] | None = None,
        network_backend: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        if isinstance(private_hosts, str):
            # `host in "a.example.org"` would be a substring test allowing "a".
            raise TypeError("private_hosts must be a collection of host names")
        self._private_hosts = frozenset(private_hosts)
        self._resolve = resolve or self._resolve_checked
        backend = _PinnedBackend(
            self._resolve, network_backend or httpcore.AnyIOBackend()
        )
        self._client = httpx.AsyncClient(
            transport=_transport or _PinnedTransport(backend),
            # Only the codings _stream_body decodes (httpx would add br or
            # zstd when their packages are installed). Accept comes from the
            # request's Limits.
            headers={"Accept-Encoding": ", ".join(_CODINGS), "User-Agent": USER_AGENT},
            follow_redirects=False,
            # A proxy from the environment would carry requests past the pin.
            trust_env=False,
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        )
        self._slots: dict[UUID, _Slot] = {}

    async def _resolve_checked(self, url: str) -> list[str]:
        lookup = functools.partial(
            resolve_checked, url, private_hosts=self._private_hosts
        )
        return await asyncio.get_running_loop().run_in_executor(_DNS_EXECUTOR, lookup)

    async def get(
        self,
        url: str,
        *,
        auth: UpstreamAuth,
        limits: Limits,
        connection_id: UUID | None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> UpstreamResponse:
        """GET ``url`` with the sign-in, within ``limits``; at most
        ``PER_CONNECTION`` at once for one ``connection_id``, a request
        beyond waits up to ``QUEUE_TIMEOUT``, then 503. ``extra_headers``
        go with every hop and must not carry a credential: the sign-in comes
        from ``auth`` alone (a header named like a header key is dropped).
        Only ``ALLOWED_HEADERS`` reach the service; ``Accept`` is
        ``limits.accept`` unless ``extra_headers`` name one."""
        async with self._slot(connection_id):
            body: list[bytes] = []
            status, content_type, seconds, etag = await self._fetch(
                url, auth, limits, extra_headers, body.append
            )
        return UpstreamResponse(status, content_type, b"".join(body), seconds, etag)

    async def download(
        self, url: str, dest: Path, *, auth: UpstreamAuth, limits: Limits
    ) -> UpstreamResponse:
        """GET ``url`` into the file ``dest`` (``body`` stays empty); the
        file is removed when the request fails."""
        try:
            with dest.open("wb") as file:
                status, content_type, seconds, etag = await self._fetch(
                    url, auth, limits, None, file.write
                )
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return UpstreamResponse(status, content_type, b"", seconds, etag)

    async def aclose(self) -> None:
        await self._client.aclose()

    @asynccontextmanager
    async def _slot(self, connection_id: UUID | None) -> AsyncIterator[None]:
        if connection_id is None:
            yield
            return
        slot = self._slots.get(connection_id)
        if slot is None:
            slot = self._slots[connection_id] = _Slot(asyncio.Semaphore(PER_CONNECTION))
        slot.users += 1
        try:
            try:
                async with asyncio.timeout(QUEUE_TIMEOUT):
                    await slot.semaphore.acquire()
            except TimeoutError:
                raise UpstreamError(
                    503, "refused", "Too many requests for this connection"
                ) from None
            try:
                yield
            finally:
                slot.semaphore.release()
        finally:
            slot.users -= 1
            if not slot.users:
                del self._slots[connection_id]

    async def _fetch(
        self,
        url: str,
        auth: UpstreamAuth,
        limits: Limits,
        extra_headers: Mapping[str, str] | None,
        write: Callable[[bytes], object],
    ) -> tuple[int, str, float, str | None]:
        started = time.monotonic()
        auth = _ascii_auth(auth)
        timeout = httpx.Timeout(
            limits.read_timeout, connect=CONNECT_TIMEOUT, pool=QUEUE_TIMEOUT
        )
        current = url
        for hop in range(MAX_REDIRECTS + 1):
            named = _read(current)
            unsigned = str(named)
            if auth.kind == "api_key" and auth.key_in == "query":
                # Only apply_auth puts the key on, and only for its own host.
                unsigned = strip_query_param(unsigned, auth.key_name)
            header_key = auth.kind == "api_key" and auth.key_in == "header"
            # Only apply_auth puts a header key on, and only for its own
            # host: the transport lets its name through on a hop it signed.
            unsigned_headers = {"Accept": limits.accept}
            for name, value in (extra_headers or {}).items():
                if name.lower() == "accept":
                    unsigned_headers["Accept"] = value
                elif not (header_key and name.lower() == auth.key_name.lower()):
                    unsigned_headers[name] = value
            signed, headers = apply_auth(
                unsigned,
                unsigned_headers,
                auth,
                private_hosts=self._private_hosts,
            )
            extensions: dict[str, str] = {}
            if header_key and any(
                name.lower() == auth.key_name.lower() for name in headers
            ):
                extensions[_SIGN_IN_HEADER] = auth.key_name
            wire = _read(signed)
            if (wire.scheme, wire.raw_host, wire.port) != (
                named.scheme,
                named.raw_host,
                named.port,
            ):
                raise _refused()
            # httpx names the host the address names, once, whatever
            # extra_headers said.
            headers = {k: v for k, v in headers.items() if k.lower() != "host"}
            try:
                request = self._client.build_request(
                    "GET", wire, headers=headers, timeout=timeout, extensions=extensions
                )
            except ValueError:
                # A header httpx cannot encode (a key that is not ASCII); its
                # own error quotes the character.
                raise UpstreamError(
                    502, "refused", "A header of the request cannot be sent"
                ) from None
            try:
                response = await self._client.send(request, stream=True)
            except httpx.HTTPError as exc:
                raise _error_for(exc, body_started=False) from None
            except UnresolvableUrlError:
                # A network failure (the browser may still reach the host).
                raise UpstreamError(
                    502,
                    "upstream_error",
                    "The address could not be resolved",
                    network=True,
                ) from None
            except UnsafeUrlError:
                raise _refused() from None
            try:
                status = response.status_code
                location = response.headers.get("location")
                if status in _REDIRECTS and location:
                    if hop == MAX_REDIRECTS:
                        raise UpstreamError(
                            502,
                            "upstream_error",
                            "The service redirected too often",
                            upstream_status=status,
                        )
                    current = self._next_hop(named, location)
                    continue
                _check_status(response)
                content_type = _checked_content_type(
                    response.headers.get("content-type", "").strip(), limits, status
                )
                body_started = False

                def counted(piece: bytes) -> object:
                    nonlocal body_started
                    body_started = True
                    return write(piece)

                try:
                    await _stream_body(response, limits, counted)
                except httpx.HTTPError as exc:
                    raise _error_for(exc, body_started=body_started) from None
                etag = response.headers.get("etag")
                return status, content_type, time.monotonic() - started, etag
            finally:
                await response.aclose()
        raise AssertionError("the last hop returns or raises")

    @staticmethod
    def _next_hop(named: httpx.URL, location: str) -> str:
        """The address a ``Location`` names, read against the address that
        answered (without its sign-in). The next hop strips a query key from
        it before signing."""
        try:
            return str(named.join(location.strip()))
        except httpx.InvalidURL:
            raise _refused() from None


class _QueryFreeUrlFilter(logging.Filter):
    """Drops the query of the URLs httpx logs ("HTTP Request: GET <url>"): a
    connection's key name is free text, so ``redact_credentials`` may not
    know it. Never raises and keeps every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    arg.copy_with(query=None) if isinstance(arg, httpx.URL) else arg
                    for arg in record.args
                )
        except Exception:
            record.msg = _WITHHELD
            record.args = None
        return True


class _ReturnValueWithheldFilter(logging.Filter):
    """Keeps what httpcore's DEBUG trace says a step did, and withholds what it
    returned: ``receive_response_headers.complete`` lists every response
    header, so a key a service echoes into a ``Location`` (under a name
    ``redact_credentials`` may not know) or a session cookie would reach the
    log. Never raises and keeps every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            step, marker, _ = record.getMessage().partition(" return_value=")
            if marker:
                record.msg = f"{step} return_value=[withheld]"
                record.args = None
        except Exception:
            record.msg = _WITHHELD
            record.args = None
        return True


_WITHHELD = "[log message withheld: redaction failed]"
# Logging runs a logger's filters only for records logged on that logger, so
# every httpcore logger gets its own.
_LOGGERS = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)


def _install_log_filters() -> None:
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        first = _QueryFreeUrlFilter if name == "httpx" else _ReturnValueWithheldFilter
        if not any(isinstance(f, first) for f in logger.filters):
            # Before RedactingLogFilter, which formats the message: the
            # httpx URL is still an argument of its own then.
            logger.filters.insert(0, first())
        if not any(isinstance(f, RedactingLogFilter) for f in logger.filters):
            logger.addFilter(RedactingLogFilter())


_install_log_filters()
