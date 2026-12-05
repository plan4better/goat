"""Project export and import of an OGC service entry against Postgres
(format 1.3, connectors spec 14.1).

Export reads the links of a WMS layer and a kept-updated WFS copy drawn from
one entry's services and writes one `connections.json` entry with both
services nested. Import reads that file back, and in another organization
reuses a readable entry with the same address and makes the services the
layers need through the real `connection_child` (installed from core's file
as migration 0028 installs it, the `customer.` prefix replaced), or, where
no entry is readable, makes connections of the services' own kinds: a tools
job may not write an entry (only the server writes offers). The import's
statements run as a throwaway role holding exactly the privileges core's
`goat_job_grants()` gives tools jobs on these tables, as the import job's
login does. Imported copies start Off and Updated, with the import as their
last good read; no schedule, run or review crosses the archive.

Runs on a throwaway schema in the ``goat_unittest`` database, dropped at the
end, with the columns of ``connection``, ``connection_layer``, ``layer`` and
``folder`` these statements touch and stand-ins for core's ``can`` and
``space_rank`` (a member of a space reads and writes what is in it). Run
with the repository's ``.env`` in the environment:
    set -a; . ../../../.env; set +a
    uv run --no-sync pytest tests/integration/tools/test_project_export_import_ogc.py -m integration -v
"""

from __future__ import annotations

import json
import os
import re
import socket
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from goatlib.config.postgres import asyncpg_connect_args, transaction_pooler_enabled
from goatlib.tools.project_connections import (
    ConnectionTargets,
    connection_source,
    insert_connection_layer,
    load_connection_index,
)
from goatlib.tools.project_export import ProjectExportRunner, connection_index
from goatlib.tools.project_schemas import ExportLayerMetadata

DATABASE = "goat_unittest"
PID = os.getpid()
SCHEMA = f"project_ogc_test_{PID}"
JOB_ROLE = f"goat_job_test_{PID}_project_ogc"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))

_FUNCTIONS = (
    Path(__file__).resolve().parents[6]
    / "apps"
    / "core"
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "connections"
)
CHILD_SQL = _FUNCTIONS / "connection_child.sql"
GRANTS_SQL = _FUNCTIONS / "goat_job_grants.sql"

OGC_ADDRESS = "https://geo.example.org/geoserver/ows"
WMS_ADDRESS = "https://geo.example.org/geoserver/wms"
WFS_ADDRESS = "https://geo.example.org/geoserver/wfs"
OFFERS = [
    {"kind": "wms", "url": WMS_ADDRESS, "version": "1.3.0", "count": 2},
    {"kind": "wfs", "url": WFS_ADDRESS, "version": "2.0.0", "count": 1},
]
GETMAP = (
    f"{WMS_ADDRESS}?bbox={{bbox-epsg-3857}}&SERVICE=WMS&REQUEST=GetMap"
    "&LAYERS=a&STYLES=&FORMAT=image/png&CRS=EPSG:3857"
)


def _database_reachable() -> bool:
    try:
        socket.create_connection((HOST, PORT), timeout=2).close()
    except OSError:
        return False
    return True


pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.skipif(
        not _database_reachable(), reason=f"no database at {HOST}:{PORT}"
    ),
]

_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.member (
    space_id uuid NOT NULL,
    user_id uuid NOT NULL
);
CREATE TABLE {SCHEMA}.folder (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    space_id uuid NOT NULL,
    parent_id uuid,
    deleted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ux_folder_root ON {SCHEMA}.folder (space_id, name)
    WHERE parent_id IS NULL AND deleted_at IS NULL;
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    delivery text NOT NULL,
    auth_kind text NOT NULL DEFAULT 'none',
    status text NOT NULL DEFAULT 'unknown',
    user_id uuid,
    space_id uuid,
    folder_id uuid,
    parent_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE CASCADE,
    deleted_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ux_connection_parent_kind ON {SCHEMA}.connection (parent_id, kind)
    WHERE parent_id IS NOT NULL;
CREATE TABLE {SCHEMA}.layer (
    id uuid PRIMARY KEY,
    user_id uuid,
    name text NOT NULL,
    type text NOT NULL,
    data_type text,
    url text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE {SCHEMA}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCHEMA}.layer (id) ON DELETE CASCADE,
    connection_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE SET NULL,
    resource jsonb NOT NULL,
    legend_urls jsonb,
    styles jsonb,
    state text NOT NULL DEFAULT 'ok',
    updated_at timestamptz NOT NULL DEFAULT now(),
    schedule_freq text NOT NULL DEFAULT 'off',
    schedule_time time,
    schedule_weekday smallint,
    schedule_monthday smallint,
    schedule_tz text,
    next_refresh_at timestamptz,
    refresh_status text,
    failure_count smallint NOT NULL DEFAULT 0,
    last_refresh_at timestamptz,
    last_success_at timestamptz,
    review jsonb,
    source_version text,
    waive_check text,
    CONSTRAINT ck_connection_layer_refresh_status
        CHECK (refresh_status IN ('updated', 'refreshing', 'paused', 'needs_review'))
);
CREATE FUNCTION {SCHEMA}.space_rank(space uuid, person uuid) RETURNS integer
    LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM {SCHEMA}.member m WHERE m.space_id = space AND m.user_id = person
    ) THEN 3 ELSE 0 END $$;
CREATE FUNCTION {SCHEMA}.can(kind text, item uuid, person uuid, action text)
    RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT {SCHEMA}.space_rank(
        CASE kind
            WHEN 'connection' THEN (SELECT c.space_id FROM {SCHEMA}.connection c
                                    WHERE c.id = item AND c.deleted_at IS NULL)
            WHEN 'folder' THEN (SELECT f.space_id FROM {SCHEMA}.folder f WHERE f.id = item)
        END,
        person) > 0 $$;
"""


async def connect() -> asyncpg.Connection:
    conn = await asyncpg.connect(
        host=HOST,
        port=PORT,
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", "postgres"),
        database=DATABASE,
        timeout=5,
        **asyncpg_connect_args("goat-project-ogc-test", transaction_pooler_enabled()),
    )
    # As the import job reads and writes jsonb.
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )
    return conn


def _job_write_set() -> list[tuple[str, str, list[str] | None]]:
    """The (table, privilege, columns) rows goat_job_grants.sql grants jobs
    on the tables these statements touch."""
    tables = "connection|connection_layer|layer|folder"
    found = []
    for table, privilege, columns in re.findall(
        rf"\('({tables})',\s*'(SELECT|INSERT|UPDATE|DELETE)',\s*"
        r"(NULL(?:::text\[\])?|ARRAY\[[^\]]*\])\)",
        GRANTS_SQL.read_text(),
    ):
        names = None if columns.startswith("NULL") else re.findall(r"'(\w+)'", columns)
        found.append((table, privilege, names))
    assert {(t, p) for t, p, _ in found} >= {
        ("connection", "SELECT"),
        ("connection", "INSERT"),
        ("connection_layer", "INSERT"),
        ("connection_layer", "UPDATE"),
        ("layer", "INSERT"),
        ("folder", "INSERT"),
    }
    return found


@pytest.fixture
async def pg() -> AsyncIterator[asyncpg.Connection]:
    try:
        conn = await connect()
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await conn.execute(f"DROP ROLE IF EXISTS {JOB_ROLE}")
    await conn.execute(_DDL)
    await conn.execute(CHILD_SQL.read_text().replace("customer.", f"{SCHEMA}."))
    await conn.execute(f"CREATE ROLE {JOB_ROLE} NOLOGIN")
    try:
        await conn.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {JOB_ROLE}")
        for table, privilege, columns in _job_write_set():
            # Columns the scratch tables leave out are skipped, as
            # goat_job_grants() skips columns a schema does not have yet.
            present = {
                row["column_name"]
                for row in await conn.fetch(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = $1 AND table_name = $2",
                    SCHEMA,
                    table,
                )
            }
            if columns is not None:
                columns = [name for name in columns if name in present]
                if not columns:
                    continue
            listed = f" ({', '.join(columns)})" if columns else ""
            await conn.execute(
                f"GRANT {privilege}{listed} ON {SCHEMA}.{table} TO {JOB_ROLE}"
            )
            if table != "connection" and privilege != "SELECT":
                await conn.execute(f"GRANT SELECT ON {SCHEMA}.{table} TO {JOB_ROLE}")
        # The stand-ins' own table, read as customer.can() reads core's.
        await conn.execute(f"GRANT SELECT ON {SCHEMA}.member TO {JOB_ROLE}")
        await conn.execute(
            f"GRANT EXECUTE ON FUNCTION {SCHEMA}.connection_child"
            f"(uuid, text, text, text) TO {JOB_ROLE}"
        )
        yield conn
    finally:
        await conn.execute("RESET ROLE")
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await conn.execute(f"DROP OWNED BY {JOB_ROLE}")
        await conn.execute(f"DROP ROLE IF EXISTS {JOB_ROLE}")
        await conn.close()


# Fixtures in the scratch schema


class Org:
    """A space with its home folder and one member."""

    def __init__(self, space: uuid.UUID, home: uuid.UUID, user: uuid.UUID) -> None:
        self.space = space
        self.home = home
        self.user = user


async def add_org(pg: asyncpg.Connection) -> Org:
    space, user = uuid.uuid4(), uuid.uuid4()
    home = await pg.fetchval(
        f"INSERT INTO {SCHEMA}.folder (name, space_id) VALUES ('home', $1) "
        "RETURNING id",
        space,
    )
    await pg.execute(
        f"INSERT INTO {SCHEMA}.member (space_id, user_id) VALUES ($1, $2)",
        space,
        user,
    )
    return Org(space, home, user)


async def add_entry(pg: asyncpg.Connection, org: Org, **fields: Any) -> uuid.UUID:
    """An OGC service entry, as the server writes it."""
    values = {
        "name": "Geoserver",
        "kind": "ogc",
        "url": OGC_ADDRESS,
        "config": {"offers": OFFERS},
        "delivery": "browser",
        "user_id": org.user,
        "space_id": org.space,
        "folder_id": org.home,
        **fields,
    }
    return await pg.fetchval(
        f"INSERT INTO {SCHEMA}.connection ({', '.join(values)}) "
        f"VALUES ({', '.join(f'${i + 1}' for i in range(len(values)))}) RETURNING id",
        *values.values(),
    )


async def add_layer(
    pg: asyncpg.Connection, layer: dict[str, Any], connection: uuid.UUID, **link: Any
) -> uuid.UUID:
    layer_id = uuid.uuid4()
    await pg.execute(
        f"INSERT INTO {SCHEMA}.layer (id, name, type, data_type, url) "
        "VALUES ($1, $2, $3, $4, $5)",
        layer_id,
        layer["name"],
        layer["type"],
        layer.get("data_type"),
        layer.get("url"),
    )
    values = {"layer_id": layer_id, "connection_id": connection, **link}
    await pg.execute(
        f"INSERT INTO {SCHEMA}.connection_layer ({', '.join(values)}) "
        f"VALUES ({', '.join(f'${i + 1}' for i in range(len(values)))})",
        *values.values(),
    )
    return layer_id


WMS_LAYER = {"name": "Luftbild", "type": "raster", "data_type": "wms", "url": GETMAP}
COPY_LAYER = {"name": "Flurstuecke", "type": "feature"}
WMS_LINK = {
    "resource": {"layers": ["a"], "styles": []},
    "legend_urls": [f"{WMS_ADDRESS}?REQUEST=GetLegendGraphic&LAYER=a"],
}
#: A copy as a running schedule leaves it: none of this crosses the archive.
KEPT_UPDATED = {
    "resource": {"type_name": "ave:Flurstueck"},
    "schedule_freq": "daily",
    "schedule_tz": "Europe/Berlin",
    "refresh_status": "needs_review",
    "failure_count": 2,
    "review": {"reason": "zero_rows"},
    "source_version": "etag-1",
    "waive_check": "column_removed",
}


async def export(pg: asyncpg.Connection, org: Org) -> tuple[dict[str, Any], list]:
    """A project of `org` with a WMS layer and a kept-updated WFS copy of
    one entry: its `connections.json` and its layers' metadata."""
    entry = await add_entry(pg, org)
    wms = await pg.fetchval(
        f"SELECT {SCHEMA}.connection_child($1, 'wms', $2)", entry, WMS_ADDRESS
    )
    wfs = await pg.fetchval(
        f"SELECT {SCHEMA}.connection_child($1, 'wfs', $2, 'wfs')", entry, WFS_ADDRESS
    )
    layer_ids = [
        await add_layer(pg, WMS_LAYER, wms, **WMS_LINK),
        await add_layer(pg, COPY_LAYER, wfs, **KEPT_UPDATED),
    ]
    links, connections = await ProjectExportRunner._connection_metadata(
        pg, SCHEMA, layer_ids, org.user
    )
    layers = [
        {"id": str(layer_id), **layer}
        for layer_id, layer in zip(layer_ids, (WMS_LAYER, COPY_LAYER), strict=True)
    ]
    kept = {layer["id"] for layer in layers}
    return (
        connection_index(
            {"connections": connections, "connection_layers": links}, kept
        ),
        layers,
    )


async def import_into(
    pg: asyncpg.Connection,
    org: Org,
    index_file: dict[str, Any],
    layers: list[dict[str, Any]],
    tmp_path: Path,
) -> dict[str, uuid.UUID]:
    """The import's connection statements for `layers`, in one transaction
    as the job's login: each layer row, its connection (found or created)
    and its link. New layer ids by archive id."""
    (tmp_path / "connections.json").write_text(json.dumps(index_file))
    index = load_connection_index(tmp_path)
    new_ids: dict[str, uuid.UUID] = {}
    async with pg.transaction():
        await pg.execute(f"SET LOCAL ROLE {JOB_ROLE}")
        targets = ConnectionTargets(
            pg, SCHEMA, user_id=org.user, space_id=org.space, folder_id=org.home
        )
        for layer in layers:
            meta = ExportLayerMetadata.model_validate(layer)
            source = await connection_source(meta, index, targets, frozenset())
            layer_id = uuid.uuid4()
            await pg.execute(
                f"INSERT INTO {SCHEMA}.layer (id, user_id, name, type, data_type, url, "
                "created_at, updated_at) VALUES ($1, $2, $3, $4, $5, $6, NOW(), NOW())",
                layer_id,
                org.user,
                meta.name,
                meta.type,
                meta.data_type,
                source.placement.url if source else meta.url,
            )
            if source is not None:
                await insert_connection_layer(pg, SCHEMA, layer_id, source)
            new_ids[layer["id"]] = layer_id
    return new_ids


async def connections_of(pg: asyncpg.Connection, org: Org) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in await pg.fetch(
            f"SELECT id, kind, url, config, delivery, auth_kind, status, parent_id, "
            f"user_id FROM {SCHEMA}.connection WHERE space_id = $1 "
            "ORDER BY parent_id NULLS FIRST, kind",
            org.space,
        )
    ]


async def link_of(pg: asyncpg.Connection, layer: uuid.UUID) -> dict[str, Any]:
    row = await pg.fetchrow(
        f"SELECT cl.*, l.updated_at AS layer_updated_at FROM {SCHEMA}.connection_layer cl "
        f"JOIN {SCHEMA}.layer l ON l.id = cl.layer_id WHERE cl.layer_id = $1",
        layer,
    )
    assert row is not None
    return dict(row)


# Tests


async def test_export_nests_both_services_in_one_entry(pg: asyncpg.Connection) -> None:
    index_file, layers = await export(pg, await add_org(pg))

    (entry,) = index_file["connections"]
    assert (entry["kind"], entry["url"]) == ("ogc", OGC_ADDRESS)
    children = entry["children"]
    assert [c["id"] for c in children] == sorted(c["id"] for c in children)
    assert sorted((c["kind"], c["url"], c["config"]) for c in children) == [
        ("wfs", WFS_ADDRESS, {"protocol": "wfs"}),
        ("wms", WMS_ADDRESS, {}),
    ]
    services = {child["id"] for child in children}
    assert {link["connection_id"] for link in index_file["connection_layers"]} == (
        services
    )
    text = json.dumps(index_file)
    for name in (
        "schedule",
        "refresh_status",
        "needs_review",
        "failure_count",
        "review",
        "etag-1",
        "waive_check",
        "Europe/Berlin",
    ):
        assert name not in text


async def test_export_leaves_out_an_entry_the_exporter_cannot_read(
    pg: asyncpg.Connection,
) -> None:
    """Readable and live by the entry: a trashed entry's services do not
    travel, whatever their own rows say."""
    org = await add_org(pg)
    entry = await add_entry(pg, org)
    wfs = await pg.fetchval(
        f"SELECT {SCHEMA}.connection_child($1, 'wfs', $2, 'wfs')", entry, WFS_ADDRESS
    )
    layer = await add_layer(pg, COPY_LAYER, wfs, resource={"type_name": "a"})
    await pg.execute(
        f"UPDATE {SCHEMA}.connection SET deleted_at = now() WHERE id = $1", entry
    )
    assert await ProjectExportRunner._connection_metadata(
        pg, SCHEMA, [layer], org.user
    ) == ([], [])
    await pg.execute(
        f"UPDATE {SCHEMA}.connection SET deleted_at = NULL WHERE id = $1", entry
    )
    stranger = await add_org(pg)
    assert await ProjectExportRunner._connection_metadata(
        pg, SCHEMA, [layer], stranger.user
    ) == ([], [])


async def test_import_reuses_the_readable_entry_and_makes_two_services(
    pg: asyncpg.Connection, tmp_path: Path
) -> None:
    index_file, layers = await export(pg, await add_org(pg))
    target = await add_org(pg)
    # The target's entry offers its WFS at another address than the
    # archive's: a service takes the entry's server-written address.
    offered_wfs = f"{OGC_ADDRESS}?service=WFS"
    entry = await add_entry(
        pg, target, config={"offers": [OFFERS[0], {"kind": "wfs", "url": offered_wfs}]}
    )

    first = await import_into(pg, target, index_file, layers, tmp_path)

    rows = await connections_of(pg, target)
    assert [(r["kind"], r["parent_id"]) for r in rows] == [
        ("ogc", None),
        ("wfs", entry),
        ("wms", entry),
    ]
    services = {r["kind"]: r for r in rows[1:]}
    assert services["wfs"]["config"] == {"protocol": "wfs"}
    assert services["wfs"]["url"] == offered_wfs
    assert services["wms"]["url"] == WMS_ADDRESS
    copy = await link_of(pg, first[layers[1]["id"]])
    assert copy["connection_id"] == services["wfs"]["id"]
    assert (copy["schedule_freq"], copy["refresh_status"]) == ("off", "updated")
    assert copy["last_success_at"] == copy["layer_updated_at"]
    for column in (
        "schedule_tz",
        "next_refresh_at",
        "review",
        "source_version",
        "waive_check",
        "last_refresh_at",
    ):
        assert copy[column] is None, column
    assert copy["failure_count"] == 0
    live = await link_of(pg, first[layers[0]["id"]])
    assert live["connection_id"] == services["wms"]["id"]
    assert (live["schedule_freq"], live["refresh_status"]) == ("off", None)
    assert live["last_success_at"] is None

    # Importing twice reuses the entry and its services.
    second = await import_into(pg, target, index_file, layers, tmp_path)
    assert await connections_of(pg, target) == rows
    assert (await link_of(pg, second[layers[1]["id"]]))["connection_id"] == (
        services["wfs"]["id"]
    )


async def test_import_without_a_readable_entry_makes_single_kind_connections(
    pg: asyncpg.Connection, tmp_path: Path
) -> None:
    """No entry the importer can read: each service the layers need becomes
    a connection of its own kind, owned by the importer, and a second import
    reuses them. The importer's job never writes an entry."""
    source = await add_org(pg)
    index_file, layers = await export(pg, source)
    target = await add_org(pg)

    first = await import_into(pg, target, index_file, layers, tmp_path)

    rows = await connections_of(pg, target)
    assert [(r["kind"], r["url"], r["parent_id"]) for r in rows] == [
        ("wfs", WFS_ADDRESS, None),
        ("wms", WMS_ADDRESS, None),
    ]
    for row in rows:
        assert (row["delivery"], row["auth_kind"]) == ("browser", "none")
        assert row["user_id"] == target.user
        assert "offers" not in row["config"]
    copy = await link_of(pg, first[layers[1]["id"]])
    assert (copy["schedule_freq"], copy["refresh_status"]) == ("off", "updated")
    assert copy["last_success_at"] == copy["layer_updated_at"]

    await import_into(pg, target, index_file, layers, tmp_path)
    assert await connections_of(pg, target) == rows


async def test_import_refused_service_is_unlinked_and_the_import_goes_on(
    pg: asyncpg.Connection, tmp_path: Path
) -> None:
    """A service on another server than the reused entry's (which offers no
    WMS, so the archive's address is used): the function refuses it inside a
    savepoint, that layer is imported unlinked and the other one is linked
    in the same transaction."""
    index_file, layers = await export(pg, await add_org(pg))
    for child in index_file["connections"][0]["children"]:
        if child["kind"] == "wms":
            child["url"] = "https://elsewhere.example.net/wms"
    target = await add_org(pg)
    await add_entry(pg, target, config={"offers": OFFERS[1:]})

    imported = await import_into(pg, target, index_file, layers, tmp_path)

    assert (
        await pg.fetchval(
            f"SELECT count(*) FROM {SCHEMA}.connection_layer WHERE layer_id = $1",
            imported[layers[0]["id"]],
        )
        == 0
    )
    copy = await link_of(pg, imported[layers[1]["id"]])
    assert copy["refresh_status"] == "updated"
    assert [r["kind"] for r in await connections_of(pg, target)] == ["ogc", "wfs"]


async def test_archive_before_services_imports_a_single_kind_wfs_copy(
    pg: asyncpg.Connection, tmp_path: Path
) -> None:
    """A 1.2 archive: a single kind WFS connection and its copy, no
    `children` key anywhere."""
    archive_connection = str(uuid.uuid4())
    layer = {"id": str(uuid.uuid4()), **COPY_LAYER}
    index_file = {
        "connections": [
            {
                "id": archive_connection,
                "kind": "wfs",
                "name": "Kataster",
                "url": WFS_ADDRESS,
                "config": {},
                "delivery": "browser",
                "auth_kind": "none",
            }
        ],
        "connection_layers": [
            {
                "layer_id": layer["id"],
                "connection_id": archive_connection,
                "resource": {"type_name": "ave:Flurstueck"},
                "legend_urls": None,
                "styles": None,
                "state": "ok",
            }
        ],
    }
    target = await add_org(pg)
    # A service of an entry at the same address is not a single kind
    # connection: it is not reused.
    entry = await add_entry(pg, target)
    await pg.fetchval(
        f"SELECT {SCHEMA}.connection_child($1, 'wfs', $2, 'wfs')", entry, WFS_ADDRESS
    )

    imported = await import_into(pg, target, index_file, [layer], tmp_path)

    rows = await connections_of(pg, target)
    standalone = [r for r in rows if r["kind"] == "wfs" and r["parent_id"] is None]
    assert len(standalone) == 1
    copy = await link_of(pg, imported[layer["id"]])
    assert copy["connection_id"] == standalone[0]["id"]
    assert (copy["schedule_freq"], copy["refresh_status"]) == ("off", "updated")
    assert copy["last_success_at"] == copy["layer_updated_at"]
