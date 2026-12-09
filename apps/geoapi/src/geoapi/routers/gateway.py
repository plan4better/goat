"""The connections gateway's inspect and resolve routes.

``POST /connections/inspect`` reads a service and answers what it offers.
Our server reads it first, with the gateway's upstream client (guard, pinned
address, sign-in, limits). When it cannot reach the service and no sign-in
is involved, the answer names the documents still missing and the browser
fetches them as a courier, posting their raw bytes back with the same
request; only documents the engine asked for are used, and nothing in a
posted document is ever fetched. With a sign-in only the server reads, and
the courier never runs while a server delivered connection is browsed
either: a description from a browser's documents can only make a browser
delivered connection, and a browsed connection's description is stored for
everyone who opens it.

A saved connection is read with its stored address and sign-in. Browsing
(the stored address byte for byte, no sign-in kind named) needs read on the
connection and may answer from the stored description. Any other address,
or a named sign-in kind (one typed again, or "none" to read without the
stored one), is the edit flow: it needs write and never stores. The stored
sign-in only ever goes to the stored host: another host needs the sign-in
typed again.

``POST /connections/resolve`` builds browser templates from a description
the browser received, without a fetch or a database read.

``POST /layers/{id}/bounds`` answers the WGS84 box of a connection layer
without a stored extent, from the description (a COG's from the header in
its first bytes, fetched like every upstream request and read in memory:
GDAL never gets an address), and stores it once.

``GET /layers/{id}/access`` decides who may draw a server delivered layer
and hands out its tile and legend paths, signed for ``URL_TTL_SECONDS``
with the layer, the connection's version and the chosen service style. The proxies
behind them check the signature before anything else, then build the
upstream request at request time from the connection row, the cached
description and the layer's resource: nothing of an upstream URL comes from
the request or reaches the browser. A vector tile layer's tiles are passed on
as vector tiles, a PMTiles file's read by range (``services/remote_pmtiles``).

``GET /connections/{id}/access`` does the same for a preview: a reader of a
server delivered connection gets signed paths that draw service layers of
it before any layer exists, built like a layer's from the service's default
resource for the named layers and the chosen styles. The legend paths of a
preview, and those the inspect route puts into a browsed connection's
description, name a service layer and the index of one of its styles.

Secrets never leave: descriptions pass through ``for_browser``, the
service's error text is redacted with the sign-in's secrets, and an upstream
or parser error is logged by its type only and answered neutrally.

With billing on, what the GET routes deliver (tiles, legends and the access
answers) counts as traffic (``credit_metering.record_connections``, service
``connections``), as the middleware counts the GETs of a collection, its
metadata included: a layer's to the layer and its owner's organization, as a
collection's; a preview's to the connection's organization, with no layer.
Only a reader of the connection gets a preview's paths, and a connection is
shared only inside its own organization, so that is the organization of the
user browsing. The POST routes (inspect, resolve, bounds) count for nothing,
as a collection's POSTs.
"""

import asyncio
import binascii
import codecs
import logging
import math
import re
import time
import weakref
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, TypeVar, cast, get_args
from urllib.parse import quote, urlsplit
from uuid import UUID

import rasterio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from goatlib.connections.address import one_subdomain, strip_query_param
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.fetch import (
    LEGEND_LIMITS,
    TILE_LIMITS,
    VECTOR_TILE_LIMITS,
    Limits,
    UpstreamClient,
    UpstreamError,
    UpstreamResponse,
    document_from_error,
)
from goatlib.connections.inspect import (
    DOCUMENT_KINDS,
    MAX_ROUNDS,
    Described,
    NeedDocuments,
    for_browser,
    from_storage,
    inspect_step,
    part_for_browser,
    resolve,
    service_host,
)
from goatlib.connections.limits import MAX_LAYERS, NAME_MAX_CHARS, URL_MAX_CHARS
from goatlib.connections.model import (
    DETAIL_MAX_CHARS,
    Delivery,
    FetchedDocument,
    Kind,
    MapRequest,
    OfferKind,
    Outcome,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.mvt import GZIP_MAGIC
from goatlib.connections.ogc import OgcKind, capabilities_request_url
from goatlib.connections.registry import adapter_for, kind_of_address
from goatlib.connections.resources import (
    LayerResource,
    VectorTileResource,
    WfsResource,
    WmsResource,
    WmtsResource,
    parse_resource,
)
from goatlib.secrets import parse_keys
from goatlib.utils.credentials import redact_secrets, replace_secrets
from goatlib.utils.layer import InvalidLayerIdError, normalize_layer_id
from pydantic import BaseModel, PrivateAttr, ValidationError
from rasterio.io import MemoryFile
from rasterio.warp import transform_bounds

from geoapi.config import settings
from geoapi.deps.auth import get_optional_user_id, get_user_id
from geoapi.middleware import credit_metering
from geoapi.models.gateway import (
    BoundsRead,
    BoundsRequest,
    CourierDocument,
    InspectRequest,
    InspectResult,
    LayerAccessRead,
    ResolvedLayer,
    ResolveRequest,
    ResolveResult,
    is_pmtiles,
)
from geoapi.services import gateway_state
from geoapi.services.connection_store import (
    ConnectionRecord,
    LayerConnection,
    connection_store,
)
from geoapi.services.description_cache import (
    DESCRIPTION_MAX_AGE_SECONDS,
    SAMPLE_TILE_LIMITS,
    DescriptionCache,
    document_limits,
    is_range,
    map_request_for,
    range_request,
)
from geoapi.services.gateway_metrics import GatewayRoute, gateway_metrics
from geoapi.services.gateway_signing import (
    URL_TTL_SECONDS,
    Route,
    offer_legend_subject,
    preview_subject,
    sign,
    signing_keys,
    verify,
)
from geoapi.services.gateway_templates import fill_template
from geoapi.services.remote_pmtiles import PMTilesRefused, remote_pmtiles

logger = logging.getLogger(__name__)

router = APIRouter(prefix="", tags=["Gateway"])

# Request bodies, at most: an inspect request carries courier documents
# (base64), a resolve request one description.
INSPECT_MAX_BODY = 25 * 2**20
RESOLVE_MAX_BODY = 5 * 2**20
# Inspect requests that make a server fetch or parse posted documents, per
# user and pod, in a sliding window: before a connection exists the route
# fetches any public address a signed-in user names, and the limit keeps it
# from being a general fetcher or parser.
INSPECT_PER_MINUTE = 20
_WINDOW_SECONDS = 60.0
_MAX_TRACKED_USERS = 10_000

# user id -> the times of their counted requests in the window. Insertion
# order doubles as eviction order; a user's entry moves to the end on use.
_fetching: dict[UUID, deque[float]] = {}
# connection id -> its background refresh while one runs.
_refreshing: dict[UUID, "asyncio.Task[None]"] = {}

# Token characters of a charset name in a Content-Type header.
_CHARSET = re.compile(r";\s*charset\s*=\s*\"?([A-Za-z0-9._:-]{1,40})", re.IGNORECASE)
# An XML declaration that names its encoding, in an ASCII compatible encoding.
_PROLOG_ENCODING = re.compile(
    rb"^\s*<\?xml\s[^>]*?\bencoding\s*=\s*[\"'][A-Za-z][A-Za-z0-9._-]*[\"']"
)
_BOMS = (codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
# The charsets a courier document is transcoded from, by ``codecs.lookup``
# name: codecs that decode in linear time. Any other (a pure Python codec
# such as punycode takes quadratic time) leaves the bytes as they are, and
# UTF-8, the parser's default, needs nothing.
_DOCUMENT_CHARSETS = frozenset(
    {
        "ascii",
        "utf-8-sig",
        "utf-16",
        "utf-16-le",
        "utf-16-be",
        "utf-32",
        "utf-32-le",
        "utf-32-be",
        *(f"iso8859-{n}" for n in range(1, 17) if n != 12),
        *(f"cp125{n}" for n in range(9)),
        "shift_jis",
        "euc_jp",
        "gb2312",
        "gbk",
        "gb18030",
        "big5",
        "euc_kr",
    }
)

M = TypeVar("M", bound=BaseModel)

# The services an OGC services entry offers (``OfferKind``).
_OFFER_KINDS: frozenset[str] = frozenset(get_args(OfferKind))


def _clock() -> float:
    return time.monotonic()


def _epoch() -> int:
    return int(time.time())


def _utcnow() -> datetime:
    return datetime.now(UTC)


# --- request plumbing --------------------------------------------------------


async def _read_body(request: Request, limit: int) -> bytes:
    """The raw body, or 413 once it is larger than ``limit``: by its declared
    length before anything is read, else while it streams in."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "The request is too large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(413, "The request is too large")
    return bytes(body)


def _parse(model: type[M], raw: bytes) -> M:
    """The validated body; a 422 that repeats no value of it (a missing field
    would put the whole body, password included, into its ``input``)."""
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        errors = [
            {**item, "loc": ("body", *item["loc"])}
            for item in error.errors(
                include_input=False, include_context=False, include_url=False
            )
        ]
        raise RequestValidationError(errors) from None


@dataclass
class _Exchange:
    """What the one metrics record of a request names."""

    route: GatewayRoute
    organization: str = "none"
    kind: str = "unknown"
    connection_id: UUID | None = None
    layer_id: str | None = None
    outcome: Outcome = "refused"
    upstream_seconds: float | None = None
    bytes_sent: int = 0
    status: int = 500
    # Whom a delivered tile or legend is charged to: an organization, the
    # user it is booked under and the layer. No organization, no charge.
    charge_organization: UUID | None = None
    charge_owner: UUID | None = None
    charge_layer: str | None = None

    def add_seconds(self, seconds: float) -> None:
        self.upstream_seconds = (self.upstream_seconds or 0.0) + seconds

    def charge_to(
        self,
        organization: UUID | None,
        owner: UUID | None = None,
        layer: str | None = None,
    ) -> None:
        self.charge_organization = organization
        self.charge_owner = owner
        self.charge_layer = layer

    def record(self) -> None:
        gateway_metrics.record(
            organization=self.organization,
            kind=self.kind,
            route=self.route,
            outcome=self.outcome,
            bytes_sent=self.bytes_sent,
            upstream_seconds=self.upstream_seconds,
            connection_id=self.connection_id,
            layer_id=self.layer_id,
            status=self.status,
        )


def _answer(exchange: _Exchange, model: BaseModel) -> JSONResponse:
    response = JSONResponse(model.model_dump(mode="json"))
    exchange.status = 200
    exchange.bytes_sent = len(response.body)
    return response


# --- rate limit and background refresh ----------------------------------------


def _take_slot(user_id: UUID) -> None:
    """Counts a request that makes a server fetch or parses a posted
    document; 429 with ``Retry-After`` when the user made
    ``INSPECT_PER_MINUTE`` of them in the window."""
    now = _clock()
    calls = _fetching.pop(user_id, None)
    if calls is None:
        calls = deque()
        if len(_fetching) >= _MAX_TRACKED_USERS:
            _fetching.pop(next(iter(_fetching)))
    _fetching[user_id] = calls
    while calls and now - calls[0] >= _WINDOW_SECONDS:
        calls.popleft()
    if len(calls) >= INSPECT_PER_MINUTE:
        wait = max(1, math.ceil(calls[0] + _WINDOW_SECONDS - now))
        raise HTTPException(
            429,
            "Too many services read, try again shortly",
            headers={"Retry-After": str(wait)},
        )
    calls.append(now)


async def _refresh(cache: DescriptionCache, connection: ConnectionRecord) -> None:
    try:
        await cache.refresh(connection)
    except Exception as error:  # noqa: BLE001 - the stored description stays
        logger.warning(
            "gateway.refresh_failed connection=%s error=%s",
            connection.id,
            type(error).__name__,
        )


def _refresh_in_background(connection: ConnectionRecord) -> None:
    """Reads the service again for an old stored description, on the server
    with the stored sign-in; one at a time per connection on this pod."""
    cache = gateway_state.description_cache
    if cache is None or connection.id in _refreshing:
        return
    task = asyncio.create_task(_refresh(cache, connection))
    _refreshing[connection.id] = task

    def forget(done: "asyncio.Task[None]") -> None:
        if _refreshing.get(connection.id) is done:
            del _refreshing[connection.id]

    task.add_done_callback(forget)


# --- sign-in and addresses -----------------------------------------------------


def _secret(value: Any) -> str | None:
    text = value.get_secret_value() if value is not None else ""
    return text or None


def _typed_auth(body: InspectRequest) -> UpstreamAuth:
    """The sign-in the request types; none when it names no kind or "none"."""
    host = service_host(body.url) or ""
    if body.auth_kind == "basic":
        return UpstreamAuth(
            kind="basic",
            host=host,
            username=body.username,
            password=_secret(body.password),
        )
    if body.auth_kind == "api_key":
        return UpstreamAuth(
            kind="api_key",
            host=host,
            key=_secret(body.key),
            key_in=body.api_key_in,
            key_name=body.api_key_name,
        )
    return UpstreamAuth(kind="none", host=host)


def _key_param(auth: UpstreamAuth) -> str | None:
    """The query parameter the sign-in's key travels in, if any."""
    if auth.kind == "api_key" and auth.key_in == "query":
        return auth.key_name
    return None


def _without_key(url: str, auth: UpstreamAuth) -> str:
    key_param = _key_param(auth)
    return strip_query_param(url, key_param) if key_param else url


def _preview_legends(
    keys: list[bytes], connection_id: UUID, exp: int
) -> Callable[[str, int], str]:
    """The signed path, until ``exp``, the gateway serves the legend of a
    service layer's ``n``-th style under: the layer name signed as it is and
    percent-encoded in the path, where it may hold "/". No version: the path
    names the connection, the layer and the style's index."""

    def path(layer: str, n: int) -> str:
        sig = sign(
            keys[0], "connection-legend", f"{connection_id}|{layer}|legend|{n}", exp
        )
        return (
            f"/connections/{connection_id}/preview/legend/"
            f"{quote(layer, safe='')}/{n}?exp={exp}&sig={sig}"
        )

    return path


def _offer_legends(
    keys: list[bytes], connection_id: UUID, offer: OfferKind, exp: int
) -> Callable[[str, int], str]:
    """``_preview_legends`` for the service of an OGC services entry of one
    offer kind: the same path with ``offer`` in its query, signed as a
    ``connection-offer-legend`` (``offer_legend_subject``), so a path of one
    offer opens no legend of another."""

    def path(layer: str, n: int) -> str:
        subject = offer_legend_subject(connection_id, offer, layer, n)
        sig = sign(keys[0], "connection-offer-legend", subject, exp)
        return (
            f"/connections/{connection_id}/preview/legend/"
            f"{quote(layer, safe='')}/{n}?exp={exp}&sig={sig}&offer={offer}"
        )

    return path


def _legend_path(connection_id: UUID) -> Callable[[str, int], str] | None:
    """The signed path the gateway serves a style's legend of the connection
    under (``_preview_legends``); None without ``CONNECTION_SECRETS_KEY``."""
    keys = _keys()
    if not keys:
        return None
    return _preview_legends(keys, connection_id, _epoch() + URL_TTL_SECONDS)


def _offer_legend_path(
    connection_id: UUID,
) -> Callable[[str], Callable[[str, int], str] | None] | None:
    """Per offer kind, the signed legend path of that service of the entry
    (``_offer_legends``); None without ``CONNECTION_SECRETS_KEY``."""
    keys = _keys()
    if not keys:
        return None
    exp = _epoch() + URL_TTL_SECONDS

    def per_offer(kind: str) -> Callable[[str, int], str] | None:
        if kind not in _OFFER_KINDS:
            return None
        return _offer_legends(keys, connection_id, cast(OfferKind, kind), exp)

    return per_offer


def _probe_url(
    address: str, kind: Kind | None, description: ServiceDescription | None
) -> str | None:
    """What the browser loads to see whether it reaches the service: tile
    0/0/0 of a tile template; for a kind whose adapter names its documents
    (an OGC services entry, OGC API Tiles, vector tiles; the address's
    shape names the kind when none is given) the first document it asks
    for; else the first capabilities request. None for a COG, a template
    with other placeholders, a byte range (a PMTiles file is read by our
    server only) or an address that is none."""
    if description is not None and description.direct:
        if description.kind == "cog":
            return None
        tile = one_subdomain(description.address)
        for token in ("{z}", "{x}", "{y}", "{-y}"):
            tile = tile.replace(token, "0")
        return None if "{" in tile else tile
    if kind is None:
        kind = kind_of_address(address.strip())
    if kind in ("xyz", "cog"):
        return None
    if kind in DOCUMENT_KINDS:
        try:
            wanted = adapter_for(kind).documents(address.strip(), {})
        except (ServiceRefused, DocumentRefused, ValueError):
            return None
        first = wanted[0] if wanted else None
        return None if first is None or is_range(first) else first
    try:
        return capabilities_request_url(address, cast(OgcKind | None, kind))
    except ServiceRefused:
        return None


def _courier_body(body: bytes, content_type: str | None) -> bytes:
    """The posted bytes as the parser reads them: as they are when an XML
    declaration names the encoding (or a byte order mark shows it); else
    decoded with the ``Content-Type`` charset, when it is one of
    ``_DOCUMENT_CHARSETS``, and sent on as UTF-8, which the parser assumes
    without a declaration. Any other charset leaves the bytes as they are."""
    if body.startswith(_BOMS) or _PROLOG_ENCODING.match(body):
        return body
    found = _CHARSET.search(content_type or "")
    if found is None:
        return body
    try:
        name = codecs.lookup(found.group(1)).name
    except LookupError:
        return body
    if name not in _DOCUMENT_CHARSETS:
        return body
    try:
        return body.decode(name).encode("utf-8")
    except (UnicodeError, ValueError):
        return body


def _courier_document(document: CourierDocument) -> FetchedDocument:
    """The document the engine gets for a courier document it asked for:
    decoded from base64 and transcoded. Runs in the step's thread, and only
    for URLs the engine names."""
    if document.failure is not None:
        return FetchedDocument(url=document.url, failure=document.failure)
    try:
        body = document.body()
    except (binascii.Error, ValueError):
        return FetchedDocument(url=document.url, status=document.status)
    if body is not None:
        body = _courier_body(body, document.content_type)
    return FetchedDocument(url=document.url, status=document.status, body=body)


def _posted(documents: list[CourierDocument]) -> dict[str, CourierDocument]:
    """The courier documents by URL, the first of each URL kept, as posted:
    nothing is decoded until the engine names the URL."""
    posted: dict[str, CourierDocument] = {}
    for document in documents:
        posted.setdefault(document.url, document)
    return posted


# --- reading a service -----------------------------------------------------------


@dataclass
class _Read:
    """How reading a service ended: a description, the documents the
    browser must fetch, or a refusal."""

    description: ServiceDescription | None = None
    need: list[str] | None = None
    refused: ServiceRefused | None = None
    by_browser: bool = False
    fetched: bool = False
    counted: bool = False
    # The first server fetch's outcome, what the connection's status follows.
    first_outcome: Outcome | None = None
    first_status: int | None = None
    timed_out: bool = False


def _take_and_step(
    address: str,
    kind: Kind | None,
    documents: dict[str, FetchedDocument],
    taken: dict[str, CourierDocument],
    secrets: list[str],
) -> tuple[NeedDocuments | Described, dict[str, FetchedDocument]]:
    """The courier documents the engine asked for last round, decoded, and
    the next step with them."""
    converted = {url: _courier_document(document) for url, document in taken.items()}
    step = inspect_step(
        address, kind=kind, documents={**documents, **converted}, secrets=secrets
    )
    return step, converted


async def _step(
    address: str,
    kind: Kind | None,
    documents: dict[str, FetchedDocument],
    taken: dict[str, CourierDocument],
    secrets: list[str],
) -> tuple[NeedDocuments | Described, dict[str, FetchedDocument]]:
    """``_take_and_step`` in a thread: decoding and parsing are CPU bound
    and never run on the event loop. An error other than a refusal is
    logged by its type only: its text may quote the document."""
    try:
        return await asyncio.to_thread(
            _take_and_step, address, kind, dict(documents), dict(taken), secrets
        )
    except ServiceRefused:
        raise
    except Exception as error:  # noqa: BLE001 - never echo upstream content
        logger.warning("gateway.inspect_unreadable error=%s", type(error).__name__)
        raise ServiceRefused("unrecognised") from None


async def _read_service(
    address: str,
    kind: Kind | None,
    *,
    auth: UpstreamAuth,
    client: UpstreamClient | None,
    connection_id: UUID | None,
    posted: dict[str, CourierDocument],
    courier: bool,
    count: Callable[[], None],
    exchange: _Exchange,
) -> _Read:
    """The rounds of documents the engine names, at most ``MAX_ROUNDS``:
    each taken from the courier's documents when posted, else fetched by our
    server with the sign-in. A network failure with the courier allowed
    leaves the URL to the browser; any other failure goes to the engine as
    the document it gives. Without a ``client`` nothing is fetched: every
    URL not posted is left to the browser (a caller that just failed to read
    the service on the server).

    A byte range (``is_range``: a PMTiles read) is read by our server only,
    as ``range_request`` says: never taken from the courier's documents and
    never left to the browser, so a range not fetched here ends the read as
    ``unreachable``. A vector tile template's sample tile is fetched within
    ``SAMPLE_TILE_LIMITS``; an answer past them is ``document_refused``."""
    read = _Read()
    documents: dict[str, FetchedDocument] = {}
    taken: dict[str, CourierDocument] = {}
    secrets = auth.secrets()
    limits = document_limits(address, kind)

    def count_once() -> None:
        # Before the first server fetch or the first posted document taken.
        if not read.counted:
            count()
            read.counted = True

    async def fetch(url: str) -> FetchedDocument | None:
        assert client is not None
        count_once()
        read.fetched = True
        first = read.first_outcome is None
        target, headers = range_request(url)
        try:
            response = await client.get(
                target,
                auth=auth,
                limits=limits,
                connection_id=connection_id,
                extra_headers=headers,
            )
        except UpstreamError as error:
            if first:
                read.first_outcome = error.outcome
                read.first_status = error.upstream_status
                read.timed_out = error.outcome == "timeout"
            if error.network and courier and not is_range(url):
                return None
            answered = error.upstream_status is not None and error.upstream_status < 300
            if limits is SAMPLE_TILE_LIMITS and answered and not error.network:
                # The sample tile came, larger than a tile is read at.
                raise ServiceRefused("document_refused") from None
            return document_from_error(url, error)
        except Exception as error:  # noqa: BLE001 - never echo upstream content
            logger.warning("gateway.fetch_failed error=%s", type(error).__name__)
            if first:
                read.first_outcome = "upstream_error"
            raise ServiceRefused("unreachable") from None
        if first:
            read.first_outcome = "ok"
            read.first_status = response.status
        exchange.add_seconds(response.seconds)
        return response.to_document(url)

    try:
        for rounds in range(MAX_ROUNDS + 1):
            step, converted = await _step(address, kind, documents, taken, secrets)
            documents.update(converted)
            taken = {}
            if isinstance(step, Described):
                read.description = step.description
                return read
            if rounds == MAX_ROUNDS:
                break
            missing: list[str] = []
            for url in step.urls:
                ranged = is_range(url)
                if url in posted and not ranged:
                    count_once()
                    taken[url] = posted[url]
                    read.by_browser = True
                elif ranged and (missing or client is None):
                    # A byte range is our server's to read, never the browser's.
                    raise ServiceRefused("unreachable")
                elif missing or client is None:
                    # The server could not reach the service a moment ago.
                    missing.append(url)
                else:
                    document = await fetch(url)
                    if document is None:
                        # Never a range: ``fetch`` gives one to the engine.
                        missing.append(url)
                    else:
                        documents[url] = document
            if missing:
                read.need = missing
                return read
        # The engine asks for two rounds at most; a service that seems to
        # need more is not one it reads.
        raise ServiceRefused("unrecognised")
    except ServiceRefused as refused:
        read.refused = refused
        return read


def _outcome(result: InspectResult, read: _Read | None) -> Outcome:
    if result.state != "failed":
        return "ok"
    if result.failure in ("invalid", "refused_address", "document_refused"):
        return "refused"
    if read is not None and read.timed_out:
        return "timeout"
    return "upstream_error"


def _detail(detail: str | None, secrets: list[str]) -> str | None:
    """The service's own text, redacted with the sign-in's secrets and only
    then cut, so no cut leaves part of a secret."""
    if not detail:
        return None
    return redact_secrets(detail, secrets)[:DETAIL_MAX_CHARS]


# --- inspect -----------------------------------------------------------------------


@dataclass
class _Plan:
    """Who reads what for one inspect request."""

    auth: UpstreamAuth
    kind: Kind | None
    delivery: Delivery
    connection: ConnectionRecord | None
    browsing: bool
    courier: bool
    # The address the browser form names (never with the sign-in's key).
    address: str
    legend_path: Callable[[str, int], str] | None
    # What every text and URL in the answer is redacted with.
    redact: list[str]
    # Whether the caller may edit the connection, once asked.
    may_write: bool | None = None
    # The address read: the typed one, or an offer's stored address.
    read_address: str = ""
    # One service of a saved OGC services entry, and the legend paths of the
    # entry's services by offer kind.
    offer: OfferKind | None = None
    part_legend_path: Callable[[str], Callable[[str, int], str] | None] | None = None


async def _plan(body: InspectRequest, user_id: UUID, exchange: _Exchange) -> _Plan:
    connection: ConnectionRecord | None = None
    browsing = False
    may_write: bool | None = None
    # The stored sign-in is used when the request names no sign-in kind.
    uses_stored = False
    kind = body.kind
    if body.connection_id is None:
        auth = _typed_auth(body)
    else:
        # Fresh: right after an address change the cached row would take the
        # new address for the edit flow.
        connection = await connection_store.connection(body.connection_id, fresh=True)
        if connection is None or connection.deleted:
            raise HTTPException(404, "Connection not found")
        # Read first, so someone who may not use the connection learns
        # nothing about it, not even its kind.
        if not await connection_store.can(connection.id, user_id, "read"):
            raise HTTPException(403, "Not allowed to use this connection")
        exchange.connection_id = connection.id
        exchange.organization = str(connection.organization_id or "none")
        exchange.kind = connection.kind
        if body.kind is not None and body.kind != connection.kind:
            raise HTTPException(400, "The kind does not match the connection")
        kind = cast(Kind, connection.kind)
        uses_stored = body.auth_kind is None
        browsing = uses_stored and body.url == connection.url
        if body.offer is not None and (connection.kind != "ogc" or not browsing):
            raise HTTPException(
                400,
                "A service is read from a saved OGC services entry, with its "
                "stored address and sign-in",
            )
        if not browsing:
            # Another address, a typed sign-in, or none at all: the edit flow.
            if not await connection_store.can(connection.id, user_id, "write"):
                raise HTTPException(403, "Not allowed to edit this connection")
            may_write = True
        if uses_stored:
            # The stored sign-in, unchanged: apply_auth signs only its host.
            auth = connection.auth
            if auth.kind != "none" and service_host(body.url) != auth.host:
                raise HTTPException(400, "Enter the sign-in again for another host")
        else:
            auth = _typed_auth(body)
    if body.offer is not None and connection is None:
        raise HTTPException(
            400,
            "A service is read from a saved OGC services entry, with its "
            "stored address and sign-in",
        )
    read_address = body.url
    if body.offer is not None:
        assert connection is not None
        offered = _offer_url(connection, body.offer)
        if offered is None:
            raise HTTPException(404, "The connection does not offer this service")
        read_address, kind = offered, body.offer
    signed_in = auth.kind != "none"
    # A PMTiles file is read by byte ranges, on our server only (a browser
    # delivery named for one is refused as the body is read).
    pmtiles = is_pmtiles(read_address)
    if body.delivery is not None:
        delivery = body.delivery
    elif (
        signed_in
        or pmtiles
        or (uses_stored and connection is not None and connection.delivery == "server")
    ):
        delivery = "server"
    else:
        delivery = "browser"
    if delivery == "browser" and signed_in:
        raise HTTPException(400, "A sign-in needs delivery through GOAT")
    courier = (
        not signed_in
        and delivery == "browser"
        and not pmtiles
        and not (
            browsing and connection is not None and connection.delivery == "server"
        )
    )
    if browsing and connection is not None:
        address = connection.url
    else:
        address = _without_key(body.url.strip(), auth)
    legend_path = None
    part_legend_path = None
    if (
        browsing
        and connection is not None
        and connection.delivery == "server"
        and delivery == "server"
    ):
        legend_path = _legend_path(connection.id)
        part_legend_path = _offer_legend_path(connection.id)
        if body.offer is not None and part_legend_path is not None:
            # The service answered alone: its legends are the offer's.
            legend_path = part_legend_path(body.offer)
    redact = auth.secrets()
    username = auth.username or ""
    if browsing and connection is not None and auth.kind == "basic":
        # A reader never sees the stored user name either; a short one would
        # blank out too much ordinary text.
        if len(username) >= 3:
            may_write = await connection_store.can(connection.id, user_id, "write")
            if not may_write:
                redact.append(username)
    return _Plan(
        auth=auth,
        kind=kind,
        delivery=delivery,
        connection=connection,
        browsing=browsing,
        courier=courier,
        address=address,
        legend_path=legend_path,
        redact=redact,
        may_write=may_write,
        read_address=read_address,
        offer=body.offer,
        part_legend_path=part_legend_path,
    )


def _offer_url(connection: ConnectionRecord, offer: OfferKind) -> str | None:
    """The stored address of the entry's service of this kind
    (``config.offers``, which core checked to be on the entry's own host, so
    the entry's sign-in goes nowhere else); None when it offers none."""
    offers = connection.config.get("offers")
    for item in offers if isinstance(offers, list) else []:
        if (
            isinstance(item, dict)
            and item.get("kind") == offer
            and isinstance(item.get("url"), str)
        ):
            return cast(str, item["url"])
    return None


async def _may_write(plan: _Plan, user_id: UUID) -> bool:
    connection = plan.connection
    if plan.may_write is None and connection is not None:
        plan.may_write = await connection_store.can(connection.id, user_id, "write")
    return bool(plan.may_write)


async def _described(
    plan: _Plan,
    description: ServiceDescription,
    *,
    fetched_by: str,
    described_at: datetime,
) -> InspectResult:
    secrets = plan.redact
    if plan.offer is not None:
        # One service of an entry: its own form, on the entry's address.
        form = await asyncio.to_thread(
            part_for_browser,
            description,
            delivery=plan.delivery,
            address=plan.address,
            secrets=secrets,
            key_param=_key_param(plan.auth),
            legend_path=plan.legend_path,
        )
    else:
        form = await asyncio.to_thread(
            for_browser,
            description,
            delivery=plan.delivery,
            address=plan.address,
            secrets=secrets,
            key_param=_key_param(plan.auth),
            legend_path=plan.legend_path,
            part_legend_path=plan.part_legend_path,
        )
    probe = _plan_probe(plan, description)
    return InspectResult(
        state="described",
        description=form.model_dump(mode="json"),
        fetched_by=fetched_by,  # type: ignore[arg-type]
        described_at=described_at,
        probe_url=None if probe is None else replace_secrets(probe, secrets),
    )


def _plan_probe(plan: _Plan, description: ServiceDescription | None) -> str | None:
    """``_probe_url`` of what the plan reads. A service of an entry delivered
    through GOAT has none: its address is not the entry's, and no upstream
    address reaches the browser."""
    if plan.offer is not None:
        if plan.delivery == "server":
            return None
        return _probe_url(plan.read_address, plan.kind, description)
    return _probe_url(plan.address, plan.kind, description)


async def _from_storage(plan: _Plan) -> InspectResult | None:
    """The answer from the stored description of a browsed connection; None
    when nothing is stored, or for one service of an entry, when the stored
    entry lists no such service. An old one is read again in the
    background."""
    connection = plan.connection
    assert connection is not None
    try:
        stored = await connection_store.stored_description(connection.id)
    except Exception as error:  # noqa: BLE001 - the service can still be read
        logger.warning(
            "gateway.stored_description_failed connection=%s error=%s",
            connection.id,
            type(error).__name__,
        )
        return None
    if stored is None:
        return None
    age = (_utcnow() - stored.described_at).total_seconds()
    if age > DESCRIPTION_MAX_AGE_SECONDS:
        _refresh_in_background(connection)
    description = from_storage(stored.description, address=connection.url)
    if plan.offer is not None:
        part = description.parts.get(plan.offer)
        if part is None:
            return None
        description = part
    return await _described(
        plan, description, fetched_by="stored", described_at=stored.described_at
    )


async def _store(
    plan: _Plan, read: _Read, description: ServiceDescription, user_id: UUID
) -> None:
    """Stores what a browsing request read: always after a server read; after
    a courier round only for a caller who may edit the connection, so a
    reader's browser cannot change the layer list others see."""
    connection = plan.connection
    if not plan.browsing or connection is None or plan.offer is not None:
        # One service read alone is no description of the entry.
        return
    try:
        if read.by_browser and not await _may_write(plan, user_id):
            return
        await connection_store.store_description(connection, description)
    except Exception as error:  # noqa: BLE001 - the answer stands without it
        logger.warning(
            "gateway.store_description_failed connection=%s error=%s",
            connection.id,
            type(error).__name__,
        )


async def _inspect(
    body: InspectRequest, user_id: UUID, exchange: _Exchange
) -> tuple[InspectResult, _Read | None]:
    client = gateway_state.upstream_client
    if client is None:
        raise HTTPException(503, "The gateway is not ready")
    if body.kind is not None:
        exchange.kind = body.kind
    plan = await _plan(body, user_id, exchange)
    if plan.browsing and not body.refresh:
        stored = await _from_storage(plan)
        if stored is not None:
            return stored, None
    connection = plan.connection
    read = await _read_service(
        plan.read_address,
        plan.kind,
        auth=plan.auth,
        client=client,
        connection_id=connection.id if connection is not None else None,
        posted=_posted(body.documents) if plan.courier else {},
        courier=plan.courier,
        count=lambda: _take_slot(user_id),
        exchange=exchange,
    )
    if (
        plan.browsing
        and connection is not None
        and connection.delivery == "server"
        and read.first_outcome is not None
    ):
        # Reading the capabilities: a refused sign-in here may ask for it.
        await connection_store.report(
            connection.id,
            outcome=read.first_outcome,
            upstream_status=read.first_status,
            capabilities=True,
        )
    secrets = plan.redact
    probe = _plan_probe(plan, read.description)
    probe = None if probe is None else replace_secrets(probe, secrets)
    if read.description is not None:
        exchange.kind = read.description.kind
        await _store(plan, read, read.description, user_id)
        result = await _described(
            plan,
            read.description,
            fetched_by="browser" if read.by_browser else "server",
            described_at=_utcnow(),
        )
        return result, read
    if read.need is not None:
        return InspectResult(
            state="need_documents", need=read.need, probe_url=probe
        ), read
    refused = read.refused or ServiceRefused("unrecognised")
    fetched_by = "browser" if read.by_browser else "server" if read.fetched else None
    return (
        InspectResult(
            state="failed",
            failure=refused.reason,
            upstream_status=refused.upstream_status,
            detail=_detail(refused.detail, secrets),
            fetched_by=fetched_by,  # type: ignore[arg-type]
            probe_url=probe,
        ),
        read,
    )


@router.post(
    "/connections/inspect",
    response_model=InspectResult,
    summary="What a map service offers",
)
async def inspect_service(
    request: Request, user_id: UUID = Depends(get_user_id)
) -> JSONResponse:
    """Reads a service (the body is an ``InspectRequest``): on our server
    when it can, through the browser's documents when it cannot and no
    sign-in is involved, or from a saved connection's stored description."""
    exchange = _Exchange(route="inspect")
    try:
        raw = await _read_body(request, INSPECT_MAX_BODY)
        body = _parse(InspectRequest, raw)
        result, read = await _inspect(body, user_id, exchange)
        exchange.outcome = _outcome(result, read)
        return _answer(exchange, result)
    except HTTPException as error:
        exchange.status = error.status_code
        raise
    except RequestValidationError:
        exchange.status = 422
        raise
    except asyncio.CancelledError:
        exchange.status = 504
        exchange.outcome = "timeout"
        raise
    finally:
        exchange.record()


# --- resolve -------------------------------------------------------------------------


class _IndexedDescription(ServiceDescription):
    """A posted description whose ``layer`` lookups go through one index,
    built on first use. The adapters look up every name a resource lists;
    ``ServiceDescription.layer`` scans the layers each time, which over
    posted lists of thousands of names and layers takes minutes."""

    _index: dict[str, ServiceLayer] | None = PrivateAttr(default=None)

    def layer(self, name: str) -> ServiceLayer | None:
        if self._index is None:
            index: dict[str, ServiceLayer] = {}
            for layer in self.layers:
                # The first layer of each name, as ``ServiceDescription.layer``.
                index.setdefault(layer.name, layer)
            self._index = index
        return self._index.get(name)


def _names(resource: LayerResource) -> list[str]:
    if isinstance(resource, WmsResource):
        return list(resource.layers)
    if isinstance(resource, WmtsResource):
        return [resource.layer]
    if isinstance(resource, WfsResource):
        return [resource.type_name]
    return []


def _completed(
    description: ServiceDescription, resource: LayerResource
) -> LayerResource:
    """The resource with each option it leaves open filled with the
    service's default (``default_resource``), so the stored resource names
    what the template was built with."""
    default = adapter_for(description.kind).default_resource(
        description, _names(resource)
    )
    if type(default) is not type(resource):
        return resource
    chosen = {
        name: value
        for name, value in resource.model_dump().items()
        if name in resource.model_fields_set and value is not None and value != []
    }
    return cast(
        LayerResource, type(resource).model_validate({**default.model_dump(), **chosen})
    )


def _offered_styles(
    description: ServiceDescription, resource: LayerResource
) -> list[dict[str, Any]]:
    """The styles the one named layer offers, bounded as the adapters bound
    them (the description came from a browser): a style named longer than
    ``NAME_MAX_CHARS`` is left out and a longer title is cut, so what core
    keeps of a layer's styles never refuses the layer."""
    names = _names(resource)
    if len(names) != 1 or isinstance(resource, WfsResource):
        return []
    layer = description.layer(names[0])
    if layer is None:
        return []
    return [
        {
            "name": style.name,
            "title": None if style.title is None else style.title[:NAME_MAX_CHARS],
            "legend_url": style.legend_url,
        }
        for style in layer.styles
        if len(style.name) <= NAME_MAX_CHARS
    ]


def _resolved(
    description: ServiceDescription, resource: LayerResource
) -> ResolvedLayer:
    try:
        completed = _completed(description, resource)
    except Exception:  # noqa: BLE001 - the description came from a browser
        completed = resource
    try:
        request = resolve(
            description, completed, delivery="browser", connection_host=None
        )
    except Exception as error:  # noqa: BLE001 - the description came from a browser
        logger.warning("gateway.resolve_failed error=%s", type(error).__name__)
        request = None
    styles = _offered_styles(description, resource)
    if request is None:
        return ResolvedLayer(offered=False, styles=styles)
    return ResolvedLayer(
        offered=True,
        url=request.template,
        legend_urls=list(request.legend_urls),
        resource=completed.model_dump(mode="json"),
        styles=styles,
        tile_size=request.tile_size,
    )


@router.post(
    "/connections/resolve",
    response_model=ResolveResult,
    summary="Browser templates for layers of a service",
    # Signed-in users only.
    dependencies=[Depends(get_user_id)],
)
async def resolve_layers(request: Request) -> JSONResponse:
    """What the map loads for each resource (the body is a
    ``ResolveRequest``), for browser delivery. No fetch, no database."""
    exchange = _Exchange(route="resolve")
    try:
        raw = await _read_body(request, RESOLVE_MAX_BODY)
        body = _parse(ResolveRequest, raw)
        layers = body.description.get("layers")
        if isinstance(layers, list) and len(layers) > MAX_LAYERS:
            raise HTTPException(400, "The description lists too many layers")
        try:
            description = _IndexedDescription.model_validate(body.description)
        except ValueError:
            raise HTTPException(400, "The description cannot be read") from None
        exchange.kind = description.kind
        resources: list[LayerResource] = []
        for index, data in enumerate(body.resources):
            try:
                resource = parse_resource(description.kind, data)
            except ValueError:
                raise HTTPException(400, f"Resource {index} cannot be read") from None
            names = _names(resource)
            # A map request names them all, so they must fit in one.
            if sum(map(len, names)) + max(len(names) - 1, 0) > URL_MAX_CHARS:
                raise HTTPException(
                    400, f"Resource {index} names more than a map request holds"
                )
            resources.append(resource)
        results = await asyncio.to_thread(
            lambda: [_resolved(description, resource) for resource in resources]
        )
        exchange.outcome = "ok"
        return _answer(exchange, ResolveResult(results=results))
    except HTTPException as error:
        exchange.status = error.status_code
        raise
    except RequestValidationError:
        exchange.status = 422
        raise
    finally:
        exchange.record()


# --- layer access and the tile and legend proxies ------------------------------------

# The kinds whose layers the gateway draws as tiles: images, and vector
# tiles (a template's or a PMTiles file's). A WFS layer is a copy in GOAT, and
# a COG is read by geoapi's raster routes, not through here.
_IMAGE_KINDS = frozenset({"wms", "wmts", "xyz"})
_VECTOR_KINDS = frozenset({"vector_tiles", "ogcapi_tiles"})
_TILE_KINDS = _IMAGE_KINDS | _VECTOR_KINDS
# What a vector tile is answered as, whichever vector tile type the service
# named.
MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"
MAX_ZOOM = 24
# Tiles and legends: the browser may keep them a while; nothing shared does.
PROXY_CACHE_CONTROL = "private, max-age=300"
NOT_ANSWERED = "The service did not answer"
# A refused sign-in on a tile or legend counts toward a run of failures, as a
# server error does (never as needs_sign_in: plenty of tile servers refuse a
# single tile); any other refusal (a tile outside the service's coverage, a
# bad request) is about that one tile.
_SIGN_IN_REFUSED = frozenset({401, 403})


# The signing keys of the last CONNECTION_SECRETS_KEY seen: every signed path
# signs or checks with them, and deriving them runs HKDF per key. Keyed by the
# setting's raw string, so a changed setting derives its own; two requests that
# derive at the same moment store equal keys.
_signing_keys: tuple[str, list[bytes]] | None = None


def _keys() -> list[bytes]:
    global _signing_keys
    raw = settings.CONNECTION_SECRETS_KEY.get_secret_value()
    cached = _signing_keys
    if cached is not None and cached[0] == raw:
        return cached[1]
    keys = signing_keys(parse_keys(raw))
    _signing_keys = (raw, keys)
    return keys


def _not_answered(status: int, retry_after: str | None = None) -> HTTPException:
    headers = {"Retry-After": retry_after} if retry_after else None
    return HTTPException(status, NOT_ANSWERED, headers=headers)


def _served(layer: LayerConnection | None) -> LayerConnection:
    """The layer when the gateway serves it: linked, neither it nor its
    connection deleted, delivered through GOAT, of a kind drawn as tiles;
    else 404."""
    if (
        layer is None
        or layer.deleted
        or layer.connection.deleted
        or layer.connection.delivery != "server"
        or layer.connection.kind not in _TILE_KINDS
    ):
        raise HTTPException(404, "Layer not found")
    return layer


async def _organization_reader(layer: LayerConnection, user_id: UUID | None) -> bool:
    """Step one of the access rule: a user who belongs to the organization
    that owns the connection and may read the layer (``customer.can``,
    asked every time: neither the read authz verdict cache nor
    ``ENFORCE_READ_AUTHZ`` applies). A connection or a user without an
    organization never matches."""
    organization_id = layer.connection.organization_id
    if user_id is None or organization_id is None:
        return False
    if await connection_store.user_organization(user_id) != organization_id:
        return False
    return await connection_store.can_layer(layer.layer_id, user_id, "read")


async def _may_draw(layer: LayerConnection, user_id: UUID | None) -> bool:
    """Whether the caller may draw the layer through its connection: a
    reader of the organization that owns the connection, or anyone when the
    layer is in a published project and the connection may be shown
    there."""
    if await _organization_reader(layer, user_id):
        return True
    connection = layer.connection
    return connection.allow_public and await connection_store.in_published_project(
        layer.layer_id
    )


def _name_connection(exchange: _Exchange, connection: ConnectionRecord) -> None:
    """What the request's metrics record names of the connection, and whom
    an answer about the connection alone (a preview) is charged to: its
    organization, with no layer."""
    exchange.connection_id = connection.id
    exchange.organization = str(connection.organization_id or "none")
    exchange.kind = connection.kind
    exchange.charge_to(connection.organization_id)


def _name_in(exchange: _Exchange, layer: LayerConnection) -> None:
    """What the request's metrics record names of the layer, and whom an
    answer about the layer is charged to: the layer and its owner's
    organization, as a collection's."""
    _name_connection(exchange, layer.connection)
    exchange.layer_id = layer.layer_id
    exchange.charge_to(layer.owner_organization_id, layer.owner_id, layer.layer_id)


async def _description(
    connection: ConnectionRecord, exchange: _Exchange
) -> ServiceDescription:
    """The connection's description from the cache, or a neutral 502: the
    cache raises how reading the service failed (``ServiceRefused``), and
    nothing of it (its text may name the address) reaches the answer or the
    log."""
    cache = gateway_state.description_cache
    if cache is None:
        raise HTTPException(503, "The gateway is not ready")
    try:
        return await cache.get(connection)
    except Exception as error:  # noqa: BLE001 - never echo upstream content
        logger.warning(
            "gateway.description_failed connection=%s error=%s",
            connection.id,
            type(error).__name__,
        )
        exchange.outcome = "upstream_error"
        raise _not_answered(502) from None


def _offers_style(
    description: ServiceDescription, resource: LayerResource, style: str
) -> bool:
    """Whether the chosen service style may be drawn: the resource names one
    service layer of a kind with styles, and that layer offers it. A layer
    the description no longer lists passes; its map request is None."""
    if isinstance(resource, WmsResource) and len(resource.layers) == 1:
        name = resource.layers[0]
    elif isinstance(resource, WmtsResource):
        name = resource.layer
    else:
        return False
    layer = description.layer(name)
    return layer is None or any(offered.name == style for offered in layer.styles)


def _is_pmtiles(description: ServiceDescription) -> bool:
    """Whether the description is of a PMTiles file: its tiles are read by
    range (``remote_pmtiles``), with no template."""
    return bool(description.tile_format == "pmtiles")


def _pmtiles_request(
    description: ServiceDescription,
    resource: LayerResource,
    connection: ConnectionRecord,
) -> MapRequest | None:
    """What stands for a map request of a PMTiles file: the file's address
    (never answered), no legends, no tile size; None when the file no longer
    lists the source layer or refuses it."""
    if not isinstance(resource, VectorTileResource):
        return None
    layer = description.layer(resource.source_layer)
    if layer is None or layer.refusal is not None:
        return None
    return MapRequest(template=connection.url)


def _map_request(
    layer: LayerConnection, description: ServiceDescription, style: str
) -> MapRequest | None:
    if _is_pmtiles(description):
        # A vector tile layer takes no service style.
        if style:
            return None
        return _pmtiles_request(description, layer.resource, layer.connection)
    try:
        return map_request_for(layer, description, style=style)
    except ValueError:
        # A style for a resource that takes none.
        return None


def _signed_paths(
    keys: list[bytes], layer: LayerConnection, style: str, request: MapRequest
) -> LayerAccessRead:
    """The signed paths of the layer in the style, with the size of the images
    the tile path answers with: the tile route builds the same request."""
    layer_id = layer.layer_id
    version = layer.connection.version
    exp = _epoch() + URL_TTL_SECONDS
    subject = f"{layer_id}|{version}|{style}"
    style_param = f"&style={quote(style, safe='')}" if style else ""

    def query(route: Route) -> str:
        sig = sign(keys[0], route, subject, exp)
        return f"v={version}{style_param}&exp={exp}&sig={sig}"

    legend_query = query("layer-legend")
    return LayerAccessRead(
        tiles=f"/layers/{layer_id}/proxy/tiles/{{z}}/{{x}}/{{y}}?{query('layer-tile')}",
        legends=[
            f"/layers/{layer_id}/proxy/legend/{n}?{legend_query}"
            for n in range(len(request.legend_urls))
        ],
        expires_at=exp,
        tile_size=request.tile_size,
    )


@router.get(
    "/layers/{layer_id}/access",
    response_model=LayerAccessRead,
    summary="Signed tile and legend paths of a server delivered layer",
)
async def layer_access(
    request: Request,
    layer_id: str,
    style: str = "",
    user_id: UUID | None = Depends(get_optional_user_id),
) -> JSONResponse:
    """Decides whether the caller may draw the layer (``style``: the service
    style the project layer chose, "" for the service's default) and
    answers the paths its tiles and legends load from. 403
    ``not_shared_for_public_use``, 400 ``unknown_style``, 404
    ``no_longer_offered`` when the service stopped offering the layer."""
    exchange = _Exchange(route="access")
    try:
        keys = _keys()
        if not keys or gateway_state.description_cache is None:
            raise HTTPException(503, "The gateway is not ready")
        # Fresh: the paths are signed with the version of the row as it is now.
        layer = _served(await connection_store.layer(layer_id, fresh=True))
        _name_in(exchange, layer)
        if not await _may_draw(layer, user_id):
            raise HTTPException(403, "not_shared_for_public_use")
        description = await _description(layer.connection, exchange)
        if style and not _offers_style(description, layer.resource, style):
            raise HTTPException(400, "unknown_style")
        upstream = _map_request(layer, description, style)
        exchange.outcome = "ok"
        if upstream is None:
            await connection_store.record_layer_state(
                layer.layer_id, "no_longer_offered"
            )
            raise HTTPException(404, "no_longer_offered")
        await connection_store.record_layer_state(layer.layer_id, "ok")
        paths = _signed_paths(keys, layer, style, upstream)
        response = JSONResponse(
            paths.model_dump(), headers={"Cache-Control": "no-store"}
        )
        exchange.status = 200
        exchange.bytes_sent = len(response.body)
        _meter(exchange, request)
        return response
    except HTTPException as error:
        exchange.status = error.status_code
        raise
    except asyncio.CancelledError:
        exchange.status = 504
        exchange.outcome = "timeout"
        raise
    finally:
        exchange.record()


def _verified(
    layer_id: str, route: Route, v: str, style: str, exp: str, sig: str
) -> tuple[str, int]:
    """The layer id and version a signed path names; 403 unless the
    signature holds. No database access."""
    try:
        key = normalize_layer_id(layer_id)
        version, expiry = int(v), int(exp)
    except (InvalidLayerIdError, ValueError):
        raise HTTPException(403, "The link is not valid") from None
    if not verify(_keys(), route, f"{key}|{version}|{style}", expiry, sig, _epoch()):
        raise HTTPException(403, "The link is not valid")
    return key, version


async def _signed_layer(key: str, version: int, exchange: _Exchange) -> LayerConnection:
    """The layer a verified path names. A version newer than the row this
    pod holds reads the row again, so a newer signature never meets an older
    address; an older one is served from the newest row."""
    layer = await connection_store.layer(key)
    if layer is not None and version > layer.connection.version:
        layer = await connection_store.layer(key, fresh=True)
    layer = _served(layer)
    _name_in(exchange, layer)
    return layer


async def _upstream_request(
    layer: LayerConnection, style: str, exchange: _Exchange
) -> MapRequest:
    """The map request of the layer and style, built from the description
    the connection's version has now; 404 ``no_longer_offered`` without one.
    The signature already proves the access route accepted the style."""
    description = await _description(layer.connection, exchange)
    request = _map_request(layer, description, style)
    if request is None:
        raise HTTPException(404, "no_longer_offered")
    return request


def _check_tile(z: int, x: int, y: int) -> None:
    """400 for a tile outside the Web Mercator grid up to ``MAX_ZOOM``."""
    if not 0 <= z <= MAX_ZOOM or not (0 <= x < 2**z and 0 <= y < 2**z):
        raise HTTPException(400, "No such tile")


def _on_connection_host(url: str, connection: ConnectionRecord) -> bool:
    """Whether a built URL is absolute http(s) on the connection's own host,
    compared as the URL will be sent: a second check behind the adapters'."""
    try:
        split = urlsplit(url)
        host = split.hostname
    except ValueError:
        return False
    return (
        split.scheme in ("http", "https")
        and host is not None
        and host == service_host(connection.url)
    )


def _says_about_connection(error: UpstreamError) -> bool:
    """Whether a failed request counts for the connection's status: no
    answer (a network failure, a timeout, a refused address), a refused
    sign-in or a server error, each as a failure toward ``failed``. A local
    capacity refusal and an answer about the one tile do not."""
    status = error.upstream_status
    return (
        error.network
        or status in _SIGN_IN_REFUSED
        or (status is not None and status >= 500)
    )


async def _get(
    client: UpstreamClient, url: str, connection: ConnectionRecord, limits: Limits
) -> UpstreamResponse:
    try:
        return await client.get(
            url, auth=connection.auth, limits=limits, connection_id=connection.id
        )
    except UpstreamError as error:
        if not error.retryable:
            raise
    # The service closed a kept-alive connection before answering: once more.
    return await client.get(
        url, auth=connection.auth, limits=limits, connection_id=connection.id
    )


def _tile_limits(connection: ConnectionRecord) -> Limits:
    """What a tile of the connection may be: a vector tile for the vector
    tile kinds, an image for every other."""
    return VECTOR_TILE_LIMITS if connection.kind in _VECTOR_KINDS else TILE_LIMITS


async def _report_failure(
    connection: ConnectionRecord, error: UpstreamError, exchange: _Exchange
) -> None:
    """Names how an upstream request failed, and reports it to the
    connection's status when it says something about the connection."""
    exchange.outcome = error.outcome
    if _says_about_connection(error):
        await connection_store.report(
            connection.id,
            outcome=error.outcome,
            upstream_status=error.upstream_status,
        )


async def _forward(
    connection: ConnectionRecord, url: str, limits: Limits, exchange: _Exchange
) -> Response:
    """The upstream tile or legend at ``url``, with the connection's
    sign-in, as the answer; a neutral error otherwise. With
    ``VECTOR_TILE_LIMITS`` a vector tile, answered as ``MVT_MEDIA_TYPE``,
    else an image. What the service answered goes to the connection's
    status when it says something about the connection."""
    if not _on_connection_host(url, connection):
        raise HTTPException(403, "The request was refused")
    client = gateway_state.upstream_client
    if client is None:
        raise HTTPException(503, "The gateway is not ready")
    try:
        response = await _get(client, url, connection, limits)
    except UpstreamError as error:
        await _report_failure(connection, error, exchange)
        raise _not_answered(error.status, error.retry_after) from None
    except Exception as error:  # noqa: BLE001 - never echo upstream content
        logger.warning(
            "gateway.proxy_failed connection=%s layer=%s error=%s",
            connection.id,
            exchange.layer_id,
            type(error).__name__,
        )
        exchange.outcome = "upstream_error"
        raise _not_answered(502) from None
    exchange.add_seconds(response.seconds)
    media_type = response.content_type
    headers = {
        "Cache-Control": PROXY_CACHE_CONTROL,
        "X-Content-Type-Options": "nosniff",
    }
    if limits is VECTOR_TILE_LIMITS:
        # The client's limits allow the vector tile types only.
        taken = media_type in VECTOR_TILE_LIMITS.content_types
        if response.body[: len(GZIP_MAGIC)] == GZIP_MAGIC:
            # The client decoded the coding the service named; a body still
            # gzip is a tile stored so and sent without its coding.
            headers["Content-Encoding"] = "gzip"
        media_type = MVT_MEDIA_TYPE
    else:
        # The client's limits allow single image types only.
        taken = media_type.startswith("image/") and "svg" not in media_type
    if not taken:
        # Never echo anything else from the gateway's origin.
        exchange.outcome = "upstream_error"
        raise _not_answered(502)
    await connection_store.report(
        connection.id, outcome="ok", upstream_status=response.status
    )
    exchange.outcome = "ok"
    exchange.status = 200
    exchange.bytes_sent = len(response.body)
    return Response(content=response.body, media_type=media_type, headers=headers)


# Tile codings a browser names in Accept-Encoding when it decodes them
# (Chromium and Firefox name both on https, Safari no zstd); gzip every
# browser decodes.
_NEGOTIATED_CODINGS = frozenset({"br", "zstd"})


def _accepts_coding(request: Request, coding: str) -> bool:
    """Whether the request's ``Accept-Encoding`` names the coding with a
    weight above 0."""
    for part in request.headers.get("accept-encoding", "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() != coding:
            continue
        weight = params.strip().lower().removeprefix("q=").strip()
        try:
            return not params or float(weight) > 0
        except ValueError:
            return False
    return False


async def _pmtiles_tile(
    connection: ConnectionRecord,
    z: int,
    x: int,
    y: int,
    request: Request,
    exchange: _Exchange,
) -> Response:
    """Tile z/x/y of the connection's PMTiles file, read by range: its bytes
    as stored with their ``Content-Encoding``, 204 for a tile the file does
    not hold. Brotli and zstd tiles go only to a browser that names the
    coding (406 otherwise): nothing here decodes them. A neutral error for a
    failed read or a file that cannot be served; what the service answered
    goes to the connection's status as a tile's does."""
    if not _on_connection_host(connection.url, connection):
        raise HTTPException(403, "The request was refused")
    if gateway_state.upstream_client is None:
        raise HTTPException(503, "The gateway is not ready")
    reader = remote_pmtiles(connection, connection.url)
    started = time.monotonic()
    try:
        found = await reader.tile(z, x, y)
    except UpstreamError as error:
        exchange.add_seconds(time.monotonic() - started)
        await _report_failure(connection, error, exchange)
        raise _not_answered(error.status, error.retry_after) from None
    except Exception as error:  # noqa: BLE001 - never echo upstream content
        # A refusal's text is fixed and names no address.
        detail = str(error) if isinstance(error, PMTilesRefused) else ""
        logger.warning(
            "gateway.pmtiles_failed connection=%s layer=%s error=%s %s",
            connection.id,
            exchange.layer_id,
            type(error).__name__,
            detail,
        )
        exchange.outcome = "upstream_error"
        raise _not_answered(502) from None
    exchange.add_seconds(time.monotonic() - started)
    await connection_store.report(connection.id, outcome="ok", upstream_status=None)
    exchange.outcome = "ok"
    headers = {
        "Cache-Control": PROXY_CACHE_CONTROL,
        "X-Content-Type-Options": "nosniff",
    }
    if found is None:
        exchange.status = 204
        return Response(status_code=204, headers=headers)
    data, encoding = found
    if encoding in _NEGOTIATED_CODINGS:
        headers["Vary"] = "Accept-Encoding"
        if not _accepts_coding(request, encoding):
            exchange.outcome = "refused"
            raise HTTPException(
                406,
                "The tiles are compressed in a way this browser does not read",
                headers={"Vary": "Accept-Encoding"},
            )
    if encoding is not None:
        headers["Content-Encoding"] = encoding
    exchange.status = 200
    exchange.bytes_sent = len(data)
    return Response(content=data, media_type=MVT_MEDIA_TYPE, headers=headers)


def _meter(exchange: _Exchange, request: Request) -> None:
    """Counts a delivered answer of a GET route for credits, to whom the
    route named (``_name_in``, ``_name_connection``), as the middleware
    counts a collection's GETs; ``record_connections`` does nothing with
    billing off. Only an answer of 200 counts: an error or a timeout of the
    service counts nothing. Anonymous as the middleware tells it: no token
    on the request."""
    if exchange.status != 200 or exchange.charge_organization is None:
        return
    credit_metering.record_connections(
        str(exchange.charge_organization),
        str(exchange.charge_owner) if exchange.charge_owner else None,
        exchange.charge_layer,
        exchange.bytes_sent,
        anonymous="authorization" not in request.headers,
    )


async def _proxied(
    exchange: _Exchange, request: Request, serve: Callable[[], Awaitable[Response]]
) -> Response:
    """Runs one proxy request, records its metrics once and counts what it
    delivered for credits."""
    try:
        response = await serve()
    except HTTPException as error:
        exchange.status = error.status_code
        raise
    except asyncio.CancelledError:
        exchange.status = 504
        exchange.outcome = "timeout"
        raise
    finally:
        exchange.record()
    _meter(exchange, request)
    return response


@router.get(
    "/layers/{layer_id}/proxy/tiles/{z}/{x}/{y}",
    summary="A tile of a server delivered layer",
    response_class=Response,
)
async def layer_tile(
    request: Request,
    layer_id: str,
    z: int,
    x: int,
    y: int,
    v: str = "",
    style: str = "",
    exp: str = "",
    sig: str = "",
) -> Response:
    """Tile z/x/y of the layer, from a path the access route signed: an
    image, or a vector tile (a PMTiles file's read by range)."""
    exchange = _Exchange(route="tile")

    async def serve() -> Response:
        key, version = _verified(layer_id, "layer-tile", v, style, exp, sig)
        exchange.layer_id = key
        _check_tile(z, x, y)
        layer = await _signed_layer(key, version, exchange)
        description = await _description(layer.connection, exchange)
        upstream = _map_request(layer, description, style)
        if upstream is None:
            raise HTTPException(404, "no_longer_offered")
        if _is_pmtiles(description):
            return await _pmtiles_tile(layer.connection, z, x, y, request, exchange)
        url = fill_template(upstream.template, z, x, y)
        return await _forward(
            layer.connection, url, _tile_limits(layer.connection), exchange
        )

    return await _proxied(exchange, request, serve)


@router.get(
    "/layers/{layer_id}/proxy/legend/{n}",
    summary="A legend of a server delivered layer",
    response_class=Response,
)
async def layer_legend(
    request: Request,
    layer_id: str,
    n: int,
    v: str = "",
    style: str = "",
    exp: str = "",
    sig: str = "",
) -> Response:
    """The ``n``-th legend of the layer and style, from a path the access
    route signed."""
    exchange = _Exchange(route="legend")

    async def serve() -> Response:
        key, version = _verified(layer_id, "layer-legend", v, style, exp, sig)
        exchange.layer_id = key
        layer = await _signed_layer(key, version, exchange)
        upstream = await _upstream_request(layer, style, exchange)
        if not 0 <= n < len(upstream.legend_urls):
            raise HTTPException(404, "Legend not found")
        return await _forward(
            layer.connection, upstream.legend_urls[n], LEGEND_LIMITS, exchange
        )

    return await _proxied(exchange, request, serve)


# --- connection preview ---------------------------------------------------------------

# (connection id, version, layer names, style names) -> the description the
# request was built from (weakly, so the memo never keeps one alive past the
# description cache) and the request. Least recently used first.
_preview_requests: OrderedDict[
    tuple[UUID, int, tuple[str, ...], tuple[str, ...]],
    tuple["weakref.ref[ServiceDescription]", MapRequest | None],
] = OrderedDict()
MAX_PREVIEW_REQUESTS = 1000


def _split(value: str) -> list[str]:
    """The names a comma separated query value lists; none for ""."""
    return value.split(",") if value else []


def _previewed(connection: ConnectionRecord | None) -> ConnectionRecord:
    """The connection when the gateway previews its layers: live, delivered
    through GOAT, of a kind drawn as tiles; else 404."""
    if (
        connection is None
        or connection.deleted
        or connection.delivery != "server"
        or connection.kind not in _TILE_KINDS
    ):
        raise HTTPException(404, "Connection not found")
    return connection


def _entry_previewed(connection: ConnectionRecord | None) -> ConnectionRecord:
    """The OGC services entry when the gateway serves legends of its
    services: live and delivered through GOAT; else 404."""
    if (
        connection is None
        or connection.deleted
        or connection.delivery != "server"
        or connection.kind != "ogc"
    ):
        raise HTTPException(404, "Connection not found")
    return connection


def _picked(
    description: ServiceDescription, names: Sequence[str]
) -> ServiceDescription:
    """The description listing only the first layer of each of the names,
    its lookups through an index: the adapters look up every name a
    resource lists, and ``ServiceDescription.layer`` scans every layer each
    time."""
    wanted = set(names)
    first: dict[str, ServiceLayer] = {}
    for layer in description.layers:
        if layer.name in wanted:
            first.setdefault(layer.name, layer)
    return _IndexedDescription.model_construct(
        _fields_set=description.model_fields_set,
        **{**dict(description), "layers": list(first.values())},
    )


def _styles_of(resource: LayerResource) -> list[str]:
    """The style each layer of the resource is drawn in."""
    if isinstance(resource, WmsResource):
        return list(resource.styles)
    if isinstance(resource, WmtsResource):
        return [resource.style or ""]
    return []


def _with_styles(resource: LayerResource, styles: Sequence[str]) -> LayerResource:
    """The resource drawn in these styles, one per layer it names."""
    if isinstance(resource, WmsResource):
        return resource.model_copy(update={"styles": list(styles)})
    if isinstance(resource, WmtsResource):
        return resource.model_copy(update={"style": styles[0]})
    raise ValueError("this resource takes no style")


def _preview_resource(
    description: ServiceDescription, names: Sequence[str], styles: Sequence[str]
) -> LayerResource:
    """``default_resource`` of the named layers, each drawn in its given
    style ("" for its default; no styles at all, every default). A tile
    template is the layer itself: its resource names nothing and takes no
    style. ``ValueError`` for what the kind cannot draw: a WMS names one
    layer at least, a WMTS exactly one, and the styles go one per layer."""
    resource = adapter_for(description.kind).default_resource(description, names)
    if isinstance(resource, WmtsResource) and len(names) != 1:
        raise ValueError("a WMTS resource names one layer")
    if not styles:
        return resource
    defaults = _styles_of(resource)
    if len(styles) != len(defaults):
        raise ValueError("one style per layer")
    return _with_styles(
        resource,
        [given or default for given, default in zip(styles, defaults, strict=True)],
    )


def _unknown_style(
    description: ServiceDescription, names: Sequence[str], styles: Sequence[str]
) -> bool:
    """Whether a given style is one its layer does not offer. A layer the
    description no longer lists passes; its map request is None."""
    for name, style in zip(names, styles, strict=False):
        layer = description.layer(name)
        if style and layer is not None and all(s.name != style for s in layer.styles):
            return True
    return False


def _server_request(
    description: ServiceDescription,
    resource: LayerResource,
    connection: ConnectionRecord,
) -> MapRequest | None:
    """What the gateway requests upstream for the resource: only what the
    adapter builds for it on the connection's own host; None when the
    description does not offer it. For a PMTiles file the file itself."""
    if _is_pmtiles(description):
        return _pmtiles_request(description, resource, connection)
    return resolve(
        description,
        resource,
        delivery="server",
        connection_host=service_host(connection.url),
    )


def _preview_legend_paths(
    description: ServiceDescription,
    names: Sequence[str],
    resource: LayerResource,
    request: MapRequest,
    path: Callable[[str, int], str],
) -> list[str]:
    """A legend path per named layer that has styles and a legend in the
    request, for the index of the style the layer is drawn in. A WMS layer
    always has one (a GetLegendGraphic request stands in for a legend the
    service does not list); a WMTS legend on another host is dropped."""
    paths: list[str] = []
    styles = _styles_of(resource)
    for index, (name, style) in enumerate(zip(names, styles, strict=False)):
        layer = description.layer(name)
        if layer is None or index >= len(request.legend_urls):
            continue
        n = next(
            (n for n, offered in enumerate(layer.styles) if offered.name == style), None
        )
        if n is not None:
            paths.append(path(name, n))
    return paths


def _preview_request(
    connection: ConnectionRecord,
    description: ServiceDescription,
    names: list[str],
    styles: list[str],
) -> MapRequest | None:
    """The tile request of a signed preview, built as the access route built
    it; None when the description no longer offers it. Memoised per
    connection, version, names and styles; a new description at the same
    version builds it again."""
    key = (connection.id, connection.version, tuple(names), tuple(styles))
    held = _preview_requests.get(key)
    if held is not None and held[0]() is description:
        _preview_requests.move_to_end(key)
        return held[1]
    picked = _picked(description, names)
    try:
        resource = _preview_resource(picked, names, styles)
    except ValueError:
        request = None
    else:
        request = _server_request(picked, resource, connection)
    _preview_requests[key] = (weakref.ref(description), request)
    _preview_requests.move_to_end(key)
    while len(_preview_requests) > MAX_PREVIEW_REQUESTS:
        _preview_requests.popitem(last=False)
    return request


@router.get(
    "/connections/{connection_id}/access",
    response_model=LayerAccessRead,
    summary="Signed preview paths of service layers of a connection",
)
async def connection_access(
    request: Request,
    connection_id: UUID,
    layers: str = "",
    styles: str = "",
    user_id: UUID = Depends(get_user_id),
) -> JSONResponse:
    """The paths that preview service layers of a server delivered
    connection before any layer of GOAT draws them, for a reader of the
    connection. ``layers``: the comma separated names of the service layers,
    drawn in one map request; ``styles``: one service style per layer, ""
    for its default, or none at all for every default. 400 for names or
    styles the kind cannot draw together, ``unknown_style``; 404
    ``no_longer_offered`` when the service does not offer them. WFS and COG
    connections have no preview here."""
    exchange = _Exchange(route="access")
    try:
        keys = _keys()
        if not keys or gateway_state.description_cache is None:
            raise HTTPException(503, "The gateway is not ready")
        # Fresh: the paths are signed with the version of the row as it is now.
        connection = await connection_store.connection(connection_id, fresh=True)
        if connection is None or connection.deleted:
            raise HTTPException(404, "Connection not found")
        # The metrics record names a refused preview's connection too: it
        # stays on the server.
        _name_connection(exchange, connection)
        # Read first, so someone who may not use the connection learns
        # nothing about it, not even its kind.
        if not await connection_store.can(connection.id, user_id, "read"):
            raise HTTPException(403, "Not allowed to use this connection")
        connection = _previewed(connection)
        if len(layers) > URL_MAX_CHARS or len(styles) > URL_MAX_CHARS:
            raise HTTPException(400, "The layers name more than a map request holds")
        names, chosen = _split(layers), _split(styles)
        description = await _description(connection, exchange)
        picked = _picked(description, names)
        try:
            resource = _preview_resource(picked, names, chosen)
        except ValueError:
            raise HTTPException(
                400, "These layers and styles cannot be drawn together"
            ) from None
        if _unknown_style(picked, names, chosen):
            raise HTTPException(400, "unknown_style")
        upstream = _server_request(picked, resource, connection)
        exchange.outcome = "ok"
        if upstream is None:
            raise HTTPException(404, "no_longer_offered")
        version = connection.version
        exp = _epoch() + URL_TTL_SECONDS
        subject = preview_subject(connection.id, version, names, chosen)
        sig = sign(keys[0], "connection-preview", subject, exp)
        query = (
            f"layers={quote(','.join(names), safe='')}"
            f"&styles={quote(','.join(chosen), safe='')}"
            f"&v={version}&exp={exp}&sig={sig}"
        )
        legend = _preview_legends(keys, connection.id, exp)
        paths = LayerAccessRead(
            tiles=f"/connections/{connection.id}/preview/tiles/{{z}}/{{x}}/{{y}}?{query}",
            legends=_preview_legend_paths(picked, names, resource, upstream, legend),
            expires_at=exp,
            tile_size=upstream.tile_size,
        )
        response = JSONResponse(
            paths.model_dump(), headers={"Cache-Control": "no-store"}
        )
        exchange.status = 200
        exchange.bytes_sent = len(response.body)
        _meter(exchange, request)
        return response
    except HTTPException as error:
        exchange.status = error.status_code
        raise
    except asyncio.CancelledError:
        exchange.status = 504
        exchange.outcome = "timeout"
        raise
    finally:
        exchange.record()


def _verified_preview(
    connection_id: str, v: str, layers: str, styles: str, exp: str, sig: str
) -> tuple[UUID, int]:
    """The connection id and version a signed preview path names; 403
    unless the signature holds. No database access."""
    try:
        key = UUID(connection_id)
        version, expiry = int(v), int(exp)
    except ValueError:
        raise HTTPException(403, "The link is not valid") from None
    subject = preview_subject(key, version, _split(layers), _split(styles))
    if not verify(_keys(), "connection-preview", subject, expiry, sig, _epoch()):
        raise HTTPException(403, "The link is not valid")
    return key, version


def _verified_legend(
    connection_id: str, layer: str, n: int, exp: str, sig: str, offer: str = ""
) -> UUID:
    """The connection id a signed legend path names; 403 unless the
    signature holds: a ``connection-legend``, or with ``offer`` a
    ``connection-offer-legend`` of that service of the entry. No database
    access."""
    try:
        key = UUID(connection_id)
        expiry = int(exp)
    except ValueError:
        raise HTTPException(403, "The link is not valid") from None
    route: Route = "connection-legend"
    subject = f"{key}|{layer}|legend|{n}"
    if offer:
        if offer not in _OFFER_KINDS:
            raise HTTPException(403, "The link is not valid")
        route = "connection-offer-legend"
        subject = offer_legend_subject(key, offer, layer, n)
    if not verify(_keys(), route, subject, expiry, sig, _epoch()):
        raise HTTPException(403, "The link is not valid")
    return key


async def _signed_connection(
    key: UUID, version: int, exchange: _Exchange
) -> ConnectionRecord:
    """The connection a verified preview path names. A version newer than
    the row this pod holds reads the row again, so a newer signature never
    meets an older address; an older one is served from the newest row."""
    connection = await connection_store.connection(key)
    if connection is not None and version > connection.version:
        connection = await connection_store.connection(key, fresh=True)
    connection = _previewed(connection)
    _name_connection(exchange, connection)
    return connection


@router.get(
    "/connections/{connection_id}/preview/tiles/{z}/{x}/{y}",
    summary="A preview tile of service layers of a connection",
    response_class=Response,
)
async def connection_preview_tile(
    request: Request,
    connection_id: str,
    z: int,
    x: int,
    y: int,
    layers: str = "",
    styles: str = "",
    v: str = "",
    exp: str = "",
    sig: str = "",
) -> Response:
    """Tile z/x/y of the layers and styles, from a path the connection
    access route signed. The tile matrix set and its zoom prefix come from
    the description, never from the request."""
    exchange = _Exchange(route="preview")

    async def serve() -> Response:
        key, version = _verified_preview(connection_id, v, layers, styles, exp, sig)
        exchange.connection_id = key
        _check_tile(z, x, y)
        connection = await _signed_connection(key, version, exchange)
        description = await _description(connection, exchange)
        upstream = _preview_request(
            connection, description, _split(layers), _split(styles)
        )
        if upstream is None:
            raise HTTPException(404, "no_longer_offered")
        if _is_pmtiles(description):
            return await _pmtiles_tile(connection, z, x, y, request, exchange)
        url = fill_template(upstream.template, z, x, y)
        return await _forward(connection, url, _tile_limits(connection), exchange)

    return await _proxied(exchange, request, serve)


@router.get(
    # A layer name may hold "/": it arrives percent-encoded and decoded.
    "/connections/{connection_id}/preview/legend/{layer:path}/{n}",
    summary="The legend of a style of a service layer of a connection",
    response_class=Response,
)
async def connection_preview_legend(
    request: Request,
    connection_id: str,
    layer: str,
    n: int,
    exp: str = "",
    sig: str = "",
    offer: str = "",
) -> Response:
    """The legend of the service layer's ``n``-th style, from a path the
    inspect or the connection access route signed: the first legend of the
    service's default resource for the layer, drawn in that style. With
    ``offer``, a layer of that service of an OGC services entry, from the
    entry's description and with the entry's sign-in."""
    exchange = _Exchange(route="preview")

    async def serve() -> Response:
        key = _verified_legend(connection_id, layer, n, exp, sig, offer)
        exchange.connection_id = key
        found = await connection_store.connection(key)
        if offer:
            connection = _entry_previewed(found)
            _name_connection(exchange, connection)
            entry = await _description(connection, exchange)
            part = entry.parts.get(offer)
            if part is None or part.kind not in _IMAGE_KINDS:
                raise HTTPException(404, "Legend not found")
            # The service's own address: the requests are built on it, and
            # the entry's sign-in signs only the entry's host.
            connection = replace(connection, url=part.address, kind=part.kind)
            whole = part
        else:
            connection = _previewed(found)
            _name_connection(exchange, connection)
            whole = await _description(connection, exchange)
        description = _picked(whole, [layer])
        offered = description.layer(layer)
        if (
            offered is None
            or offered.refusal is not None
            or not 0 <= n < len(offered.styles)
        ):
            raise HTTPException(404, "Legend not found")
        resource = _with_styles(
            adapter_for(description.kind).default_resource(description, [layer]),
            [offered.styles[n].name],
        )
        upstream = _server_request(description, resource, connection)
        if upstream is None:
            raise HTTPException(404, "no_longer_offered")
        if not upstream.legend_urls:
            raise HTTPException(404, "Legend not found")
        return await _forward(
            connection, upstream.legend_urls[0], LEGEND_LIMITS, exchange
        )

    return await _proxied(exchange, request, serve)


# --- layer bounds ---------------------------------------------------------------------


# How long a layer whose description gives no usable box is answered so
# without reading the description again, per connection version.
BOXLESS_SECONDS = 300
_MAX_BOXLESS = 10_000
# (layer id, connection version) -> when its description gave no box.
_boxless: dict[tuple[str, int], float] = {}
# A COG's header is read from the first bytes of the file, where a cloud
# optimised layout keeps it. Any content type: files arrive as image/tiff,
# octet-stream or untyped, and only the GeoTIFF driver opens the bytes.
COG_HEADER_BYTES = 2**20
COG_HEADER_LIMITS = Limits(COG_HEADER_BYTES, 20, ())
# The whole fetch of a header, at most: the limits time each read, so a
# host that drips a byte now and then would otherwise hold the caller's
# slot and the connection's for as long as it likes.
COG_HEADER_SECONDS = 30.0


def _known_boxless(key: tuple[str, int]) -> bool:
    found = _boxless.get(key)
    if found is None:
        return False
    if _clock() - found >= BOXLESS_SECONDS:
        del _boxless[key]
        return False
    return True


def _remember_boxless(key: tuple[str, int]) -> None:
    _boxless.pop(key, None)
    if len(_boxless) >= _MAX_BOXLESS:
        _boxless.pop(next(iter(_boxless)))
    _boxless[key] = _clock()


def _wgs84_box(
    box: tuple[float, float, float, float],
) -> tuple[float, float, float, float] | None:
    """The box clamped to WGS84; None when it is not finite, has no area
    (inverted, a point or a line), or lies wholly outside. A box stored as a
    layer's extent is never overwritten, so a broken capabilities document
    must not set one."""
    west, south, east, north = box
    if not all(math.isfinite(value) for value in box):
        return None
    # Clamping one side each keeps an inverted box inverted.
    west, south = max(west, -180.0), max(south, -90.0)
    east, north = min(east, 180.0), min(north, 90.0)
    if west >= east or south >= north:
        return None
    return (west, south, east, north)


def _resource_bbox(
    description: ServiceDescription, resource: LayerResource
) -> tuple[float, float, float, float] | None:
    """The union of the usable boxes of the service layers the resource
    names (the first layer of each name); None without one."""
    names = set(_names(resource))
    boxes: list[tuple[float, float, float, float]] = []
    seen: set[str] = set()
    for layer in description.layers:
        if layer.name not in names or layer.name in seen:
            continue
        seen.add(layer.name)
        box = None if layer.bbox is None else _wgs84_box(layer.bbox)
        if box is not None:
            boxes.append(box)
    if not boxes:
        return None
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _courier_allowed(error: Exception, connection: ConnectionRecord) -> bool:
    """Whether the browser may fetch the documents, as on the inspect route:
    a browser delivered connection without a sign-in whose service our
    server did not reach (no answer, or an address the guard refused). A
    server delivered connection keeps its address from browsers."""
    return (
        connection.delivery == "browser"
        and connection.auth.kind == "none"
        and isinstance(error, ServiceRefused)
        and error.reason in ("unreachable", "refused_address")
        and error.upstream_status is None
    )


async def _store_extent(
    layer: LayerConnection,
    bbox: tuple[float, float, float, float],
    user_id: UUID | None,
    by_browser: bool,
) -> None:
    """Stores the box as the layer's extent: always after a server read or
    from the stored description; from the courier's documents only for a
    caller who may edit the layer, so a viewer's browser cannot set the
    extent others see."""
    try:
        if by_browser and (
            user_id is None
            or not await connection_store.can_layer(layer.layer_id, user_id, "write")
        ):
            return
        await connection_store.store_layer_extent(layer.layer_id, bbox)
    except Exception as error:  # noqa: BLE001 - the answer stands without it
        logger.warning(
            "gateway.store_extent_failed layer=%s error=%s",
            layer.layer_id,
            type(error).__name__,
        )


async def _stored_description(
    connection: ConnectionRecord,
) -> ServiceDescription | None:
    """The stored description when it is for the connection's current
    address, whatever its age: a box rarely changes, and nothing is
    fetched."""
    try:
        stored = await connection_store.stored_description(connection.id)
    except Exception as error:  # noqa: BLE001 - the service can still be read
        logger.warning(
            "gateway.stored_description_failed connection=%s error=%s",
            connection.id,
            type(error).__name__,
        )
        return None
    return stored.description if stored is not None and stored.current else None


async def _courier_bounds(
    layer: LayerConnection,
    user_id: UUID | None,
    request: Request,
    exchange: _Exchange,
) -> BoundsRead:
    """The bounds from the browser's documents: the body is read only now,
    once the courier may run, and nothing is fetched on the server. A box
    from them is never remembered as missing for others."""
    connection = layer.connection
    raw = await _read_body(request, INSPECT_MAX_BODY)
    body = _parse(BoundsRequest, raw) if raw.strip() else BoundsRequest()
    read = await _read_service(
        connection.url,
        cast(Kind, connection.kind),
        auth=connection.auth,
        client=None,
        connection_id=connection.id,
        posted=_posted(body.documents),
        courier=True,
        # The slot of this request was taken before the server read.
        count=lambda: None,
        exchange=exchange,
    )
    if read.need is not None:
        return BoundsRead(state="need_documents", need=read.need)
    if read.description is None:
        return BoundsRead(state="failed")
    bbox = await asyncio.to_thread(_resource_bbox, read.description, layer.resource)
    if bbox is not None:
        await _store_extent(layer, bbox, user_id, read.by_browser)
    return BoundsRead(state="described", bbox=bbox)


def _cog_box(header: bytes) -> tuple[float, float, float, float] | None:
    """The WGS84 box of a GeoTIFF from its first bytes, opened in memory.
    Only GDAL's GeoTIFF driver may open them: another driver could read an
    address named inside the document (a VRT source, a WMS service) and
    fetch it past the guard. None for a file without a coordinate system;
    raises when the bytes are no GeoTIFF or its header does not fit in
    them. Nothing reaches the network: no files beside it are looked for,
    and PROJ fetches no transformation grids."""
    with (
        rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", PROJ_NETWORK="OFF"),
        MemoryFile(header) as memory,
        memory.open(driver="GTiff") as dataset,
    ):
        if dataset.crs is None:
            return None
        west, south, east, north = transform_bounds(
            dataset.crs, "EPSG:4326", *dataset.bounds, densify_pts=21
        )
        return (west, south, east, north)


async def _cog_bounds(
    layer: LayerConnection, user_id: UUID | None, key: tuple[str, int]
) -> BoundsRead:
    """The bounds of a COG, which has no capabilities to give a box: the
    header in its first ``COG_HEADER_BYTES``, fetched with the gateway's
    client (the guard with ``CONNECTION_PRIVATE_HOSTS``, the pinned address,
    every redirect checked) within ``COG_HEADER_SECONDS`` in all, and read
    in memory. GDAL never gets the
    address: it would resolve the name again and follow redirects itself.
    Each fetch takes a slot of the caller's window; a failure answers
    ``failed`` and only its type is logged."""
    client = gateway_state.upstream_client
    if client is None:
        raise HTTPException(503, "The gateway is not ready")
    connection = layer.connection
    _take_slot(user_id if user_id is not None else UUID(layer.layer_id))
    try:
        async with asyncio.timeout(COG_HEADER_SECONDS):
            response = await client.get(
                connection.url,
                auth=connection.auth,
                limits=COG_HEADER_LIMITS,
                connection_id=connection.id,
                # A host that ignores the range answers 200, taken only while
                # the whole file fits the limit. A compressed answer could
                # decode past it, so none is asked for.
                extra_headers={
                    "Range": f"bytes=0-{COG_HEADER_BYTES - 1}",
                    "Accept-Encoding": "identity",
                },
            )
        box = await asyncio.to_thread(_cog_box, response.body)
    except Exception as error:  # noqa: BLE001 - never echo the file's address
        logger.warning(
            "gateway.bounds_unreadable connection=%s error=%s",
            connection.id,
            type(error).__name__,
        )
        return BoundsRead(state="failed")
    bbox = None if box is None else _wgs84_box(box)
    if bbox is None:
        _remember_boxless(key)
    else:
        await _store_extent(layer, bbox, user_id, by_browser=False)
    return BoundsRead(state="described", bbox=bbox)


async def _bounds(
    layer: LayerConnection,
    user_id: UUID | None,
    request: Request,
    exchange: _Exchange,
) -> BoundsRead:
    """The bounds of a COG from its file's header. Of any other kind: from
    the stored description; else from the description cache, which counts
    against the caller's window (anonymous callers share one per layer);
    else, when only the browser reaches a browser delivered service, from
    the courier's documents."""
    connection = layer.connection
    key = (layer.layer_id, connection.version)
    if _known_boxless(key):
        return BoundsRead(state="described")
    if connection.kind == "cog":
        return await _cog_bounds(layer, user_id, key)
    description = await _stored_description(connection)
    if description is None:
        cache = gateway_state.description_cache
        if cache is None:
            raise HTTPException(503, "The gateway is not ready")
        _take_slot(user_id if user_id is not None else UUID(layer.layer_id))
        try:
            description = await cache.get(connection)
        except Exception as error:  # noqa: BLE001 - never echo upstream content
            if _courier_allowed(error, connection):
                return await _courier_bounds(layer, user_id, request, exchange)
            logger.warning(
                "gateway.bounds_unreadable connection=%s error=%s",
                connection.id,
                type(error).__name__,
            )
            return BoundsRead(state="failed")
    bbox = await asyncio.to_thread(_resource_bbox, description, layer.resource)
    if bbox is None:
        _remember_boxless(key)
    else:
        await _store_extent(layer, bbox, user_id, by_browser=False)
    return BoundsRead(state="described", bbox=bbox)


@router.post(
    "/layers/{layer_id}/bounds",
    response_model=BoundsRead,
    summary="The bounds of a connection layer without a stored extent",
)
async def layer_bounds(
    layer_id: str,
    request: Request,
    user_id: UUID | None = Depends(get_optional_user_id),
) -> JSONResponse:
    """The WGS84 box of the layer's service layers (of a COG, its file's),
    stored as the layer's extent by the first answer that has one. For a
    reader of the organization that owns the connection, or anyone when the
    layer is in a published project: a box carries no secret and no
    upstream URL. 404 once the layer has an extent. The body (a
    ``BoundsRequest``, empty on the first call) is read only when the
    browser fetches the documents."""
    exchange = _Exchange(route="bounds")
    try:
        layer = await connection_store.layer(layer_id, fresh=True)
        if layer is None or layer.deleted or layer.connection.deleted:
            raise HTTPException(404, "Layer not found")
        _name_in(exchange, layer)
        if not (
            await _organization_reader(layer, user_id)
            or await connection_store.in_published_project(layer.layer_id)
        ):
            raise HTTPException(403, "Not allowed to read this layer")
        if await connection_store.layer_has_extent(layer.layer_id):
            raise HTTPException(404, "The layer has an extent")
        result = await _bounds(layer, user_id, request, exchange)
        exchange.outcome = "upstream_error" if result.state == "failed" else "ok"
        return _answer(exchange, result)
    except HTTPException as error:
        exchange.status = error.status_code
        raise
    except RequestValidationError:
        exchange.status = 422
        raise
    except asyncio.CancelledError:
        exchange.status = 504
        exchange.outcome = "timeout"
        raise
    finally:
        exchange.record()
