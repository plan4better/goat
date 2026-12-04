"""Service descriptions of server delivered connections, and the map requests
built from them.

Every tile of a server delivered layer needs its connection's description:
the gateway resolves the layer's resource against it at request time. The
cache keeps descriptions per connection and version (``updated_at``), so an
address change reads the service again, and a caller holding the newer row
never gets a description of the older address. The version before it stays
too (``VERSIONS_PER_CONNECTION``), with the same TTLs: right after an address
change, sibling layers whose rows this pod still caches at the older version
would otherwise read the old address on every tile. Two levels: memory for
``DESCRIPTION_TTL_SECONDS``, then the description
stored in ``customer.connection.service_description``, which survives
restarts and is shared by every pod; only when neither is fresh is the
service read, and that read is stored for the others.
"""

import asyncio
import logging
import re
import time
import weakref
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from uuid import UUID

from goatlib.connections.fetch import (
    DOCUMENT_LIMITS,
    Limits,
    UpstreamClient,
    UpstreamError,
    document_from_error,
)
from goatlib.connections.inspect import (
    MAX_ROUNDS,
    Described,
    from_storage,
    inspect_step,
    resolve,
    service_host,
)
from goatlib.connections.model import (
    FetchedDocument,
    Kind,
    MapRequest,
    Outcome,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.registry import kind_of_address
from goatlib.connections.resources import LayerResource, WmsResource, WmtsResource
from goatlib.connections.vector_tiles import RANGE_FRAGMENT, SAMPLE_TILE_MAX

from geoapi.services.connection_store import (
    ConnectionRecord,
    LayerConnection,
    StoredDescription,
    connection_store,
)

logger = logging.getLogger(__name__)

DESCRIPTION_TTL_SECONDS = 3600
FAILURE_TTL_SECONDS = 30
MAX_DESCRIPTIONS = 200
# Versions of one connection kept at once: the newest and the one before.
VERSIONS_PER_CONNECTION = 2
# How old a stored description the inspect route answers from without
# reading the service again in the background.
DESCRIPTION_MAX_AGE_SECONDS = 86400
MAX_MAP_REQUESTS = 1000

Key = tuple[UUID, int]

# A vector tile template's sample tile: read up to the size the adapter
# reads a tile at (``mvt.SAMPLE_TILE_MAX``), never a whole document's.
SAMPLE_TILE_LIMITS = Limits(
    SAMPLE_TILE_MAX,
    30,
    (),
    accept="application/vnd.mapbox-vector-tile, application/x-protobuf;q=0.9, "
    "*/*;q=0.5",
)


# The span of a ``RANGE_FRAGMENT``: ASCII digits only (``str.isdigit`` takes
# other scripts' digits and superscripts too), at most 19 each (every byte
# offset a file can have; a longer number would fail ``int`` past its digit
# limit instead of being refused).
_BYTE_RANGE = re.compile(r"([0-9]{1,19})-([0-9]{1,19})")


def is_range(url: str) -> bool:
    """Whether a document URL names a byte range (``RANGE_FRAGMENT``): a
    PMTiles read, which only our server makes."""
    return RANGE_FRAGMENT in url


def range_request(url: str) -> tuple[str, dict[str, str] | None]:
    """What geoapi sends for a document URL the engine names: a URL ending
    in ``RANGE_FRAGMENT<start>-<end>`` goes without its fragment, with
    ``Range: bytes=<start>-<end>`` and ``Accept-Encoding: identity`` (the
    range counts bytes of the file as stored, not of an encoded answer);
    any other URL as it is, with no extra header. The one place both of
    geoapi's fetch loops (the inspect route's and ``fetch_description``)
    read the rule from; ``fetch.py`` knows nothing of it.
    ``ServiceRefused("invalid")`` for a range that is no ``<start>-<end>``
    of ASCII digits, start first."""
    base, found, span = url.partition(RANGE_FRAGMENT)
    if not found:
        return url, None
    match = _BYTE_RANGE.fullmatch(span)
    if match is None or int(match[1]) > int(match[2]):
        raise ServiceRefused("invalid")
    start, end = int(match[1]), int(match[2])
    headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    return base, headers


def document_limits(address: str, kind: Kind | None) -> Limits:
    """The limits every document of one inspection is fetched with: a
    vector tile template's one document, its sample tile, within
    ``SAMPLE_TILE_LIMITS``; any other within ``DOCUMENT_LIMITS``."""
    typed = address.strip()
    if (
        (kind or kind_of_address(typed)) == "vector_tiles"
        and all(token in typed for token in ("{z}", "{x}"))
        and ("{y}" in typed or "{-y}" in typed)
    ):
        return SAMPLE_TILE_LIMITS
    return DOCUMENT_LIMITS


class Report(Protocol):
    """``ConnectionStore.report``: where what the service answered goes."""

    async def __call__(
        self,
        connection_id: UUID,
        *,
        outcome: Outcome,
        upstream_status: int | None,
        capabilities: bool,
    ) -> None: ...


async def _document(
    url: str, connection: ConnectionRecord, client: UpstreamClient, limits: Limits
) -> tuple[FetchedDocument, Outcome, int | None]:
    """The document, and how its fetch ended with the status it answered; a
    byte range read as ``range_request`` says."""
    target, headers = range_request(url)
    try:
        response = await client.get(
            target,
            auth=connection.auth,
            limits=limits,
            connection_id=connection.id,
            extra_headers=headers,
        )
    except UpstreamError as error:
        # How it failed, as the engine reads it: a 401 stays a 401.
        return document_from_error(url, error), error.outcome, error.upstream_status
    return response.to_document(url), "ok", response.status


async def fetch_description(
    connection: ConnectionRecord,
    client: UpstreamClient,
    *,
    report: Report | None = None,
) -> ServiceDescription:
    """Reads the connection's service on the server with its sign-in: the
    rounds of documents ``inspect_step`` names, at most ``MAX_ROUNDS``.
    Parsing is CPU bound and runs in a thread. ``ServiceRefused`` when the
    service cannot be described; its detail is redacted with the sign-in's
    secrets. How the first fetch ended goes to ``report`` as a capabilities
    read (the inspect route reports its reads the same way): a refused
    sign-in there asks for the sign-in again, and a success clears that."""
    documents: dict[str, FetchedDocument] = {}
    secrets = connection.auth.secrets()
    kind = cast(Kind, connection.kind)
    limits = document_limits(connection.url, kind)
    reported = False
    for rounds in range(MAX_ROUNDS + 1):
        step = await asyncio.to_thread(
            inspect_step,
            connection.url,
            kind=kind,
            documents=dict(documents),
            secrets=secrets,
        )
        if isinstance(step, Described):
            return step.description
        if rounds == MAX_ROUNDS:
            break
        for url in step.urls:
            document, outcome, status = await _document(url, connection, client, limits)
            documents[url] = document
            if report is not None and not reported:
                reported = True
                await report(
                    connection.id,
                    outcome=outcome,
                    upstream_status=status,
                    capabilities=True,
                )
    # The engine needs fewer rounds than MAX_ROUNDS for every kind it reads;
    # a service that keeps asking for more is not one of them.
    raise ServiceRefused("unrecognised")


@dataclass
class _Entry:
    """A description, or the error its read ended in, and the clock time its
    age counts from."""

    since: float
    description: ServiceDescription | None = None
    error: Exception | None = None


class DescriptionCache:
    def __init__(
        self,
        *,
        fetch: Callable[[ConnectionRecord], Awaitable[ServiceDescription]],
        load_stored: Callable[[UUID], Awaitable[StoredDescription | None]],
        store: Callable[[ConnectionRecord, ServiceDescription], Awaitable[bool]],
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._fetch = fetch
        self._load_stored = load_stored
        self._store = store
        self._clock = clock
        self._now = now
        self._entries: OrderedDict[Key, _Entry] = OrderedDict()
        self._loading: dict[Key, asyncio.Task[ServiceDescription]] = {}
        self._refreshing: dict[Key, asyncio.Task[ServiceDescription]] = {}

    async def get(self, connection: ConnectionRecord) -> ServiceDescription:
        """The description of the connection at its version: from memory
        while younger than ``DESCRIPTION_TTL_SECONDS``, else from storage
        while current and younger than that, else read from the service and
        stored. Concurrent callers share one load. A failed read is raised
        again for ``FAILURE_TTL_SECONDS`` without asking the service."""
        key = (connection.id, connection.version)
        entry = self._entries.get(key)
        if entry is not None:
            age = self._clock() - entry.since
            if entry.error is not None and age < FAILURE_TTL_SECONDS:
                # Without the traceback of the earlier raise, so it does not
                # grow with every caller.
                raise entry.error.with_traceback(None)
            if entry.description is not None and age < DESCRIPTION_TTL_SECONDS:
                self._entries.move_to_end(key)
                return entry.description
            del self._entries[key]
        task = self._loading.get(key)
        if task is None:
            task = asyncio.create_task(self._load(connection))
            self._loading[key] = task
            task.add_done_callback(lambda done: self._forget(self._loading, key, done))
        # A caller that goes away (a cancelled tile request) leaves the load
        # running for the others.
        return await asyncio.shield(task)

    async def refresh(self, connection: ConnectionRecord) -> ServiceDescription:
        """Reads the service and stores the description, past memory and
        storage; one read per connection and version at a time, so a refresh
        for a newer version never ends with an older read. The result
        replaces the memory entry; a failure leaves it as it was."""
        key = (connection.id, connection.version)
        task = self._refreshing.get(key)
        if task is None:
            task = asyncio.create_task(self._read(connection))
            self._refreshing[key] = task
            task.add_done_callback(
                lambda done: self._forget(self._refreshing, key, done)
            )
        return await asyncio.shield(task)

    def drop(self, connection_id: UUID) -> None:
        """Forgets every version of the connection's description."""
        for key in [key for key in self._entries if key[0] == connection_id]:
            del self._entries[key]

    @staticmethod
    def _forget(
        tasks: dict[Any, "asyncio.Task[ServiceDescription]"],
        key: object,
        done: "asyncio.Task[ServiceDescription]",
    ) -> None:
        if tasks.get(key) is done:
            del tasks[key]
        if not done.cancelled():
            # Retrieved here, so a failure nobody awaited is not logged as
            # never retrieved; the callers get it through the shield.
            done.exception()

    async def _load(self, connection: ConnectionRecord) -> ServiceDescription:
        key = (connection.id, connection.version)
        try:
            stored = await self._load_stored(connection.id)
        except Exception as error:  # noqa: BLE001 - the service can still be read
            logger.warning(
                "description_cache.load_stored_failed connection=%s error=%s",
                connection.id,
                type(error).__name__,
            )
            stored = None
        # Stored for this record's version only: a pod still holding the row
        # from before an address change must not take the description another
        # pod stored for the new address.
        if (
            stored is not None
            and stored.current
            and stored.version == connection.version
        ):
            age = max(0.0, (self._now() - stored.described_at).total_seconds())
            if age < DESCRIPTION_TTL_SECONDS:
                description = from_storage(stored.description, address=connection.url)
                self._put(key, _Entry(self._clock() - age, description=description))
                return description
        try:
            return await self._read(connection)
        except Exception as error:
            self._put(key, _Entry(self._clock(), error=error))
            raise

    async def _read(self, connection: ConnectionRecord) -> ServiceDescription:
        description = await self._fetch(connection)
        try:
            await self._store(connection, description)
        except Exception as error:  # noqa: BLE001 - memory still holds it
            logger.warning(
                "description_cache.store_failed connection=%s error=%s",
                connection.id,
                type(error).__name__,
            )
        self._put(
            (connection.id, connection.version),
            _Entry(self._clock(), description=description),
        )
        return description

    def _put(self, key: Key, entry: _Entry) -> None:
        """Keeps the entry beside the other versions of the connection, then
        drops all but the ``VERSIONS_PER_CONNECTION`` newest versions (an
        entry for a version older than those is not kept), and the least
        recently used entries beyond ``MAX_DESCRIPTIONS``."""
        connection_id = key[0]
        self._entries.pop(key, None)
        self._entries[key] = entry
        versions = sorted(
            (held for held in self._entries if held[0] == connection_id),
            key=lambda held: held[1],
            reverse=True,
        )
        for held in versions[VERSIONS_PER_CONNECTION:]:
            del self._entries[held]
        while len(self._entries) > MAX_DESCRIPTIONS:
            self._entries.popitem(last=False)


def description_cache_for(client: UpstreamClient) -> DescriptionCache:
    """The process's cache: services read with ``client``, descriptions
    stored in and loaded from the connection rows, and what each read of a
    service answered recorded in its connection's status. A description
    served from memory or storage reads nothing, so it records nothing."""

    async def fetch(connection: ConnectionRecord) -> ServiceDescription:
        return await fetch_description(
            connection, client, report=connection_store.report
        )

    return DescriptionCache(
        fetch=fetch,
        load_stored=connection_store.stored_description,
        store=connection_store.store_description,
    )


def styled_resource(resource: LayerResource, style: str) -> LayerResource:
    """The resource with the chosen service style: ``""`` keeps it as it
    is; a WMS resource naming one layer gets ``styles=[style]``, a WMTS one
    ``style``. Any other resource takes no style (``ValueError``)."""
    if style == "":
        return resource
    if isinstance(resource, WmsResource) and len(resource.layers) == 1:
        return resource.model_copy(update={"styles": [style]})
    if isinstance(resource, WmtsResource):
        return resource.model_copy(update={"style": style})
    raise ValueError("this resource takes no style")


# (layer id, version, style) -> the description (weakly, so the memo never
# keeps one alive past the description cache) and resource it was built from,
# and the request. Least recently used first.
_map_requests: OrderedDict[
    tuple[str, int, str],
    tuple["weakref.ref[ServiceDescription]", LayerResource, MapRequest | None],
] = OrderedDict()


def map_request_for(
    layer: LayerConnection, description: ServiceDescription, *, style: str = ""
) -> MapRequest | None:
    """What the gateway requests upstream for the layer and style, None when
    the description no longer offers it. Memoised per layer, version and
    style; a new description (a read after the TTL, a refresh) at the same
    version builds the request again."""
    key = (layer.layer_id, layer.connection.version, style)
    held = _map_requests.get(key)
    if held is not None and held[0]() is description and held[1] == layer.resource:
        _map_requests.move_to_end(key)
        return held[2]
    request = resolve(
        description,
        styled_resource(layer.resource, style),
        delivery="server",
        # The host the one template is requested from (`one_subdomain`).
        connection_host=service_host(layer.connection.url),
    )
    _map_requests[key] = (weakref.ref(description), layer.resource, request)
    _map_requests.move_to_end(key)
    while len(_map_requests) > MAX_MAP_REQUESTS:
        _map_requests.popitem(last=False)
    return request
