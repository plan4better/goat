"""Saved connections backfill: every layer drawn from an external service is
linked to a connection, and the service keys leave `other_properties`
(connections spec 11.2).

A layer is a candidate when it is live, has an owner, is not a catalog layer,
has no `connection_layer` row yet, and is a WMS, WMTS or XYZ raster, a COG
outside GOAT's own storage, or a WFS copy that names its service
(`other_properties.url`). Candidates are grouped by space, owner, kind and
normalised address; each group gets one connection (browser delivery, no
sign-in, status unknown, `config.backfilled`) in its space's `home` folder,
and each layer a `connection_layer` row with the resource its fields describe
(empty for a WMTS url whose path is a z/x/y tile template: a direct address).
A connection is Restricted when any of its layers is (itself, by a folder on
its chain or by a bundle), because its address would otherwise be readable by
every member of the space; a reused one becomes Restricted when a newly
linked layer needs it, and never goes back. The service keys then leave the
`other_properties` of the layer and of every `layer_project` row of it.

A linked WMS layer's GetMap template then asks for 512 px images where it
asked for 256 (its one WIDTH and one HEIGHT, in any case, both exactly 256),
as a template built from a connection does: the web draws a template at the
size its WIDTH names, and one 512 px image covers four 256 px ones. Nothing
else in `layer.url` changes, and no other layer's url changes. Published
snapshots keep their 256 px templates, which draw correctly at that size
until the project is published again.

Everything is read and checked before anything is written, so a row that
cannot be linked (an address a connection cannot hold, a resource that does
not validate, a control character in a value that would be written, no owner
or space) is skipped and counted and never fails the migration half-way.

The moved key/value pairs are copied jsonb to jsonb into
`connection_backfill_moved` first, which `downgrade` merges back, so every
`other_properties` comes back as Postgres stored it; the downgrade turns the
WMS templates of the backfilled connections' layers from 512 px back to 256
(also one a user added through such a connection later, harmless since the
size is read from WIDTH), removes those connections' layer rows, and the
connections themselves unless a user has since given one a sign-in. A second
run reuses the backfilled connections, skips linked layers and never moves a
row's keys or resizes a template twice. A later revision drops the backup
table.

The service keys, the styles mapping, the address rule and the image sizes
are frozen copies of what goatlib and core do at this revision: a migration
keeps doing what it did when it was written.

Revision ID: 0027_connection_backfill
Revises: 0026_connections
"""

import collections
import json
import logging
import re
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from core.core.config import settings
from goatlib.connections.address import host_of, normalize_address, one_subdomain
from goatlib.connections.resources import parse_resource, resource_from_legacy
from sqlalchemy.dialects.postgresql import JSONB

_ALEMBIC_DIR = str(Path(__file__).resolve().parents[1])
if _ALEMBIC_DIR not in sys.path:
    sys.path.append(_ALEMBIC_DIR)

import helpers as h  # noqa: E402

revision = "0027_connection_backfill"
down_revision = "0026_connections"
branch_labels = None
depends_on = None

S = settings.SCHEMA
BACKUP = "connection_backfill_moved"

#: The keys of `other_properties` a connection holds instead (goatlib's
#: `SERVICE_KEYS` at this revision).
SERVICE_KEYS = (
    "url",
    "layers",
    "srs",
    "width",
    "height",
    "legend_urls",
    "service_styles",
)
#: The bounds of the offered styles (goatlib's resources module at this revision).
STYLE_TEXT_MAX = 255
STYLE_LEGEND_URL_MAX = 4096
OFFERED_STYLES_MAX = 50
#: C0 control characters and DEL: Postgres refuses NUL in text and jsonb, and
#: the connection API refuses all of them.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
#: The data types of the raster layers drawn from a service whatever their address.
_SERVICE_RASTERS = ("wms", "wmts", "xyz")
#: A WMTS url whose path holds one of these is a direct tile template: its
#: resource is empty, whatever `other_properties.layers` names.
_TILE_TEMPLATES = ("{z}/{x}/{y}", "{z}/{x}/{-y}")
#: The width and height of the images a WMS template built from a connection
#: asks for (goatlib's `TILE_SIZE` at this revision), and of those every
#: template stored before asked for.
_TILE_SIZE = "512"
_OLD_TILE_SIZE = "256"
_SIZE_PARAMS = ("height", "width")

#: The order of the summary line's counts.
COUNTS = (
    "layers_linked",
    "connections_created",
    "connections_reused",
    "connections_restricted",
    "layers_cleaned",
    "links_cleaned",
    "wms_tiles_512",
    "skipped_storage_cogs",
    "skipped_orphans",
    "skipped_addresses",
    "skipped_resources",
)

log = logging.getLogger("alembic.runtime.migration")


def _rows(sql: str, **params: Any) -> list[Any]:
    return list(op.get_bind().execute(sa.text(sql), params))


def _strings(value: Any) -> Iterator[str]:
    """Every string in a JSON-like value, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _plain(*values: Any) -> bool:
    """Whether no string in the values holds a control character."""
    return not any(
        _CONTROL_CHARACTERS.search(string)
        for value in values
        for string in _strings(value)
    )


def _object(value: Any) -> dict[str, Any]:
    """A jsonb value as the driver decoded it, as a dict. Only a jsonb object
    is one: JSON null, an array or a scalar is {}, a jsonb string included
    (also one whose text is JSON), as the key move in SQL sees them."""
    return value if isinstance(value, dict) else {}


def _moved(other_properties: dict[str, Any]) -> dict[str, Any]:
    return {
        key: other_properties[key] for key in SERVICE_KEYS if key in other_properties
    }


def _service_address(kind: str, address: Any) -> str | None:
    """The normalised address a connection of `kind` holds for this one, or
    None when a connection cannot hold it: not text, a control character, an
    address urllib refuses, not http or https, no host, a port that is not a
    number, or a user name and password (core's `check_service_url` and
    `find_or_create_browser` at this revision). An XYZ template is read with
    its subdomain placeholder filled (`one_subdomain`), as core reads it, so a
    `{switch:a,b}` list in the host is linked; the normalised address keeps
    the placeholder."""
    if not isinstance(address, str):
        return None
    address = address.strip()
    if not address or _CONTROL_CHARACTERS.search(address):
        return None
    try:
        parts = urlsplit(one_subdomain(address))
        host = parts.hostname
        parts.port  # noqa: B018 - raises for a port that is not a number
        normalized = normalize_address(kind, address)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    if not host_of(one_subdomain(normalized)):
        return None
    return normalized


def _direct_tiles(kind: str, url: Any) -> bool:
    """Whether a WMTS layer's url is a z/x/y tile template (in its path, not
    a KVP GetTile query): a direct address with an empty resource."""
    if kind != "wmts" or not isinstance(url, str):
        return False
    path = url.split("?", 1)[0]
    return any(template in path for template in _TILE_TEMPLATES)


def _resized(url: Any, old: str, new: str) -> str | None:
    """A WMS template asking for `new` px images where it asks for `old`: its
    query holds one WIDTH and one HEIGHT (any case), both exactly `old`. The
    names, every other parameter and their order stay as they are, nothing
    is decoded or encoded; None for any other url."""
    if not isinstance(url, str) or "?" not in url:
        return None
    base, query = url.split("?", 1)
    parts = query.split("&")
    sizes = [
        index
        for index, part in enumerate(parts)
        if part.partition("=")[0].lower() in _SIZE_PARAMS
    ]
    names = sorted(parts[index].partition("=")[0].lower() for index in sizes)
    if names != list(_SIZE_PARAMS):
        return None
    if any(parts[index].partition("=")[2] != old for index in sizes):
        return None
    for index in sizes:
        parts[index] = f"{parts[index].partition('=')[0]}={new}"
    return f"{base}?{'&'.join(parts)}"


def _legend_urls(other_properties: dict[str, Any]) -> list[str] | None:
    """`other_properties.legend_urls`: its strings, None when it is no list."""
    value = other_properties.get("legend_urls")
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str)]


def _text(value: object, limit: int) -> str | None:
    return value if isinstance(value, str) and len(value) <= limit else None


def _styles(other_properties: dict[str, Any]) -> list[dict[str, Any]] | None:
    """`other_properties.service_styles` (`{name, title, legendUrl}`, as the
    web stored them) as a connection layer keeps them (`{name, title,
    legend_url}`), in order; goatlib's `styles_from_legacy` at this revision.
    An entry without a name, or over a bound, is left out; None when none is
    left."""
    entries = other_properties.get("service_styles")
    if not isinstance(entries, list):
        return None
    styles: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        name, title, legend_url = (
            entry.get("name"),
            entry.get("title"),
            entry.get("legendUrl"),
        )
        if not isinstance(name, str) or not name or len(name) > STYLE_TEXT_MAX:
            continue
        if isinstance(title, str) and len(title) > STYLE_TEXT_MAX:
            continue
        if isinstance(legend_url, str) and len(legend_url) > STYLE_LEGEND_URL_MAX:
            continue
        styles.append(
            {
                "name": name,
                "title": _text(title, STYLE_TEXT_MAX),
                "legend_url": _text(legend_url, STYLE_LEGEND_URL_MAX),
            }
        )
    return styles[:OFFERED_STYLES_MAX] or None


@dataclass(frozen=True)
class _Group:
    space_id: UUID
    user_id: UUID
    kind: str
    url: str


@dataclass(frozen=True)
class _Link:
    layer_id: UUID
    created_at: datetime
    resource: dict[str, Any]
    legend_urls: list[str] | None
    styles: list[dict[str, Any]] | None
    #: Restricted (D9) itself, by a folder on its chain or by a bundle holding it.
    restricted: bool
    #: The layer's url as read, and the url asking for 512 px images that
    #: replaces it: None but for a WMS template asking for 256 px.
    url: str | None = None
    url_512: str | None = None


def _candidates() -> list[Any]:
    return _rows(
        f"""SELECT l.id, l.user_id, l.space_id, l.data_type, l.url,
                   l.other_properties, l.created_at,
                   u.id IS NOT NULL AS has_owner, s.id IS NOT NULL AS has_space
            FROM {S}.layer l
            LEFT JOIN {S}."user" u ON u.id = l.user_id
            LEFT JOIN {S}.space s ON s.id = l.space_id
            WHERE l.deleted_at IS NULL
              AND l.user_id IS NOT NULL
              AND l.catalog_external_uid IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM {S}.connection_layer cl WHERE cl.layer_id = l.id
              )
              AND (
                  (l.type = 'raster' AND l.data_type = ANY(CAST(:rasters AS text[])))
                  OR l.data_type = 'cog'
                  OR (
                      l.data_type = 'wfs'
                      AND jsonb_typeof(l.other_properties) = 'object'
                      AND l.other_properties ? 'url'
                  )
              )
            ORDER BY l.created_at, l.id""",
        rasters=list(_SERVICE_RASTERS),
    )


def _link_properties(layer_ids: list[UUID]) -> dict[UUID, list[dict[str, Any]]]:
    """The `other_properties` of every project layer of these layers."""
    found: dict[UUID, list[dict[str, Any]]] = collections.defaultdict(list)
    if not layer_ids:
        return found
    for row in _rows(
        f"SELECT layer_id, other_properties FROM {S}.layer_project "
        "WHERE layer_id = ANY(CAST(:ids AS uuid[]))",
        ids=layer_ids,
    ):
        found[row.layer_id].append(_object(row.other_properties))
    return found


def _restricted_layers(layer_ids: list[UUID]) -> set[UUID]:
    """The layers Restricted (D9) applies to: the layer itself, a folder on
    its chain, or a bundle holding it or a folder on that bundle's chain (the
    rule `restricted_applies` follows at this revision). Read from the
    columns, not through the authz functions, which may be missing or older
    while migrations run. Folder chains are walked to at most 32 levels, so a
    cycle cannot loop."""
    if not layer_ids:
        return set()
    bundles = ""
    if h.table_exists("bundle_layer", S) and h.table_exists("bundle", S):
        bundles = f"""
            UNION ALL
            SELECT bl.layer_id, b.folder_id, b.restricted, 0
            FROM {S}.bundle_layer bl JOIN {S}.bundle b ON b.id = bl.bundle_id
            WHERE bl.layer_id = ANY(CAST(:ids AS uuid[]))"""
    return {
        row.layer_id
        for row in _rows(
            f"""WITH RECURSIVE chain (layer_id, folder_id, restricted, depth) AS (
                    SELECT l.id, l.folder_id, l.restricted, 0
                    FROM {S}.layer l
                    WHERE l.id = ANY(CAST(:ids AS uuid[])){bundles}
                    UNION ALL
                    SELECT c.layer_id, f.parent_id, f.restricted, c.depth + 1
                    FROM chain c JOIN {S}.folder f ON f.id = c.folder_id
                    WHERE c.depth < 32
                )
                SELECT DISTINCT layer_id FROM chain WHERE restricted""",
            ids=layer_ids,
        )
    }


def _plan(
    rows: list[Any], counts: collections.Counter[str]
) -> dict[_Group, list[_Link]]:
    """The links to write, by connection; every skip counted. Writes nothing."""
    storage_hosts = settings.goat_storage_hosts()
    links_of = _link_properties([row.id for row in rows])
    restricted = _restricted_layers([row.id for row in rows])
    groups: dict[_Group, list[_Link]] = collections.defaultdict(list)
    for row in rows:
        kind = row.data_type
        other_properties = _object(row.other_properties)
        if not (row.has_owner and row.has_space):
            counts["skipped_orphans"] += 1
            continue
        if kind == "cog" and (not row.url or host_of(row.url) in storage_hosts):
            # A raster file GOAT serves itself: its data, not a service.
            counts["skipped_storage_cogs"] += 1
            continue
        address = other_properties.get("url") if kind == "wfs" else row.url
        url = _service_address(kind, address)
        if url is None:
            counts["skipped_addresses"] += 1
            continue
        try:
            if _direct_tiles(kind, row.url):
                resource_data: dict[str, Any] = {}
            else:
                resource = resource_from_legacy(kind, row.url, other_properties)
                resource_data = resource.model_dump(mode="json", exclude_none=True)
            parse_resource(kind, resource_data)
        except (ValueError, TypeError):
            counts["skipped_resources"] += 1
            continue
        legend_urls = _legend_urls(other_properties)
        styles = _styles(other_properties)
        moved = [_moved(other_properties)]
        moved += [_moved(props) for props in links_of.get(row.id, [])]
        if not _plain(resource_data, legend_urls, styles, moved):
            counts["skipped_resources"] += 1
            continue
        url_512 = (
            _resized(row.url, _OLD_TILE_SIZE, _TILE_SIZE) if kind == "wms" else None
        )
        groups[_Group(row.space_id, row.user_id, kind, url)].append(
            _Link(
                row.id,
                row.created_at,
                resource_data,
                legend_urls,
                styles,
                row.id in restricted,
                row.url if url_512 is not None else None,
                url_512,
            )
        )
    return groups


def _backfilled() -> dict[_Group, UUID]:
    """The live connections an earlier run made, by group; the oldest wins."""
    found: dict[_Group, UUID] = {}
    for row in _rows(
        f"SELECT id, space_id, user_id, kind, url FROM {S}.connection "
        "WHERE config->>'backfilled' = 'true' AND deleted_at IS NULL "
        "AND space_id IS NOT NULL AND user_id IS NOT NULL "
        "ORDER BY created_at, id"
    ):
        url = _service_address(row.kind, row.url)
        if url is not None:
            found.setdefault(_Group(row.space_id, row.user_id, row.kind, url), row.id)
    return found


def _home_folder(space_id: UUID) -> UUID:
    """The space's live `home` root folder, made the way
    `crud_space.ensure_root_folder` makes it when there is none."""
    op.get_bind().execute(
        sa.text(
            f"INSERT INTO {S}.folder (name, space_id, parent_id, updated_at) "
            "VALUES ('home', :s, NULL, now()) "
            "ON CONFLICT (space_id, name) WHERE parent_id IS NULL "
            "AND deleted_at IS NULL DO NOTHING"
        ),
        {"s": space_id},
    )
    return _rows(
        f"SELECT id FROM {S}.folder WHERE space_id = :s AND parent_id IS NULL "
        "AND name = 'home' AND deleted_at IS NULL",
        s=space_id,
    )[0].id


def _create(group: _Group, links: list[_Link]) -> UUID:
    """A connection for the group, as `find_or_create_browser` names it; it
    dates from the group's oldest layer and was last changed then too.
    Restricted when any of its layers is: its address (query keys included)
    would otherwise be readable by every member of the space."""
    created_at = min(link.created_at for link in links)
    return _rows(
        f"""INSERT INTO {S}.connection
                (name, kind, url, config, delivery, auth_kind, status, restricted,
                 user_id, space_id, folder_id, created_at, updated_at)
            VALUES (:name, :kind, :url, CAST(:config AS jsonb), 'browser', 'none',
                    'unknown', :restricted, :user_id, :space_id, :folder_id,
                    :at, :at)
            RETURNING id""",
        # The host the template's tiles are requested from, never `{switch`.
        name=f"{host_of(one_subdomain(group.url))} ({group.kind.upper()})",
        kind=group.kind,
        url=group.url,
        config=json.dumps({"backfilled": True}),
        restricted=any(link.restricted for link in links),
        user_id=group.user_id,
        space_id=group.space_id,
        folder_id=_home_folder(group.space_id),
        at=created_at,
    )[0].id


def _restrict(connection_id: UUID) -> bool:
    """Make a reused connection Restricted; False when it already was. Never
    the other way round."""
    return bool(
        _rows(
            f"UPDATE {S}.connection SET restricted = true "
            "WHERE id = :id AND NOT restricted RETURNING id",
            id=connection_id,
        )
    )


def _link(link: _Link, connection_id: UUID) -> bool:
    """The layer's `connection_layer` row; False when it already has one."""
    return bool(
        _rows(
            f"""INSERT INTO {S}.connection_layer
                    (layer_id, connection_id, resource, legend_urls, styles,
                     state, updated_at)
                VALUES (:layer_id, :connection_id, CAST(:resource AS jsonb),
                        CAST(:legend_urls AS text[]), CAST(:styles AS jsonb),
                        'ok', now())
                ON CONFLICT (layer_id) DO NOTHING
                RETURNING layer_id""",
            layer_id=link.layer_id,
            connection_id=connection_id,
            resource=json.dumps(link.resource),
            legend_urls=link.legend_urls,
            styles=None if link.styles is None else json.dumps(link.styles),
        )
    )


def _move_keys(table: str, column: str, layer_id: UUID) -> int:
    """Move the service keys out of the `other_properties` of `table`'s rows
    whose `column` is the layer: the pairs go into the backup table first,
    jsonb to jsonb, and a row that already has a backup row is left alone.
    The number of rows changed."""
    return len(
        _rows(
            f"""WITH moved AS (
                    INSERT INTO {S}.{BACKUP} (table_name, row_id, moved)
                    SELECT CAST(:table_name AS text), x.id::text,
                           (SELECT jsonb_object_agg(e.key, e.value)
                            FROM jsonb_each(x.other_properties) e
                            WHERE e.key = ANY(CAST(:keys AS text[])))
                    FROM {S}.{table} x
                    WHERE x.{column} = :layer_id
                      AND jsonb_typeof(x.other_properties) = 'object'
                      AND x.other_properties ?| CAST(:keys AS text[])
                    ON CONFLICT (table_name, row_id) DO NOTHING
                    RETURNING row_id
                )
                UPDATE {S}.{table} x
                SET other_properties = x.other_properties - CAST(:keys AS text[])
                FROM moved
                WHERE x.{column} = :layer_id AND x.id::text = moved.row_id
                RETURNING x.id""",
            table_name=table,
            keys=list(SERVICE_KEYS),
            layer_id=layer_id,
        )
    )


def _set_url(layer_id: UUID, old: str, new: str) -> int:
    """The layer's url `new` while it is still `old`; the rows changed."""
    return len(
        _rows(
            f"UPDATE {S}.layer SET url = :new WHERE id = :id AND url = :old "
            "RETURNING id",
            id=layer_id,
            old=old,
            new=new,
        )
    )


def _small_tiles() -> None:
    """The WMS templates of the backfilled connections' layers ask for 256
    px images again where they ask for 512, trashed layers included."""
    for row in _rows(
        f"""SELECT l.id, l.url
            FROM {S}.layer l
            JOIN {S}.connection_layer cl ON cl.layer_id = l.id
            JOIN {S}.connection c ON c.id = cl.connection_id
            WHERE l.type = 'raster' AND l.data_type = 'wms'
              AND c.config->>'backfilled' = 'true'"""
    ):
        url = _resized(row.url, _TILE_SIZE, _OLD_TILE_SIZE)
        if url is not None:
            _set_url(row.id, row.url, url)


def _oldest_first(item: tuple[_Group, list[_Link]]) -> tuple[Any, ...]:
    group, links = item
    oldest = min(link.created_at for link in links)
    return (oldest, str(group.space_id), str(group.user_id), group.kind, group.url)


def upgrade() -> None:
    if not h.table_exists(BACKUP, S):
        op.create_table(
            BACKUP,
            sa.Column("table_name", sa.Text(), primary_key=True, nullable=False),
            sa.Column("row_id", sa.Text(), primary_key=True, nullable=False),
            sa.Column("moved", JSONB(), nullable=False),
            schema=S,
        )
    counts: collections.Counter[str] = collections.Counter()
    groups = _plan(_candidates(), counts)
    existing = _backfilled()
    for group, links in sorted(groups.items(), key=_oldest_first):
        connection_id = existing.get(group)
        reused = connection_id is not None
        if connection_id is None:
            connection_id = existing[group] = _create(group, links)
            counts["connections_created"] += 1
            counts["connections_restricted"] += any(link.restricted for link in links)
        else:
            counts["connections_reused"] += 1
        needs_restricted = False
        for link in links:
            if not _link(link, connection_id):
                continue
            needs_restricted |= link.restricted
            counts["layers_linked"] += 1
            counts["layers_cleaned"] += _move_keys("layer", "id", link.layer_id)
            counts["links_cleaned"] += _move_keys(
                "layer_project", "layer_id", link.layer_id
            )
            if link.url is not None and link.url_512 is not None:
                counts["wms_tiles_512"] += _set_url(
                    link.layer_id, link.url, link.url_512
                )
        if reused and needs_restricted:
            counts["connections_restricted"] += _restrict(connection_id)
    # Counts only: an address, host or layer name may carry a key.
    log.info(
        "Connection backfill: " + " ".join(f"{name}={counts[name]}" for name in COUNTS)
    )


def downgrade() -> None:
    if h.table_exists(BACKUP, S):
        for table in ("layer", "layer_project"):
            op.get_bind().execute(
                sa.text(
                    f"""UPDATE {S}.{table} x
                        SET other_properties = CASE
                                WHEN jsonb_typeof(x.other_properties) = 'object'
                                THEN x.other_properties ELSE CAST('{{}}' AS jsonb)
                            END || b.moved
                        FROM {S}.{BACKUP} b
                        WHERE b.table_name = :table_name AND b.row_id = x.id::text"""
                ),
                {"table_name": table},
            )
    if h.table_exists("connection", S):
        if h.table_exists("connection_layer", S):
            # Before the rows go: they say which layers the upgrade linked.
            _small_tiles()
            op.get_bind().execute(
                sa.text(
                    f"DELETE FROM {S}.connection_layer cl USING {S}.connection c "
                    "WHERE cl.connection_id = c.id "
                    "AND c.config->>'backfilled' = 'true'"
                )
            )
        # The flag survives an edit (apply merges `config`): a backfilled
        # connection a user has since given a sign-in is theirs and stays.
        op.get_bind().execute(
            sa.text(
                f"DELETE FROM {S}.connection WHERE config->>'backfilled' = 'true' "
                "AND auth_kind = 'none' AND secret_encrypted IS NULL"
            )
        )
    h.drop_table_if_present(BACKUP, S)
