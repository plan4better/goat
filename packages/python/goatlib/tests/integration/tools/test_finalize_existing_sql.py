"""The target lookup of "Save as dataset" into an existing dataset against
Postgres: a copy kept updated from a connection (its ``connection_layer``
schedule is not Off) is marked, an Off copy and a plain layer are not (P7).

Runs on a throwaway schema in the ``goat_unittest`` database, dropped at the
end, with the columns of ``layer`` and ``connection_layer`` the lookup reads
and a stand-in for core's ``layer_write_allowed``. Run with the repository's
``.env`` in the environment:
    set -a; . ../../../.env; set +a
    uv run --no-sync pytest tests/integration/tools/test_finalize_existing_sql.py -m integration -v
"""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest
from goatlib.config.postgres import asyncpg_connect_args, transaction_pooler_enabled
from goatlib.tools.finalize_layer import FinalizeLayerParams, FinalizeLayerRunner

DATABASE = "goat_unittest"
SCHEMA = f"finalize_existing_test_{os.getpid()}"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))

USER = uuid.UUID("00000000-0000-0000-0000-000000000001")
PLAIN = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
OFF = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
DAILY = uuid.UUID("00000000-0000-0000-0000-0000000000a3")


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
CREATE TABLE {SCHEMA}.layer (
    id uuid PRIMARY KEY,
    user_id uuid,
    name text NOT NULL,
    type text NOT NULL,
    feature_layer_geometry_type text,
    field_config jsonb,
    size bigint,
    deleted_at timestamptz
);
CREATE TABLE {SCHEMA}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCHEMA}.layer (id),
    connection_id uuid,
    schedule_freq text NOT NULL DEFAULT 'off'
);
CREATE FUNCTION {SCHEMA}.layer_write_allowed(uuid, uuid) RETURNS boolean
    LANGUAGE sql AS $$ SELECT true $$;
"""


async def connect() -> asyncpg.Connection:
    return await asyncpg.connect(
        host=HOST,
        port=PORT,
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", "postgres"),
        database=DATABASE,
        timeout=5,
        **asyncpg_connect_args(
            "goat-finalize-existing-test", transaction_pooler_enabled()
        ),
    )


@pytest.fixture
async def pg() -> AsyncIterator[asyncpg.Connection]:
    try:
        conn = await connect()
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await conn.execute(_DDL)
    for layer, name in ((PLAIN, "Monitoring"), (OFF, "Baeume"), (DAILY, "Radwege")):
        await conn.execute(
            f"INSERT INTO {SCHEMA}.layer (id, user_id, name, type) "
            "VALUES ($1, $2, $3, 'feature')",
            layer,
            USER,
            name,
        )
    for layer, freq in ((OFF, "off"), (DAILY, "daily")):
        await conn.execute(
            f"INSERT INTO {SCHEMA}.connection_layer (layer_id, schedule_freq) "
            "VALUES ($1, $2)",
            layer,
            freq,
        )
    try:
        yield conn
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await conn.close()


def _runner(pg: asyncpg.Connection) -> FinalizeLayerRunner:
    runner = FinalizeLayerRunner()
    runner.settings = MagicMock()
    runner.settings.customer_schema = SCHEMA
    pool = MagicMock()
    pool.fetchrow = pg.fetchrow
    pool.close = AsyncMock()
    runner.get_postgres_pool = AsyncMock(return_value=pool)  # type: ignore[method-assign]
    return runner


async def _target(pg: asyncpg.Connection, layer: uuid.UUID) -> dict[str, Any]:
    params = FinalizeLayerParams(
        user_id=str(USER),
        workflow_id="00000000-0000-0000-0000-000000000010",
        node_id="tool-1",
        export_node_id="export-1",
        project_id="00000000-0000-0000-0000-000000000030",
        target_layer_id=str(layer),
    )
    target = await _runner(pg)._existing_target(params)
    assert target is not None
    return target


async def test_a_plain_layer_is_not_kept_updated(pg: asyncpg.Connection) -> None:
    assert (await _target(pg, PLAIN))["kept_updated"] is False


async def test_a_copy_with_keep_updated_off_is_not(pg: asyncpg.Connection) -> None:
    assert (await _target(pg, OFF))["kept_updated"] is False


async def test_a_scheduled_copy_is_kept_updated(pg: asyncpg.Connection) -> None:
    target = await _target(pg, DAILY)
    assert target["kept_updated"] is True
    assert target["write_allowed"] is True
