"""What a thumbnail reads of a layer's saved connection, against Postgres.

The thumbnail page draws a layer by the rules core reads layers with
(`crud_connection.layer_links`): a layer of a service of an OGC services
entry keeps the service's id and kind and takes the entry's name, delivery,
"Can be shown in published projects" and trash state, and a sign-in the entry
asks for. Runs `_LINK_COLUMNS` and `_LINK_JOINS` on a throwaway schema in the
``goat_unittest`` database, dropped at the end. Run with the repository's
``.env`` in the environment:
    set -a; . ../../../.env; set +a
    uv run --no-sync pytest tests/integration/test_thumbnail_links_sql.py -m integration -v
"""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from goatlib.config.postgres import asyncpg_connect_args, transaction_pooler_enabled
from goatlib.tasks.generate_thumbnails import (
    _LINK_COLUMNS,
    _LINK_JOINS,
    _connection_fields,
)

DATABASE = "goat_unittest"
SCHEMA = f"thumbnail_links_test_{os.getpid()}"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))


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
CREATE TABLE {SCHEMA}.layer (id uuid PRIMARY KEY);
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL,
    status text NOT NULL DEFAULT 'unknown',
    delivery text NOT NULL,
    allow_public boolean NOT NULL DEFAULT false,
    deleted_at timestamptz,
    parent_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE CASCADE
);
CREATE TABLE {SCHEMA}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCHEMA}.layer (id),
    connection_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE SET NULL,
    state text NOT NULL DEFAULT 'ok',
    legend_urls text[],
    styles jsonb,
    resource jsonb NOT NULL DEFAULT '{{}}'
);
"""


@pytest.fixture
async def pg() -> AsyncIterator[asyncpg.Connection]:
    try:
        conn = await asyncpg.connect(
            host=HOST,
            port=PORT,
            user=os.getenv("POSTGRES_USER", "postgres"),
            password=os.getenv("POSTGRES_PASSWORD", "postgres"),
            database=DATABASE,
            timeout=5,
            **asyncpg_connect_args(
                "goat-thumbnail-links-test", transaction_pooler_enabled()
            ),
        )
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await conn.execute(_DDL)
    try:
        yield conn
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await conn.close()


async def _connection(pg: asyncpg.Connection, **cols: Any) -> uuid.UUID:
    values = {
        "id": uuid.uuid4(),
        "name": "Geoportal",
        "kind": "ogc",
        "delivery": "browser",
        **cols,
    }
    names = ", ".join(values)
    params = ", ".join(f"${i}" for i in range(1, len(values) + 1))
    await pg.execute(
        f"INSERT INTO {SCHEMA}.connection ({names}) VALUES ({params})",
        *values.values(),
    )
    return values["id"]


async def _linked_layer(
    pg: asyncpg.Connection, connection_id: uuid.UUID, resource: str = "{}"
) -> uuid.UUID:
    layer_id = uuid.uuid4()
    await pg.execute(f"INSERT INTO {SCHEMA}.layer (id) VALUES ($1)", layer_id)
    await pg.execute(
        f"INSERT INTO {SCHEMA}.connection_layer (layer_id, connection_id, resource) "
        "VALUES ($1, $2, $3::jsonb)",
        layer_id,
        connection_id,
        resource,
    )
    return layer_id


async def _fields(pg: asyncpg.Connection, layer_id: uuid.UUID) -> dict[str, Any]:
    """The layer's connection fields as the thumbnail queries read them."""
    sql = f"SELECT l.id,{_LINK_COLUMNS} FROM customer.layer l{_LINK_JOINS} WHERE l.id = $1"
    row = await pg.fetchrow(sql.replace("customer.", f"{SCHEMA}."), layer_id)
    assert row is not None
    return _connection_fields(dict(row))


async def test_a_service_layer_reads_its_entry(pg: asyncpg.Connection) -> None:
    entry = await _connection(
        pg, name="Stadtportal", delivery="server", allow_public=True
    )
    service = await _connection(
        pg, name="old name", kind="wfs", delivery="browser", parent_id=entry
    )
    layer_id = await _linked_layer(pg, service)

    fields = await _fields(pg, layer_id)
    assert fields["connection"] == {
        "id": str(service),
        "name": "Stadtportal",
        "kind": "wfs",
        "status": "unknown",
        "delivery": "server",
        "allow_public": True,
        "trashed": False,
    }
    assert fields["connection_state"] == "ok"

    await pg.execute(
        f"UPDATE {SCHEMA}.connection SET status = 'needs_sign_in' WHERE id = $1",
        entry,
    )
    assert (await _fields(pg, layer_id))["connection_state"] == "needs_sign_in"


async def test_a_service_layer_of_a_trashed_entry_is_missing(
    pg: asyncpg.Connection,
) -> None:
    """The entry alone carries the trash stamp: its service's layer reads
    Source missing."""
    entry = await _connection(pg)
    service = await _connection(pg, kind="wms", parent_id=entry, status="ok")
    layer_id = await _linked_layer(pg, service)
    await pg.execute(
        f"UPDATE {SCHEMA}.connection SET deleted_at = now() WHERE id = $1", entry
    )

    fields = await _fields(pg, layer_id)
    assert fields["connection"]["trashed"] is True
    assert fields["connection_state"] == "source_missing"


async def test_a_standalone_connection_reads_itself(pg: asyncpg.Connection) -> None:
    standalone = await _connection(pg, name="Luftbild", kind="wms", status="failed")
    layer_id = await _linked_layer(pg, standalone)

    fields = await _fields(pg, layer_id)
    assert fields["connection"]["name"] == "Luftbild"
    assert fields["connection"]["status"] == "failed"
    assert fields["connection_state"] == "ok"


async def test_a_vector_tile_layer_reads_its_source_layer(
    pg: asyncpg.Connection,
) -> None:
    """As core's layer reads: the resource's source layer of a vector tile
    layer, a service of an entry's too; nothing for a resource without one."""
    standalone = await _connection(pg, kind="vector_tiles", delivery="server")
    layer_id = await _linked_layer(pg, standalone, '{"source_layer": "buildings"}')
    assert (await _fields(pg, layer_id))["connection_source_layer"] == "buildings"

    entry = await _connection(pg, delivery="server")
    tiles = await _connection(pg, kind="ogcapi_tiles", parent_id=entry)
    layer_id = await _linked_layer(
        pg,
        tiles,
        '{"collection": "gebaeude", "tileset": "WebMercatorQuad", '
        '"source_layer": "roads"}',
    )
    assert (await _fields(pg, layer_id))["connection_source_layer"] == "roads"

    odd = await _connection(pg, kind="vector_tiles", delivery="server")
    layer_id = await _linked_layer(pg, odd, '{"source_layer": 3}')
    assert (await _fields(pg, layer_id))["connection_source_layer"] is None
