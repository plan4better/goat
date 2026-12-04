"""What the connections gateway reads of saved connections, and the few things
it writes back.

geoapi reads ``customer.connection`` and ``customer.connection_layer`` over the
layer service's pool (one pool per process) and decrypts the sign-in with
``CONNECTION_SECRETS_KEY``; the decrypted sign-in stays in the record's
``auth`` and goes only into upstream requests. Core owns the tables. geoapi
writes five things with raw SQL, so ``updated_at`` (core's
``DateTimeBase.onupdate``) never moves: it is the version descriptions are
cached by and URLs are signed with, and none of these writes changes what a
connection points at. They are the status a server delivered connection's
upstream answers give it, when the service last answered (``reached_at``), a
connection layer's state, the stored service description, and a connection
layer's extent when it has none.

A service of an OGC services entry (a child, ``parent_id`` set) is read
through its entry (``COALESCE(parent_id, id)``, as core's rules read it): the
entry's sign-in, settings, delivery, "Can be shown in published projects",
trash state and space, the child's own id, kind, address and status. Its
version is the newer of both rows' ``updated_at``, so a sign-in saved on the
entry reads the child's service again. The sign-in is bound to the entry's
host (``service_host`` of the entry's address, core's ``_sign_in_host``),
never the child's: a service the entry's server no longer offers keeps its
old address, which after the entry moved is on another host, and requests
there go unsigned.

Reads are cached per pod for ``CACHE_TTL_SECONDS``; a route that hands out
signed URLs reads ``fresh``, so a URL is never signed for a version older than
the row's.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from http import HTTPStatus
from typing import Any, Generic, Literal, Protocol, TypeVar
from uuid import UUID

from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.inspect import for_storage, service_host
from goatlib.connections.model import (
    NO_LONGER_OFFERED_BY_THE_SERVER,
    Outcome,
    ServiceDescription,
)
from goatlib.connections.resources import LayerResource, parse_resource
from goatlib.secrets import CredentialsUnreadable, SecretBox, parse_keys
from goatlib.utils.layer import InvalidLayerIdError, normalize_layer_id

from geoapi.config import settings
from geoapi.services.layer_service import layer_service

logger = logging.getLogger(__name__)

# How long a read of a connection or a connection layer is reused, and how
# many of each one pod keeps.
CACHE_TTL_SECONDS = 60
CACHE_MAX_ENTRIES = 1000
# At most one status write per connection, and one write of the same state
# per layer, in this window per pod: a map pan asks for dozens of tiles at
# once.
WRITE_INTERVAL_SECONDS = 60
# Failed upstream requests in a row, in this pod, before a connection is
# marked failed.
FAILURES_TO_FAIL = 3
# At most one reached_at write per connection in this window per pod: every
# good tile answer says the service was reached.
REACHED_WRITE_INTERVAL_SECONDS = 300
# Statuses the service passes on as busy (429, 503): it answers, so they
# neither count as a failure nor break a run of failures.
_BUSY = frozenset({429, 503})
# A refused sign-in. It means needs_sign_in only when reading the service's
# capabilities, for a connection with a sign-in: many tile servers refuse a
# single tile or legend (a missing object in a bucket, a tile outside the
# pyramid, tile-level rules), which says nothing of the sign-in. Anywhere else
# it counts as a failure.
_SIGN_IN_REFUSED = frozenset({401, 403})
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")


@dataclass(frozen=True)
class ConnectionRecord:
    """A connection row as the gateway uses it, a service of an OGC services
    entry read through its entry (module docstring). ``version`` is the newer
    ``updated_at`` of the row and its entry in epoch milliseconds. ``auth``
    holds the decrypted sign-in and keeps the password and the key out of the
    ``repr``; ``auth_kind`` is the entry's sign-in kind, which stays ``basic``
    or ``api_key`` when ``auth`` is empty because the configured keys cannot
    open the sign-in. ``entry_id`` is the entry's id, the row's own for a
    connection that is no entry's service."""

    id: UUID
    kind: str
    url: str
    delivery: str
    allow_public: bool
    status: str
    organization_id: UUID | None
    deleted: bool
    auth: UpstreamAuth
    config: dict[str, Any]
    version: int
    auth_kind: str = "none"
    entry_id: UUID | None = None


@dataclass(frozen=True)
class LayerConnection:
    """A layer drawn from a connection: its ``connection_layer`` row with the
    connection it names. ``layer_id`` is in the hyphenated form."""

    layer_id: str
    deleted: bool
    connection: ConnectionRecord
    resource: LayerResource
    state: str
    # The layer's owner and the owner's organization: whom the traffic the
    # gateway delivers for the layer is charged to, as a collection's.
    owner_id: UUID | None = None
    owner_organization_id: UUID | None = None


@dataclass(frozen=True)
class StoredDescription:
    """The service description geoapi stored for a connection, in the
    ``for_storage`` form. ``current`` is False when the row changed
    (``updated_at``) after the description was read. ``version`` is the
    row's version now (``ConnectionRecord.version``): a reader holding an
    older record must not take a description stored for a newer one. 0 when
    unknown, which matches no record."""

    description: ServiceDescription
    described_at: datetime
    current: bool
    version: int = 0


class Database(Protocol):
    """What the store needs of the layer service: queries over its pool."""

    async def fetchrow(self, query: str, *args: Any) -> Any: ...

    async def fetch(self, query: str, *args: Any) -> list[Any]: ...


K = TypeVar("K")
V = TypeVar("V")


class _TtlCache(Generic[K, V]):
    """Entries that expire ``CACHE_TTL_SECONDS`` after they are put, at most
    ``CACHE_MAX_ENTRIES``. Insertion order doubles as eviction order (dicts
    keep it): the oldest entry goes when the cache is full, an approximation
    of LRU that needs no structure of its own."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._entries: dict[K, tuple[V, float]] = {}

    def get(self, key: K) -> tuple[V] | None:
        """``(value,)`` while the entry is fresh, else None."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if self._clock() >= expires_at:
            self._entries.pop(key, None)
            return None
        return (value,)

    def put(self, key: K, value: V) -> None:
        self._entries.pop(key, None)
        if len(self._entries) >= CACHE_MAX_ENTRIES:
            self._entries.pop(next(iter(self._entries)))
        self._entries[key] = (value, self._clock() + CACHE_TTL_SECONDS)

    def update(self, key: K, change: Callable[[V], V]) -> None:
        """Replaces a present entry's value, keeping its expiry."""
        entry = self._entries.get(key)
        if entry is not None:
            self._entries[key] = (change(entry[0]), entry[1])


@dataclass
class _Health:
    """What this pod saw of a connection's upstream answers lately."""

    failures: int = 0
    written_at: float | None = None
    reached_written_at: float | None = None


def _json(value: Any) -> Any:
    """A jsonb value as the pool returns it (text, the pool has no codec)."""
    return json.loads(value) if isinstance(value, str | bytes) else value


def _status_detail(upstream_status: int | None) -> str:
    """The neutral sentence a failing connection shows; never a URL."""
    if upstream_status is None:
        return "The server does not answer"
    if upstream_status < 400:
        return "The server's answer cannot be used"
    try:
        phrase = HTTPStatus(upstream_status).phrase
    except ValueError:
        return f"The server answers {upstream_status}"
    return f"The server answers {upstream_status} {phrase[:1]}{phrase[1:].lower()}"


def _verdict(
    health: _Health,
    outcome: Outcome,
    upstream_status: int | None,
    *,
    asks_sign_in: bool,
) -> tuple[str, str | None] | None:
    """The status an upstream answer leads to, or None when it changes
    nothing yet. ``asks_sign_in``: a refused sign-in means ``needs_sign_in``
    (a capabilities read of a connection with a sign-in); otherwise it is a
    failure like any other."""
    if outcome == "ok":
        health.failures = 0
        return "ok", None
    if asks_sign_in and upstream_status in _SIGN_IN_REFUSED:
        health.failures = 0
        return "needs_sign_in", _status_detail(upstream_status)
    if upstream_status in _BUSY:
        return None
    health.failures += 1
    if health.failures < FAILURES_TO_FAIL:
        return None
    return "failed", _status_detail(upstream_status)


def _settings_box() -> SecretBox | None:
    """The SecretBox of ``CONNECTION_SECRETS_KEY``, None without a key. Built
    on every call: cheap, and only a cache fill decrypts."""
    return SecretBox.from_keys(
        parse_keys(settings.CONNECTION_SECRETS_KEY.get_secret_value())
    )


class _Sql:
    """The store's statements for one schema (core's ``customer``; tests
    point it at a scratch schema)."""

    def __init__(self, schema: str) -> None:
        if not _SCHEMA_NAME.fullmatch(schema):
            raise ValueError(f"not a schema name: {schema!r}")
        s = f'"{schema}"'
        # The version every read gives and every guard compares: the newer
        # updated_at of the row (c) and its entry (p), in epoch milliseconds.
        version = (
            "floor(extract(epoch FROM GREATEST(c.updated_at, p.updated_at))"
            " * 1000)::bigint"
        )
        # A row and its entry: a service of an OGC services entry reads its
        # entry's row, any other connection its own.
        entry = f"JOIN {s}.connection p ON p.id = COALESCE(c.parent_id, c.id)"
        # The organization of a connection is that of its entry's space: the
        # space's own, its team's, or its owner's.
        columns = f"""
            c.id, c.kind, c.url, p.delivery, p.allow_public, c.status,
            p.auth_kind, p.secret_encrypted, p.config, p.id AS entry_id,
            p.url AS entry_url,
            p.deleted_at IS NOT NULL AS deleted,
            {version} AS version,
            COALESCE(s.organization_id, t.organization_id, m.organization_id)
                AS organization_id
        """
        owner = f"""
            LEFT JOIN {s}.space s ON s.id = p.space_id
            LEFT JOIN {s}.team t ON t.id = s.team_id
            LEFT JOIN {s}."user" m ON m.id = s.user_id
        """
        self.connection = (
            f"SELECT {columns} FROM {s}.connection c {entry} {owner} WHERE c.id = $1"
        )
        # An inner join on the connection: a row whose connection is gone
        # (connection_id NULL) is source_missing whatever its state says.
        # The layer's owner and their organization are whom its traffic is
        # charged to.
        self.layer = f"""
            SELECT cl.layer_id, cl.resource, cl.state,
                   l.deleted_at IS NOT NULL AS layer_deleted,
                   l.user_id AS owner_id,
                   lo.organization_id AS owner_organization_id, {columns}
            FROM {s}.connection_layer cl
            JOIN {s}.layer l ON l.id = cl.layer_id
            JOIN {s}.connection c ON c.id = cl.connection_id
            {entry}
            {owner}
            LEFT JOIN {s}."user" lo ON lo.id = l.user_id
            WHERE cl.layer_id = $1::uuid
        """
        self.can = f"SELECT {s}.can('connection', $1::uuid, $2::uuid, $3::text) AS ok"
        self.can_layer = f"SELECT {s}.can('layer', $1::uuid, $2::uuid, $3::text) AS ok"
        # LayerService.is_layer_in_public_project, for this schema.
        self.in_published_project = f"""
            SELECT EXISTS (
                SELECT 1 FROM {s}.project_public pp
                WHERE EXISTS (
                    SELECT 1 FROM jsonb_array_elements(pp.config->'layers') AS layer
                    WHERE layer->>'layer_id' = $1
                )
            ) AS ok
        """
        self.layer_has_extent = (
            f"SELECT extent IS NOT NULL AS ok FROM {s}.layer WHERE id = $1::uuid"
        )
        self.user_organization = f'SELECT organization_id FROM {s}."user" WHERE id = $1'
        # Written on the row itself; its entry decides whether it is live
        # and delivered through GOAT.
        self.report = f"""
            UPDATE {s}.connection c
            SET status = $2::text, status_detail = $3::text, checked_at = now(),
                failing_since = CASE WHEN $2::text = 'ok' THEN NULL
                                     ELSE COALESCE(c.failing_since, now()) END
            FROM {s}.connection p
            WHERE c.id = $1 AND p.id = COALESCE(c.parent_id, c.id)
              AND p.deleted_at IS NULL AND p.delivery = 'server'
              AND c.status IS DISTINCT FROM $2::text
              AND c.status_detail IS DISTINCT FROM $4::text
            RETURNING c.id
        """
        self.reached = f"""
            UPDATE {s}.connection c SET reached_at = now()
            FROM {s}.connection p
            WHERE c.id = $1 AND p.id = COALESCE(c.parent_id, c.id)
              AND p.deleted_at IS NULL
            RETURNING c.id
        """
        # Never the layers of a service its server no longer offers: only
        # an apply on the entry (core) sets or clears their state.
        self.layer_state = f"""
            UPDATE {s}.connection_layer cl SET state = $2::text, updated_at = now()
            WHERE cl.layer_id = $1::uuid AND cl.state <> $2::text
              AND cl.state <> 'source_missing' AND cl.connection_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM {s}.connection k
                  WHERE k.id = cl.connection_id AND k.status_detail = $3::text
              )
            RETURNING cl.layer_id
        """
        # Current while read after both rows last changed: a sign-in saved
        # on the entry makes its services' descriptions old.
        self.stored_description = f"""
            SELECT c.service_description::text AS description, c.described_at,
                   c.described_at >= GREATEST(c.updated_at, p.updated_at)
                       AS current,
                   {version} AS version
            FROM {s}.connection c {entry}
            WHERE c.id = $1 AND p.deleted_at IS NULL
        """
        # Never over an extent the layer has.
        self.store_layer_extent = f"""
            UPDATE {s}.layer
            SET extent = ST_Multi(ST_MakeEnvelope($2, $3, $4, $5, 4326))
            WHERE id = $1::uuid AND extent IS NULL
            RETURNING id
        """
        # The version guard uses the expression the reads give `version` by,
        # so a description read before an address change writes nothing
        # after it.
        self.store_description = f"""
            UPDATE {s}.connection c
            SET service_description = $3::jsonb, described_at = now()
            FROM {s}.connection p
            WHERE c.id = $1 AND p.id = COALESCE(c.parent_id, c.id)
              AND p.deleted_at IS NULL
              AND {version} = $2
            RETURNING c.id
        """


class ConnectionStore:
    def __init__(
        self,
        db: Database,
        *,
        schema: str = "customer",
        secret_box: Callable[[], SecretBox | None] = _settings_box,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db = db
        self._sql = _Sql(schema)
        self._secret_box = secret_box
        self._clock = clock
        self._connections: _TtlCache[UUID, ConnectionRecord | None] = _TtlCache(clock)
        self._layers: _TtlCache[str, LayerConnection | None] = _TtlCache(clock)
        self._health: dict[UUID, _Health] = {}
        # Per layer: the state last sent and when.
        self._layer_writes: dict[str, tuple[str, float]] = {}

    # --- reads -------------------------------------------------------------

    async def connection(
        self, connection_id: UUID, *, fresh: bool = False
    ) -> ConnectionRecord | None:
        """The connection, deleted ones included (``deleted``); None when no
        row has the id. ``fresh`` reads the row and refills the cache."""
        if not fresh:
            hit = self._connections.get(connection_id)
            if hit is not None:
                return hit[0]
        row = await self._db.fetchrow(self._sql.connection, connection_id)
        record = self._record(row) if row is not None else None
        self._connections.put(connection_id, record)
        return record

    async def layer(
        self, layer_id: str, *, fresh: bool = False
    ) -> LayerConnection | None:
        """The connection layer with its connection, deleted ones included
        (``deleted``, ``connection.deleted``); None for a layer without a
        ``connection_layer`` row, one whose connection is gone, one whose
        resource no longer validates, and an id that is no layer id."""
        try:
            key = normalize_layer_id(layer_id)
        except InvalidLayerIdError:
            return None
        if not fresh:
            hit = self._layers.get(key)
            if hit is not None:
                return hit[0]
        row = await self._db.fetchrow(self._sql.layer, key)
        layer = self._layer(key, row) if row is not None else None
        self._layers.put(key, layer)
        return layer

    async def can(self, connection_id: UUID, user_id: UUID | None, action: str) -> bool:
        """Core's one rule (``customer.can``) for the connection."""
        row = await self._db.fetchrow(self._sql.can, connection_id, user_id, action)
        return bool(row and row["ok"])

    async def user_organization(self, user_id: UUID) -> UUID | None:
        row = await self._db.fetchrow(self._sql.user_organization, user_id)
        return row["organization_id"] if row is not None else None

    async def can_layer(self, layer_id: str, user_id: UUID | None, action: str) -> bool:
        """Core's one rule (``customer.can``) for the layer, uncached: never
        the read authz verdict cache, and no published-project shortcut."""
        row = await self._db.fetchrow(self._sql.can_layer, layer_id, user_id, action)
        return bool(row and row["ok"])

    async def in_published_project(self, layer_id: str) -> bool:
        """Whether a published project shows the layer."""
        row = await self._db.fetchrow(self._sql.in_published_project, layer_id)
        return bool(row and row["ok"])

    async def layer_has_extent(self, layer_id: str) -> bool:
        """Whether the layer has a stored extent (uncached)."""
        row = await self._db.fetchrow(self._sql.layer_has_extent, layer_id)
        return bool(row and row["ok"])

    # --- status ------------------------------------------------------------

    async def report(
        self,
        connection_id: UUID,
        *,
        outcome: Outcome,
        upstream_status: int | None,
        capabilities: bool = False,
    ) -> None:
        """Records what an upstream request of a server delivered connection
        gave. 401 or 403 means ``needs_sign_in`` only for a ``capabilities``
        read (reading what the service offers) of a connection with a sign-in
        kind; a tile, a legend, or a connection without a sign-in counts it
        as a failure. ``FAILURES_TO_FAIL`` failures in a row in this pod mean
        ``failed`` with a neutral sentence; a success means ``ok``. The row
        is written only when its status changes, at most once per
        ``WRITE_INTERVAL_SECONDS`` per connection in this pod. Bookkeeping: a
        database error is logged, never raised."""
        try:
            await self._report(connection_id, outcome, upstream_status, capabilities)
        except Exception as error:  # noqa: BLE001 - never fails the request it follows
            logger.warning(
                "connection.report_failed connection=%s error=%s",
                connection_id,
                type(error).__name__,
            )

    async def _report(
        self,
        connection_id: UUID,
        outcome: Outcome,
        upstream_status: int | None,
        capabilities: bool,
    ) -> None:
        record = await self.connection(connection_id)
        if record is None or record.deleted or record.delivery != "server":
            return
        health = self._health_of(connection_id)
        if outcome == "ok":
            await self._reached_logged(connection_id, health)
        verdict = _verdict(
            health,
            outcome,
            upstream_status,
            asks_sign_in=capabilities and record.auth_kind != "none",
        )
        if verdict is None or verdict[0] == record.status:
            return
        now = self._clock()
        if (
            health.written_at is not None
            and now - health.written_at < WRITE_INTERVAL_SECONDS
        ):
            return
        health.written_at = now
        status, detail = verdict
        row = await self._db.fetchrow(
            self._sql.report,
            connection_id,
            status,
            detail,
            NO_LONGER_OFFERED_BY_THE_SERVER,
        )
        if row is not None:
            self._connections.update(
                connection_id,
                lambda cached: replace(cached, status=status) if cached else cached,
            )

    def _health_of(self, connection_id: UUID) -> _Health:
        health = self._health.get(connection_id)
        if health is None:
            if len(self._health) >= CACHE_MAX_ENTRIES:
                self._health.pop(next(iter(self._health)))
            health = self._health[connection_id] = _Health()
        return health

    async def _reached(self, connection_id: UUID, health: _Health) -> None:
        """Writes that the service answered now (``reached_at``), at most once
        per ``REACHED_WRITE_INTERVAL_SECONDS`` per connection in this pod;
        ``updated_at`` stays."""
        now = self._clock()
        last = health.reached_written_at
        if last is not None and now - last < REACHED_WRITE_INTERVAL_SECONDS:
            return
        health.reached_written_at = now
        await self._db.fetchrow(self._sql.reached, connection_id)

    async def _reached_logged(self, connection_id: UUID, health: _Health) -> None:
        """``_reached`` as bookkeeping: a database error is logged, never
        raised, so the write that follows (a status) or came before (a
        stored description) stands on its own."""
        try:
            await self._reached(connection_id, health)
        except Exception as error:  # noqa: BLE001 - never fails what it follows
            logger.warning(
                "connection.reached_failed connection=%s error=%s",
                connection_id,
                type(error).__name__,
            )

    async def record_layer_state(
        self, layer_id: str, state: Literal["ok", "no_longer_offered"]
    ) -> None:
        """Sets a connection layer's state unless it already has it or is
        ``source_missing``. The same state for the same layer is sent at most
        once per ``WRITE_INTERVAL_SECONDS`` in this pod (every access call
        records one); a changed state is sent at once. A database error is
        logged, never raised."""
        try:
            key = normalize_layer_id(layer_id)
        except InvalidLayerIdError:
            return
        now = self._clock()
        last = self._layer_writes.get(key)
        if (
            last is not None
            and last[0] == state
            and now - last[1] < WRITE_INTERVAL_SECONDS
        ):
            return
        self._layer_writes.pop(key, None)
        if len(self._layer_writes) >= CACHE_MAX_ENTRIES:
            self._layer_writes.pop(next(iter(self._layer_writes)))
        self._layer_writes[key] = (state, now)
        try:
            await self._db.fetch(
                self._sql.layer_state, key, state, NO_LONGER_OFFERED_BY_THE_SERVER
            )
        except Exception as error:  # noqa: BLE001 - never fails the request it follows
            logger.warning(
                "connection.layer_state_failed layer=%s error=%s",
                key,
                type(error).__name__,
            )

    async def store_layer_extent(
        self, layer_id: str, bbox: tuple[float, float, float, float]
    ) -> bool:
        """Stores the layer's extent, the WGS84 box west, south, east, north
        of its service layers, unless it has one: never overwritten, and
        ``updated_at`` stays. False when the layer had one already."""
        row = await self._db.fetchrow(self._sql.store_layer_extent, layer_id, *bbox)
        return row is not None

    # --- stored description ------------------------------------------------

    async def stored_description(self, connection_id: UUID) -> StoredDescription | None:
        """The description stored for a live connection (uncached); None when
        none is stored or the stored JSON no longer validates. Validated in a
        worker thread: a description of thousands of layers would hold the
        event loop."""
        row = await self._db.fetchrow(self._sql.stored_description, connection_id)
        if row is None or row["description"] is None or row["described_at"] is None:
            return None
        try:
            description = await asyncio.to_thread(
                ServiceDescription.model_validate_json, row["description"]
            )
        except ValueError:
            # The error would quote the stored values.
            logger.warning(
                "connection.stored_description_invalid connection=%s", connection_id
            )
            return None
        return StoredDescription(
            description=description,
            described_at=row["described_at"],
            current=bool(row["current"]),
            version=row["version"],
        )

    async def store_description(
        self, connection: ConnectionRecord, description: ServiceDescription
    ) -> bool:
        """Stores the description in its ``for_storage`` form (no key
        parameter, no secret of the sign-in) for the version it was read
        for; False when the row or its entry is deleted, or either has
        changed since. A stored read also says the service was reached
        (``reached_at``, at most once per ``REACHED_WRITE_INTERVAL_SECONDS``);
        that write is bookkeeping, logged and never raised."""
        stored = for_storage(description, secrets=connection.auth.secrets())
        row = await self._db.fetchrow(
            self._sql.store_description,
            connection.id,
            connection.version,
            stored.model_dump_json(),
        )
        if row is None:
            return False
        await self._reached_logged(connection.id, self._health_of(connection.id))
        return True

    # --- rows --------------------------------------------------------------

    def _record(self, row: Any) -> ConnectionRecord:
        config = _json(row["config"])
        config = config if isinstance(config, dict) else {}
        return ConnectionRecord(
            id=row["id"],
            kind=row["kind"],
            url=row["url"],
            delivery=row["delivery"],
            allow_public=row["allow_public"],
            status=row["status"],
            organization_id=row["organization_id"],
            deleted=row["deleted"],
            auth=self._auth(row, config),
            config=config,
            version=row["version"],
            auth_kind=row["auth_kind"] or "none",
            entry_id=row["entry_id"],
        )

    def _auth(self, row: Any, config: dict[str, Any]) -> UpstreamAuth:
        """The decrypted sign-in for the host of the entry it was saved on
        (``entry_url``: the row's own address for a connection that is no
        entry's service), so it signs only requests to that host whatever
        address a service row holds. A sign-in the configured keys cannot
        open signs nothing: the service then refuses reading its
        capabilities and the connection shows that it needs its sign-in
        again (``auth_kind`` keeps the row's kind)."""
        host = service_host(row["entry_url"]) or ""
        kind = row["auth_kind"]
        if kind not in ("basic", "api_key"):
            return UpstreamAuth(kind="none", host=host)
        try:
            box = self._secret_box()
            token = row["secret_encrypted"]
            if box is None or not token:
                raise CredentialsUnreadable()
            values = box.decrypt(token)
        except (CredentialsUnreadable, ValueError) as error:
            logger.error(
                "connection.sign_in_unreadable connection=%s error=%s",
                row["id"],
                type(error).__name__,
            )
            return UpstreamAuth(kind="none", host=host)
        if kind == "basic":
            return UpstreamAuth(
                kind="basic",
                host=host,
                username=values.get("username"),
                password=values.get("password"),
            )
        key_in = config.get("api_key_in")
        key_name = config.get("api_key_name")
        return UpstreamAuth(
            kind="api_key",
            host=host,
            key=values.get("key"),
            key_in="header" if key_in == "header" else "query",
            key_name=key_name if isinstance(key_name, str) and key_name else "apikey",
        )

    def _layer(self, key: str, row: Any) -> LayerConnection | None:
        data = _json(row["resource"])
        try:
            if not isinstance(data, dict):
                raise ValueError("a resource is an object")
            resource = parse_resource(row["kind"], data)
        except ValueError:
            # The error would quote the stored values.
            logger.warning("connection.layer_resource_invalid layer=%s", key)
            return None
        return LayerConnection(
            layer_id=key,
            deleted=row["layer_deleted"],
            connection=self._record(row),
            resource=resource,
            state=row["state"],
            owner_id=row["owner_id"],
            owner_organization_id=row["owner_organization_id"],
        )


connection_store = ConnectionStore(layer_service)
