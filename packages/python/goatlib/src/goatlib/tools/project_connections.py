"""Saved connections in a project import (connections spec section 12).

An archive with `connections.json` lists the connections its layers draw
from and each layer's link; an archive written before connections (format
1.1, or 1.2 before connections shipped) has none, and its raster layers still
carry their service keys in `other_properties`.

An archive is untrusted input. Every connection and link is checked here,
before anything is written, by the rules core applies when a connection or a
connection layer is created; the rules both sides need come from
`goatlib.connections.resources`, so they cannot drift apart. Whatever does not
pass leaves its layer unlinked and never fails the import: Postgres refuses a
NUL character in text and jsonb, so such a value must not reach a statement
inside the import's transaction. Log lines name ids only (pydantic's messages
quote the input).

`project_import` calls `load_connection_index` before its transaction, then
for each layer `connection_source` and, after the layer row,
`insert_connection_layer`, all on the transaction's connection.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import ValidationError

from goatlib.connections.address import host_of, normalize_address, one_subdomain
from goatlib.connections.resources import (
    CONNECTION_NAME_MAX,
    LEGEND_URLS_MAX,
    OFFERED_STYLES_MAX,
    RESOURCE_MODELS,
    STYLE_TEXT_MAX,
    is_plain,
    legacy_connection_name,
    legacy_legend_urls,
    names_one_service_layer,
    parse_resource,
    resource_from_legacy,
    styles_from_legacy,
    valid_connection_config,
    web_legend_url,
)
from goatlib.tools.project_schemas import (
    ExportConnection,
    ExportConnectionLayer,
    ExportLayerMetadata,
)

logger = logging.getLogger(__name__)

# Core's `ConnectionKind`, `Delivery` and `AuthKind`.
_CONNECTION_KINDS = frozenset(RESOURCE_MODELS)
_DELIVERIES = frozenset({"browser", "server"})
_AUTH_KINDS = frozenset({"none", "basic", "api_key"})
#: A link's state as exported, and as it is imported: the connection is live
#: (it was found or created), so a link that said its source was missing
#: draws again.
_IMPORTED_STATES = {
    "ok": "ok",
    "no_longer_offered": "no_longer_offered",
    "source_missing": "ok",
}
#: What an archive before connections draws from a service whatever its
#: address; a COG only when it is not on GOAT's own storage (core's
#: `drawn_from_a_service`).
_SERVICE_DATA_TYPES = frozenset({"wms", "wmts", "xyz"})
# Core's `URL_MAX_LENGTH`.
_URL_MAX = 4096


def _service_address(value: Any) -> str | None:
    """The address without surrounding blanks when core would store it for a
    connection or a layer: core's `check_service_url` (http or https, a host,
    a numeric port if any, no control character), at most 4096 characters,
    and `has_userinfo` (no user name and password in it); else None. An XYZ
    template is read with its subdomain placeholder filled (`one_subdomain`),
    as core reads it."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url or len(url) > _URL_MAX or not is_plain(url):
        return None
    try:
        parts = urlsplit(one_subdomain(url))
        host = parts.hostname
        parts.port  # noqa: B018 - raises for a port that is not a number
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    return url


def _loggable(value: Any, position: int) -> str:
    """An archive id for a log line when it is a UUID, else its position:
    an archive's text never reaches a log as it is."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return f"#{position}"


def goat_storage_hosts(settings: Any) -> frozenset[str]:
    """The hosts this instance serves its own files from, as a tools worker
    knows them: the S3 endpoint and its public address. A COG there is
    GOAT's data, not a service to connect to. (Core also counts its asset
    hosts; a worker has no setting for those.)"""
    bases = (
        getattr(settings, "s3_public_endpoint_url", None),
        getattr(settings, "s3_endpoint_url", None),
    )
    return frozenset(
        host
        for host in (host_of(base) for base in bases if isinstance(base, str) and base)
        if host
    )


# --- checks, before anything is written --------------------------------------


@dataclass(frozen=True)
class ImportedConnection:
    """An archive's connection that passed the checks: what the import
    reuses or creates. Never a sign-in or a stored description."""

    kind: str
    name: str
    #: The address as exported, without surrounding blanks.
    url: str
    #: `normalize_address(kind, url)`: what a connection is matched by.
    address: str
    host: str
    config: dict[str, Any]
    delivery: str
    auth_kind: str


def imported_connection(entry: Any) -> ImportedConnection | None:
    """The connection an archive entry describes, or None when core would
    not store it.

    The rules applied are core's for a new connection: the kind, delivery and
    sign-in kind of `ConnectionKind`, `Delivery` and `AuthKind`; the address
    as `check_service_url` and `has_userinfo` take it (http or https, a host,
    a numeric port if any, no user name and password, no control character,
    at most 4096 characters); a name of 1 to 255 characters without control
    characters (`ConnectionCreate.name`); settings `ConnectionConfig` stores
    (`valid_connection_config`); and from `prepare_source`, that a COG has no
    sign-in and that a sign-in makes the connection server delivered.

    No sign-in travels, so the rules about one (https unless the host is one
    of CONNECTION_PRIVATE_HOSTS, the secrets key, where an API key travels
    and that it is not in the address) run when an editor adds the sign-in
    through apply, which checks the stored address with them. Fields beyond
    the exported ones are not read.
    """
    try:
        connection = ExportConnection.model_validate(entry)
    except ValidationError:
        return None
    url = _service_address(connection.url)
    if (
        url is None
        or connection.kind not in _CONNECTION_KINDS
        or connection.delivery not in _DELIVERIES
        or connection.auth_kind not in _AUTH_KINDS
        or (connection.auth_kind != "none" and connection.kind == "cog")
        or not 0 < len(connection.name) <= CONNECTION_NAME_MAX
        or not is_plain(connection.name)
        or not valid_connection_config(connection.config)
    ):
        return None
    host = host_of(url)
    try:
        address = normalize_address(connection.kind, url)
    except ValueError:
        return None
    if not host:
        return None
    return ImportedConnection(
        kind=connection.kind,
        name=connection.name,
        url=url,
        address=address,
        host=host,
        config=dict(connection.config),
        delivery="server" if connection.auth_kind != "none" else connection.delivery,
        auth_kind=connection.auth_kind,
    )


@dataclass(frozen=True)
class Placement:
    """Where an imported connection layer keeps its source, as core's
    `place_layer_source` decides it: `url` on the layer row (browser
    delivery only), the rest on its `connection_layer` row."""

    url: str | None
    #: The validated resource, `model_dump(exclude_none=True)`.
    resource: dict[str, Any]
    #: Browser delivery only; the gateway builds server delivered legends.
    legend_urls: list[str] | None
    #: For a resource naming one service layer, else None.
    styles: list[dict[str, Any]] | None


def _legend_urls(values: Any) -> list[str] | None:
    """The legend URLs a browser may load, at most `LEGEND_URLS_MAX`."""
    if not isinstance(values, list):
        return None
    return [url for url in values if web_legend_url(url)][:LEGEND_URLS_MAX]


def _offered_styles(entries: Any, server: bool) -> list[dict[str, Any]] | None:
    """The styles a service offers, `{name, title, legend_url}`: the entries
    within core's bounds (`OfferedStyle`), `legend_url` only for browser
    delivery and only when a browser may load it. None when none is left."""
    if not isinstance(entries, list):
        return None
    styles: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        name, title = entry.get("name"), entry.get("title")
        if not isinstance(name, str) or not name or len(name) > STYLE_TEXT_MAX:
            continue
        if title is not None and (
            not isinstance(title, str) or len(title) > STYLE_TEXT_MAX
        ):
            continue
        legend_url = None if server else web_legend_url(entry.get("legend_url"))
        styles.append({"name": name, "title": title, "legend_url": legend_url})
    return styles[:OFFERED_STYLES_MAX] or None


def place_link(
    connection: ImportedConnection,
    layer: ExportLayerMetadata,
    link: ExportConnectionLayer,
) -> Placement | None:
    """Where the layer's source goes when it is drawn from `connection`, or
    None when core's `place_layer_source` would refuse it: an unknown state,
    a control character, a resource that does not validate for the
    connection's kind, a raster whose data type is not the kind, or a browser
    delivered raster without an address of its own.

    A server delivered layer keeps no address or legend of its own (the
    gateway builds them; whatever the archive says there is dropped unread).
    A WFS link belongs to a feature layer, the copy of the service's features.
    """
    if link.state not in _IMPORTED_STATES or not is_plain(
        link.resource, link.legend_urls, link.styles
    ):
        return None
    try:
        resource = parse_resource(connection.kind, link.resource)
    except ValueError:
        return None
    resource_data = resource.model_dump(mode="json", exclude_none=True)
    if connection.kind == "wfs":
        if layer.type != "feature" or not is_plain(layer.url):
            return None
        return Placement(
            url=layer.url, resource=resource_data, legend_urls=None, styles=None
        )
    if layer.type != "raster" or layer.data_type != connection.kind:
        return None
    server = connection.delivery == "server"
    url = None if server else _service_address(layer.url)
    if not server and url is None:
        return None
    return Placement(
        url=url,
        resource=resource_data,
        legend_urls=None if server else _legend_urls(link.legend_urls),
        styles=(
            _offered_styles(link.styles, server)
            if names_one_service_layer(resource)
            else None
        ),
    )


@dataclass(frozen=True)
class LegacySource:
    """The browser connection and placement of a raster layer from an
    archive written before connections."""

    kind: str
    #: `normalize_address(kind, url)`: what the connection stores and is
    #: matched by.
    address: str
    host: str
    placement: Placement


def drawn_from_a_service(
    layer: ExportLayerMetadata, storage_hosts: frozenset[str]
) -> bool:
    """Whether a layer of an archive before connections is drawn from a
    service (core's `drawn_from_a_service`): a WMS, WMTS or XYZ raster with
    an address, or a COG whose host is not GOAT's own storage."""
    if layer.type != "raster" or not layer.url:
        return False
    if layer.data_type in _SERVICE_DATA_TYPES:
        return True
    return layer.data_type == "cog" and host_of(layer.url) not in storage_hosts


def legacy_source(
    layer: ExportLayerMetadata, storage_hosts: frozenset[str]
) -> LegacySource | None:
    """What a raster layer of an archive before connections is drawn from,
    as core's compatibility placement (`place_legacy_source`) reads it: a
    browser connection for its address, the resource `resource_from_legacy`
    reads, the legend URLs `legacy_legend_urls` keeps and the styles of
    `service_styles`.

    None when the layer stays as it is: not drawn from a service, or nothing
    a connection can hold is in it (no service layer, a control character, an
    address urllib rejects or with a user name)."""
    if not drawn_from_a_service(layer, storage_hosts):
        return None
    kind, url = str(layer.data_type), str(layer.url)
    host = host_of(url)
    if _service_address(url) is None or not host:
        return None
    other_properties = layer.other_properties or {}
    try:
        resource = resource_from_legacy(kind, url, other_properties)
        address = normalize_address(kind, url)
    except ValueError:
        return None
    resource_data = resource.model_dump(mode="json", exclude_none=True)
    legend_urls = legacy_legend_urls(other_properties)
    styles = styles_from_legacy(other_properties)
    if not is_plain(resource_data, styles):
        return None
    return LegacySource(
        kind=kind,
        address=address,
        host=host,
        placement=Placement(
            url=url,
            resource=resource_data,
            legend_urls=legend_urls,
            styles=(
                _offered_styles(styles, server=False)
                if names_one_service_layer(resource)
                else None
            ),
        ),
    )


@dataclass(frozen=True)
class ConnectionIndex:
    """`connections.json` as the import reads it: the connections that pass
    the checks by their archive id, the links by archive layer id."""

    connections: dict[str, ImportedConnection]
    links: dict[str, ExportConnectionLayer]


def load_connection_index(archive_dir: Path) -> ConnectionIndex | None:
    """The archive's connections and links; None for an archive written
    before connections (no `connections.json`). An entry that does not pass
    the checks is left out (logged), so its layers are imported unlinked."""
    path = archive_dir / "connections.json"
    if not path.exists():
        return None
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, dict):
        data = {}
    connections: dict[str, ImportedConnection] = {}
    entries = data.get("connections")
    for position, entry in enumerate(entries if isinstance(entries, list) else []):
        imported = imported_connection(entry)
        archive_id = entry.get("id") if isinstance(entry, dict) else None
        if imported is None or not isinstance(archive_id, str):
            logger.warning(
                "Connection %s of the archive does not pass the checks; its "
                "layers are imported unlinked",
                _loggable(archive_id, position),
            )
            continue
        connections.setdefault(archive_id, imported)
    links: dict[str, ExportConnectionLayer] = {}
    entries = data.get("connection_layers")
    for position, entry in enumerate(entries if isinstance(entries, list) else []):
        try:
            link = ExportConnectionLayer.model_validate(entry)
        except ValidationError:
            layer_id = entry.get("layer_id") if isinstance(entry, dict) else None
            logger.warning(
                "The link of layer %s does not pass the checks; the layer is "
                "imported unlinked",
                _loggable(layer_id, position),
            )
            continue
        links.setdefault(link.layer_id, link)
    return ConnectionIndex(connections=connections, links=links)


# --- finding or creating the connections, inside the transaction -------------


class ConnectionTargets:
    """The connections the imported layers are linked to, found or created
    inside the import's transaction, each looked up once.

    Reuse: the oldest live connection the importer can read, with the same
    normalised address, kind, sign-in kind and delivery, one in the target
    space first (delivery too: a browser layer has an address of its own, a
    server delivered one has none). An archive before connections reuses
    only browser connections without sign-in in the target space, as core's
    `crud_connection.find_or_create_browser` does for an old client's layer.

    Creation: owned by the importer, in the target space, without a sign-in
    or stored description, status `needs_sign_in` when it has a sign-in kind,
    else `unknown`; filed by core's rule (`find_or_create_browser`): the
    space's `home` folder when the importer may write it, else the target
    folder, which they may write, so they can edit what the import made. A
    server delivered connection is created even when this instance has no
    CONNECTION_SECRETS_KEY; it cannot draw until the key is set and an
    editor enters its sign-in (core refuses to create one by hand then).
    """

    def __init__(
        self,
        conn: Any,
        schema: str,
        *,
        user_id: uuid.UUID,
        space_id: uuid.UUID | None,
        folder_id: uuid.UUID,
    ) -> None:
        self.conn = conn
        self.schema = schema
        self.user_id = user_id
        self.space_id = space_id
        self.folder_id = folder_id
        self._found: dict[tuple[str, ...], uuid.UUID | None] = {}
        self._filed_in: uuid.UUID | None = None

    async def for_archive(self, connection: ImportedConnection) -> uuid.UUID | None:
        """The connection a layer of the archive's `connection` is linked to;
        None when none can be created (a target folder without a space)."""
        key = (
            "archive",
            connection.kind,
            connection.auth_kind,
            connection.delivery,
            connection.address,
        )
        if key not in self._found:
            self._found[key] = await self._readable(
                connection.kind,
                connection.auth_kind,
                connection.delivery,
                connection.address,
                connection.host,
                same_space=False,
            ) or await self._create(
                kind=connection.kind,
                name=connection.name,
                url=connection.url,
                config=connection.config,
                delivery=connection.delivery,
                auth_kind=connection.auth_kind,
            )
        return self._found[key]

    async def for_legacy(self, source: LegacySource) -> uuid.UUID | None:
        """The browser connection without sign-in a layer of an archive
        before connections is drawn from (`find_or_create_browser` in SQL):
        one in the target space the importer can read, else a new one named
        "<host> (<KIND>)" storing the normalised address."""
        key = ("legacy", source.kind, source.address)
        if key not in self._found:
            self._found[key] = await self._readable(
                source.kind,
                "none",
                "browser",
                source.address,
                source.host,
                same_space=True,
            ) or await self._create(
                kind=source.kind,
                name=legacy_connection_name(
                    host_of(one_subdomain(source.address)) or source.host, source.kind
                ),
                url=source.address,
                config={},
                delivery="browser",
                auth_kind="none",
            )
        return self._found[key]

    async def _readable(
        self,
        kind: str,
        auth_kind: str,
        delivery: str,
        address: str,
        host: str,
        *,
        same_space: bool,
    ) -> uuid.UUID | None:
        """The oldest live connection the importer can read that matches,
        one in the target space first. The host narrows the rows before
        `can` runs; the address is compared normalised, so an address
        urllib rejects matches nothing."""
        if same_space and self.space_id is None:
            return None
        rows = await self.conn.fetch(
            f"""
            WITH candidates AS MATERIALIZED (
                SELECT c.id, c.url, c.space_id, c.created_at
                FROM {self.schema}.connection c
                WHERE c.kind = $1 AND c.auth_kind = $2 AND c.delivery = $3
                  AND c.deleted_at IS NULL
                  AND strpos(lower(c.url), $4) > 0
                  AND (NOT $5 OR c.space_id = $6)
            )
            SELECT id, url FROM candidates
            WHERE COALESCE({self.schema}.can('connection', id, $7, 'read'), FALSE)
            ORDER BY space_id IS NOT DISTINCT FROM $6 DESC, created_at, id
            """,
            kind,
            auth_kind,
            delivery,
            host,
            same_space,
            self.space_id,
            self.user_id,
        )
        for row in rows:
            try:
                if normalize_address(kind, row["url"]) == address:
                    return uuid.UUID(str(row["id"]))
            except ValueError:
                continue
        return None

    async def _folder(self) -> uuid.UUID:
        """Where a new connection is filed: the space's `home` folder (made
        for a member when missing, like core's `ensure_root_folder`) if the
        importer may write it, else the target folder (core's
        `find_or_create_browser` rule)."""
        if self._filed_in is not None:
            return self._filed_in
        home_sql = (
            f"SELECT id FROM {self.schema}.folder WHERE space_id = $1 "
            "AND parent_id IS NULL AND name = 'home' AND deleted_at IS NULL"
        )
        home = await self.conn.fetchval(home_sql, self.space_id)
        rank = (
            await self.conn.fetchval(
                f"SELECT {self.schema}.space_rank($1, $2)",
                self.space_id,
                self.user_id,
            )
            if home is None
            else 0
        )
        if (rank or 0) > 0:
            await self.conn.execute(
                f"""
                INSERT INTO {self.schema}.folder (name, space_id, parent_id, updated_at)
                VALUES ('home', $1, NULL, NOW())
                ON CONFLICT (space_id, name) WHERE parent_id IS NULL AND deleted_at IS NULL
                DO NOTHING
                """,
                self.space_id,
            )
            home = await self.conn.fetchval(home_sql, self.space_id)
        writable = home is not None and await self.conn.fetchval(
            f"SELECT COALESCE({self.schema}.can('folder', $1, $2, 'write'), FALSE)",
            home,
            self.user_id,
        )
        self._filed_in = home if writable else self.folder_id
        return self._filed_in

    async def _create(
        self,
        *,
        kind: str,
        name: str,
        url: str,
        config: dict[str, Any],
        delivery: str,
        auth_kind: str,
    ) -> uuid.UUID | None:
        if self.space_id is None:
            return None
        connection_id = uuid4()
        await self.conn.execute(
            f"""
            INSERT INTO {self.schema}.connection
                (id, name, kind, url, config, delivery, auth_kind, status,
                 user_id, space_id, folder_id, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, NOW())
            """,
            connection_id,
            name,
            kind,
            url,
            config,
            delivery,
            auth_kind,
            "needs_sign_in" if auth_kind != "none" else "unknown",
            self.user_id,
            self.space_id,
            await self._folder(),
        )
        logger.info(
            "Connection %s created for imported layers in space %s",
            connection_id,
            self.space_id,
        )
        return connection_id


@dataclass(frozen=True)
class LinkedSource:
    """An imported layer's connection, where its source goes, and the
    state its link starts in."""

    connection_id: uuid.UUID
    placement: Placement
    state: str


async def connection_source(
    layer: ExportLayerMetadata,
    index: ConnectionIndex | None,
    targets: ConnectionTargets,
    storage_hosts: frozenset[str],
) -> LinkedSource | None:
    """The connection an imported layer is linked to; None to import it
    unlinked, as exported (every such layer is logged by its id).

    With `connections.json`, the layer's exported link, when it and its
    connection pass the checks. Without it, core's compatibility placement of
    a raster drawn from a service. A connection is looked up or created only
    for a link that passed, so nothing is written for one that did not.
    """
    if index is None:
        if not drawn_from_a_service(layer, storage_hosts):
            return None
        legacy = legacy_source(layer, storage_hosts)
        if legacy is None:
            logger.warning(
                "Layer %s is imported unlinked: no connection can hold its "
                "source, so it keeps its service keys",
                layer.id,
            )
            return None
        connection_id = await targets.for_legacy(legacy)
        if connection_id is None:
            logger.warning(
                "Layer %s is imported unlinked: the target folder has no space "
                "to create its connection in",
                layer.id,
            )
            return None
        return LinkedSource(connection_id, legacy.placement, "ok")
    link = index.links.get(layer.id)
    if link is None:
        return None
    connection = (
        index.connections.get(link.connection_id) if link.connection_id else None
    )
    if connection is None:
        logger.warning(
            "Layer %s is imported unlinked: its connection is not in the "
            "archive or does not pass the checks",
            layer.id,
        )
        return None
    placement = place_link(connection, layer, link)
    if placement is None:
        logger.warning(
            "Layer %s is imported unlinked: its link does not pass the checks",
            layer.id,
        )
        return None
    connection_id = await targets.for_archive(connection)
    if connection_id is None:
        logger.warning(
            "Layer %s is imported unlinked: the target folder has no space to "
            "create its connection in",
            layer.id,
        )
        return None
    return LinkedSource(connection_id, placement, _IMPORTED_STATES[link.state])


async def insert_connection_layer(
    conn: Any, schema: str, layer_id: uuid.UUID, source: LinkedSource
) -> None:
    """The imported layer's `connection_layer` row (core's
    `write_connection_layer` for a new layer)."""
    await conn.execute(
        f"""
        INSERT INTO {schema}.connection_layer
            (layer_id, connection_id, resource, legend_urls, styles, state,
             updated_at)
        VALUES ($1, $2, $3, $4, $5, $6, NOW())
        """,
        layer_id,
        source.connection_id,
        source.placement.resource,
        source.placement.legend_urls,
        source.placement.styles,
        source.state,
    )
