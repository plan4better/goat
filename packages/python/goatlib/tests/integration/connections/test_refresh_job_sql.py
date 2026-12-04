"""A refresh run of ``layer_update`` against Postgres: what the job reads of
the copy, and the run it writes.

Runs on a throwaway schema in the ``goat_unittest`` database, dropped at the
end, with the tables and columns the job reads and ``finish_run`` writes
(``connection_layer`` and ``connection_refresh_run`` as migration 0028
creates them, the CHECKs the outcomes meet and the partial unique index on
running runs). The copy's data lives in a DuckLake on local files; the
source read is stubbed. One test reads as a throwaway role holding what
core's ``goat_job_grants()`` gives tools jobs on these tables. Run with the
repository's ``.env`` in the environment:
    set -a; . ../../../.env; set +a
    uv run --no-sync pytest tests/integration/connections/test_refresh_job_sql.py -m integration -v
"""

from __future__ import annotations

import asyncio
import os
import re
import socket
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg
import duckdb
import pytest
from goatlib.config.postgres import asyncpg_connect_args, transaction_pooler_enabled
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.refresh_job import (
    CopyState,
    copy_state,
    may_swap,
    running_run,
)
from goatlib.connections.refresh_store import start_run
from goatlib.connections.resources import WfsResource
from goatlib.connections.source import ConnectionSource, WfsCopy
from goatlib.models.io import DatasetMetadata
from goatlib.tools.layer_update import LayerUpdateParams, LayerUpdateRunner

DATABASE = "goat_unittest"
PID = os.getpid()
SCHEMA = f"refresh_job_test_{PID}"
JOB_ROLE = f"goat_job_test_{PID}_refresh_job"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))
POOLER = transaction_pooler_enabled()
NOW = datetime(2027, 3, 1, 0, 30, tzinfo=timezone.utc)

GRANTS_SQL = (
    Path(__file__).resolve().parents[6]
    / "apps"
    / "core"
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "connections"
    / "goat_job_grants.sql"
)


def _database_reachable() -> bool:
    try:
        socket.create_connection((HOST, PORT), timeout=2).close()
    except OSError:
        return False
    return True


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _database_reachable(), reason=f"no database at {HOST}:{PORT}"
    ),
]

_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.organization (
    id uuid PRIMARY KEY,
    used_storage double precision NOT NULL DEFAULT 0,
    total_storage double precision
);
CREATE TABLE {SCHEMA}."user" (
    id uuid PRIMARY KEY,
    organization_id uuid REFERENCES {SCHEMA}.organization (id)
);
CREATE TABLE {SCHEMA}.layer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid REFERENCES {SCHEMA}."user" (id) ON DELETE SET NULL,
    folder_id uuid NOT NULL DEFAULT gen_random_uuid(),
    name text NOT NULL,
    type text NOT NULL DEFAULT 'feature',
    data_type text,
    feature_layer_type text DEFAULT 'standard',
    feature_layer_geometry_type text,
    other_properties jsonb,
    size bigint,
    extent public.geometry(MultiPolygon, 4326),
    deleted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL DEFAULT 'test',
    kind text NOT NULL DEFAULT 'wfs',
    url text NOT NULL DEFAULT 'https://geo.example.org/wfs',
    status text NOT NULL DEFAULT 'unknown',
    status_detail text,
    checked_at timestamptz,
    failing_since timestamptz,
    reached_at timestamptz,
    parent_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE CASCADE,
    deleted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE {SCHEMA}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCHEMA}.layer (id) ON DELETE CASCADE,
    connection_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE SET NULL,
    resource jsonb NOT NULL DEFAULT '{{}}'::jsonb,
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
        CHECK (refresh_status IN ('updated', 'refreshing', 'paused', 'needs_review')),
    CONSTRAINT ck_connection_layer_waive_check
        CHECK (waive_check IN ('column_removed', 'zero_rows'))
);
CREATE TABLE {SCHEMA}.connection_refresh_run (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    layer_id uuid NOT NULL REFERENCES {SCHEMA}.layer (id) ON DELETE CASCADE,
    connection_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE SET NULL,
    batch_id uuid NOT NULL,
    trigger text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    outcome text NOT NULL DEFAULT 'running',
    reason text,
    message text,
    rows bigint,
    bytes bigint,
    pages bigint,
    capped boolean NOT NULL DEFAULT false,
    job_id text,
    requested_by uuid,
    CONSTRAINT ck_connection_refresh_run_message CHECK (char_length(message) <= 500)
);
CREATE UNIQUE INDEX ux_connection_refresh_run_running
    ON {SCHEMA}.connection_refresh_run (layer_id) WHERE outcome = 'running';
"""


def _connect_kwargs() -> dict[str, Any]:
    return {
        "host": HOST,
        "port": PORT,
        "user": os.getenv("POSTGRES_USER", "postgres"),
        "password": os.getenv("POSTGRES_PASSWORD", "postgres"),
        "database": DATABASE,
        "timeout": 5,
        **asyncpg_connect_args("goat-refresh-job-test", POOLER),
    }


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    """One loop for the fixtures, the test and the job, which drives its
    database calls with ``asyncio.get_event_loop()``."""
    loop = asyncio.new_event_loop()
    with patch.object(asyncio, "get_event_loop", lambda: loop):
        yield loop
    loop.close()


@pytest.fixture
def pg(loop: asyncio.AbstractEventLoop) -> Iterator[asyncpg.Connection]:
    try:
        conn = loop.run_until_complete(asyncpg.connect(**_connect_kwargs()))
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    loop.run_until_complete(conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
    loop.run_until_complete(conn.execute(_DDL))
    try:
        yield conn
    finally:
        loop.run_until_complete(conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        loop.run_until_complete(conn.close())


def _add_copy(
    loop: asyncio.AbstractEventLoop,
    pg: asyncpg.Connection,
    *,
    used: float | None = 12.5,
    total: float | None = 1000.0,
    org: bool = True,
    source_version: str | None = "2:1",
    waive: str | None = None,
    size: int | None = 4096,
    connection: str = "standalone",
) -> uuid.UUID:
    """A copy as an import leaves it: its last good read stamped with the
    layer's own updated_at. ``connection`` is ``standalone``, ``trashed``,
    ``child_of_trashed`` or ``none`` (a link without a connection)."""

    async def add() -> uuid.UUID:
        org_id = None
        if org:
            org_id = uuid.uuid4()
            await pg.execute(
                f"INSERT INTO {SCHEMA}.organization (id, used_storage, total_storage) "
                "VALUES ($1, $2, $3)",
                org_id,
                used if used is not None else 0,
                total,
            )
        owner = uuid.uuid4()
        await pg.execute(
            f'INSERT INTO {SCHEMA}."user" (id, organization_id) VALUES ($1, $2)',
            owner,
            org_id,
        )
        layer = await pg.fetchval(
            f"INSERT INTO {SCHEMA}.layer (user_id, name, feature_layer_geometry_type, "
            "size) VALUES ($1, 'Spielplätze', 'point', $2) RETURNING id",
            owner,
            size,
        )
        cid = None
        if connection != "none":
            trashed = NOW if connection == "trashed" else None
            cid = await pg.fetchval(
                f"INSERT INTO {SCHEMA}.connection (deleted_at) VALUES ($1) RETURNING id",
                trashed,
            )
            if connection == "child_of_trashed":
                await pg.execute(
                    f"UPDATE {SCHEMA}.connection SET deleted_at = $2 WHERE id = $1",
                    cid,
                    NOW,
                )
                cid = await pg.fetchval(
                    f"INSERT INTO {SCHEMA}.connection (parent_id) VALUES ($1) "
                    "RETURNING id",
                    cid,
                )
        await pg.execute(
            f"INSERT INTO {SCHEMA}.connection_layer (layer_id, connection_id, "
            "refresh_status, source_version, waive_check, last_success_at) "
            f"SELECT $1, $2, 'updated', $3, $4, updated_at FROM {SCHEMA}.layer "
            "WHERE id = $1",
            layer,
            cid,
            source_version,
            waive,
        )
        return layer

    return loop.run_until_complete(add())


def test_copy_state(loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection) -> None:
    layer = _add_copy(loop, pg, waive="zero_rows")
    unlimited = _add_copy(loop, pg, total=None, source_version=None, size=None)
    no_org = _add_copy(loop, pg, org=False)

    def state(layer_id: uuid.UUID) -> CopyState | None:
        return loop.run_until_complete(copy_state(pg, SCHEMA, layer_id))

    def fields(found: CopyState | None) -> tuple[Any, ...]:
        assert found is not None
        return (
            found.source_version,
            found.waive,
            found.size,
            found.storage_used_mb,
            found.storage_total_mb,
            found.entry_gone,
            found.edited,
        )

    assert fields(state(layer)) == (
        "2:1",
        "zero_rows",
        4096,
        12.5,
        1000.0,
        False,
        False,
    )
    assert fields(state(unlimited)) == (None, None, 0, 12.5, None, False, False)
    assert fields(state(no_org)) == ("2:1", None, 4096, None, None, False, False)
    assert state(uuid.uuid4()) is None

    loop.run_until_complete(
        pg.execute(
            f"UPDATE {SCHEMA}.layer SET updated_at = now() + interval '1 second' "
            "WHERE id = $1",
            layer,
        )
    )
    assert fields(state(layer))[-1] is True


@pytest.mark.parametrize("connection", ["trashed", "child_of_trashed", "none"])
def test_a_gone_entry(
    loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection, connection: str
) -> None:
    layer = _add_copy(loop, pg, connection=connection)
    found = loop.run_until_complete(copy_state(pg, SCHEMA, layer))
    assert found is not None and found.entry_gone


def test_may_swap(loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection) -> None:
    layer = _add_copy(loop, pg)

    async def check() -> None:
        run_id = await start_run(
            pg, SCHEMA, layer_id=layer, trigger="manual", requested_by=None, now=NOW
        )
        assert run_id is not None
        assert await may_swap(pg, SCHEMA, run_id, layer)
        await pg.execute(
            f"UPDATE {SCHEMA}.layer SET deleted_at = now() WHERE id = $1", layer
        )
        assert not await may_swap(pg, SCHEMA, run_id, layer)
        await pg.execute(
            f"UPDATE {SCHEMA}.layer SET deleted_at = NULL WHERE id = $1", layer
        )
        await pg.execute(
            f"UPDATE {SCHEMA}.connection_refresh_run SET outcome = 'ok' WHERE id = $1",
            run_id,
        )
        assert not await may_swap(pg, SCHEMA, run_id, layer)

    loop.run_until_complete(check())


def test_running_run(loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection) -> None:
    layer = _add_copy(loop, pg)
    other = _add_copy(loop, pg)

    async def check() -> None:
        run_id = await start_run(
            pg, SCHEMA, layer_id=layer, trigger="manual", requested_by=None, now=NOW
        )
        assert run_id is not None
        assert await running_run(pg, SCHEMA, run_id, layer)
        assert not await running_run(pg, SCHEMA, run_id, other)
        assert not await running_run(pg, SCHEMA, uuid.uuid4(), layer)
        await pg.execute(
            f"UPDATE {SCHEMA}.connection_refresh_run SET outcome = 'ok' WHERE id = $1",
            run_id,
        )
        assert not await running_run(pg, SCHEMA, run_id, layer)

    loop.run_until_complete(check())


def test_schema_names_are_checked() -> None:
    with pytest.raises(ValueError):
        asyncio.new_event_loop().run_until_complete(
            copy_state(MagicMock(), "customer; DROP", uuid.uuid4())
        )


def _job_grants() -> list[tuple[str, str, list[str] | None]]:
    """What goat_job_grants.sql grants jobs on the tables the refresh job
    reads and writes: the write set (each written table also read, except
    connection, read to its listed columns) and the read-only list."""
    source = GRANTS_SQL.read_text()
    found: list[tuple[str, str, list[str] | None]] = []
    for table, privilege, columns in re.findall(
        r"\('(connection|connection_layer|connection_refresh_run|layer)',\s*"
        r"'(SELECT|INSERT|UPDATE|DELETE)',\s*(NULL(?:::text\[\])?|ARRAY\[[^\]]*\])\)",
        source,
    ):
        names = None if columns.startswith("NULL") else re.findall(r"'(\w+)'", columns)
        found.append((table, privilege, names))
        if privilege != "SELECT" and table != "connection":
            found.append((table, "SELECT", None))
    read_only = re.search(
        r"read_only CONSTANT text\[\] := ARRAY\[(.*?)\];", source, re.S
    )
    assert read_only is not None
    for table in re.findall(r"'(\w+)'", read_only.group(1)):
        found.append((table, "SELECT", None))
    assert {
        ("organization", "SELECT"),
        ("user", "SELECT"),
        ("connection", "SELECT"),
    } <= {(t, p) for t, p, _ in found}
    return found


@pytest.fixture
def job_role(loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection) -> Iterator[str]:
    """A throwaway role holding what goat_job_grants() gives tools jobs on
    the scratch tables (columns the scratch tables lack are skipped, as the
    function skips them)."""

    async def create() -> None:
        await pg.execute(f"DROP ROLE IF EXISTS {JOB_ROLE}")
        await pg.execute(f"CREATE ROLE {JOB_ROLE} NOLOGIN")
        await pg.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {JOB_ROLE}")
        tables = {
            row["table_name"]
            for row in await pg.fetch(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = $1",
                SCHEMA,
            )
        }
        for table, privilege, columns in _job_grants():
            if table not in tables:
                continue
            listed = ""
            if columns:
                present = {
                    row["column_name"]
                    for row in await pg.fetch(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = $1 AND table_name = $2",
                        SCHEMA,
                        table,
                    )
                }
                kept = [name for name in columns if name in present]
                if not kept:
                    continue
                listed = f" ({', '.join(kept)})"
            await pg.execute(
                f'GRANT {privilege}{listed} ON {SCHEMA}."{table}" TO {JOB_ROLE}'
            )

    async def drop() -> None:
        await pg.execute("RESET ROLE")
        await pg.execute(f"DROP OWNED BY {JOB_ROLE}")
        await pg.execute(f"DROP ROLE {JOB_ROLE}")

    loop.run_until_complete(create())
    try:
        yield JOB_ROLE
    finally:
        loop.run_until_complete(drop())


def test_the_job_login_can_read_the_copy(
    loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection, job_role: str
) -> None:
    """What the job reads before it validates, under the privileges
    goat_job_grants() gives tools jobs."""
    layer = _add_copy(loop, pg)

    async def check() -> None:
        run_id = await start_run(
            pg, SCHEMA, layer_id=layer, trigger="manual", requested_by=None, now=NOW
        )
        assert run_id is not None
        await pg.execute(f"SET ROLE {job_role}")
        try:
            assert await running_run(pg, SCHEMA, run_id, layer)
            assert await may_swap(pg, SCHEMA, run_id, layer)
            state = await copy_state(pg, SCHEMA, layer)
            assert state is not None and state.storage_total_mb == 1000.0
            assert not state.entry_gone
        finally:
            await pg.execute("RESET ROLE")

    loop.run_until_complete(check())


# The whole run, as the job's login


THREE_POINTS = (
    "SELECT * FROM (VALUES "
    "('a', ST_Point(11.5, 48.1)), ('b', ST_Point(11.6, 48.2)), "
    "('c', ST_Point(11.7, 48.3))) v(name, geometry)"
)


@pytest.fixture
def lake(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    data = tmp_path / "data"
    data.mkdir()
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL ducklake; LOAD ducklake")
    con.execute(
        f"ATTACH 'ducklake:{tmp_path / 'meta.ducklake'}' AS lake (DATA_PATH '{data}')"
    )
    yield con
    con.close()


def _new_copy(
    loop: asyncio.AbstractEventLoop,
    pg: asyncpg.Connection,
    lake: duckdb.DuckDBPyConnection,
) -> tuple[uuid.UUID, str]:
    """A copy of two points; returns the layer and its table name."""
    layer = _add_copy(loop, pg)
    table = f"t_{layer.hex}"
    lake.execute(
        f"CREATE TABLE lake.main.{table} AS SELECT * FROM (VALUES "
        "('a', ST_Point(11.5, 48.1)), ('b', ST_Point(11.6, 48.2))) v(name, geometry)"
    )
    return layer, table


def _job(
    loop: asyncio.AbstractEventLoop,
    pg: asyncpg.Connection,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    layer: uuid.UUID,
    table: str,
    read: str,
    role: str,
) -> tuple[uuid.UUID, dict[str, Any], int | None, int | None]:
    """A manual run of ``layer`` and the job, as ``role``, reading ``read``;
    returns the run, the output and the table's snapshot before and after."""
    owner = loop.run_until_complete(
        pg.fetchval(f"SELECT user_id FROM {SCHEMA}.layer WHERE id = $1", layer)
    )
    run_id = loop.run_until_complete(
        start_run(
            pg, SCHEMA, layer_id=layer, trigger="manual", requested_by=None, now=NOW
        )
    )
    assert run_id is not None
    parquet = tmp_path / f"read_{run_id.hex}.parquet"
    lake.execute(f"COPY ({read}) TO '{parquet}' (FORMAT parquet)")
    source = ConnectionSource(
        address="https://geo.example.org/wfs",
        auth=UpstreamAuth("none", "geo.example.org"),
        private_hosts=frozenset(),
        secrets=[],
    )

    settings = MagicMock()
    settings.customer_schema = SCHEMA
    settings.ducklake_catalog_schema = "main"
    settings.pmtiles_enabled = False
    runner = LayerUpdateRunner()
    runner.settings = settings
    runner._duckdb_con = lake

    async def as_job(conn: asyncpg.Connection) -> None:
        await conn.execute(f"SET ROLE {role}")

    async def pool() -> asyncpg.Pool:
        return await asyncpg.create_pool(
            **_connect_kwargs(), min_size=1, max_size=2, init=as_job
        )

    before = runner._get_ducklake_snapshot_id("main", table)
    with (
        patch.object(runner, "get_postgres_pool", side_effect=pool),
        patch.object(
            runner, "resolve_layer_table_path", return_value=f"lake.main.{table}"
        ),
        patch(
            "goatlib.connections.source.load_layer_source",
            new_callable=AsyncMock,
            return_value=(source, "app:spielplaetze"),
        ),
        patch(
            "goatlib.connections.source.run_wfs_copy",
            new_callable=AsyncMock,
            return_value=WfsCopy(
                parquet=parquet,
                metadata=DatasetMetadata(path=str(parquet), source_type="vector"),
                route="json",
                resource=WfsResource(type_name="app:spielplaetze"),
            ),
        ),
    ):
        output = runner.run(
            LayerUpdateParams(
                user_id=str(owner), layer_id=str(layer), run_id=str(run_id)
            )
        )
    after = runner._get_ducklake_snapshot_id("main", table)
    return run_id, output, before, after


def _row(
    loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection, sql: str, key: uuid.UUID
) -> dict[str, Any]:
    row = loop.run_until_complete(pg.fetchrow(sql, key))
    assert row is not None
    return dict(row)


def _run(
    loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection, run_id: uuid.UUID
) -> dict[str, Any]:
    return _row(
        loop, pg, f"SELECT * FROM {SCHEMA}.connection_refresh_run WHERE id = $1", run_id
    )


def _copy_row(
    loop: asyncio.AbstractEventLoop, pg: asyncpg.Connection, layer: uuid.UUID
) -> dict[str, Any]:
    return _row(
        loop, pg, f"SELECT * FROM {SCHEMA}.connection_layer WHERE layer_id = $1", layer
    )


def test_ok_writes_run(
    loop: asyncio.AbstractEventLoop,
    pg: asyncpg.Connection,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    job_role: str,
) -> None:
    """A run as the job's login: ok, then the same read again is Unchanged
    (the swap's updated_at and the run's last_success_at share the
    database's clock)."""
    layer, table = _new_copy(loop, pg, lake)
    run_id, output, before, after = _job(
        loop, pg, lake, tmp_path, layer, table, THREE_POINTS, job_role
    )

    assert output["updated"] is True, output
    assert (output["outcome"], output["run_id"]) == ("ok", str(run_id))
    run = _run(loop, pg, run_id)
    assert (run["outcome"], run["reason"], run["rows"]) == ("ok", None, 3)
    assert run["message"] == "Refreshed Spielplätze: 3 rows in 0 s."
    assert run["finished_at"] is not None
    copy = _copy_row(loop, pg, layer)
    assert copy["refresh_status"] == "updated"
    assert copy["source_version"].startswith("3:")
    stored = _row(loop, pg, f"SELECT * FROM {SCHEMA}.layer WHERE id = $1", layer)
    assert copy["last_success_at"] >= stored["updated_at"]
    assert after != before
    assert stored["feature_layer_geometry_type"] == "point"
    assert stored["size"] == (tmp_path / f"read_{run_id.hex}.parquet").stat().st_size

    again, output, before, after = _job(
        loop, pg, lake, tmp_path, layer, table, THREE_POINTS, job_role
    )

    assert (_run(loop, pg, again)["outcome"], output["updated"]) == ("unchanged", False)
    assert after == before


def test_edits_while_off_are_replaced(
    loop: asyncio.AbstractEventLoop,
    pg: asyncpg.Connection,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    job_role: str,
) -> None:
    """A copy edited in GOAT after its last good read (Keep updated was off)
    is replaced by the next read even when the source did not change."""
    layer, table = _new_copy(loop, pg, lake)
    first, *_ = _job(loop, pg, lake, tmp_path, layer, table, THREE_POINTS, job_role)
    assert _run(loop, pg, first)["outcome"] == "ok"
    # An edit: geoapi's feature write, stamped by the database's clock.
    lake.execute(f"DELETE FROM lake.main.{table} WHERE name = 'c'")
    loop.run_until_complete(
        pg.execute(f"UPDATE {SCHEMA}.layer SET updated_at = now() WHERE id = $1", layer)
    )

    second, output, before, after = _job(
        loop, pg, lake, tmp_path, layer, table, THREE_POINTS, job_role
    )

    assert _run(loop, pg, second)["outcome"] == "ok"
    assert output["updated"] is True
    assert after != before
    row = lake.execute(f"SELECT count(*) FROM lake.main.{table}").fetchone()
    assert row is not None and row[0] == 3


def test_zero_rows_holds_the_copy(
    loop: asyncio.AbstractEventLoop,
    pg: asyncpg.Connection,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    job_role: str,
) -> None:
    layer, table = _new_copy(loop, pg, lake)
    run_id, output, before, after = _job(
        loop, pg, lake, tmp_path, layer, table, f"{THREE_POINTS} WHERE false", job_role
    )

    assert (output["updated"], output["outcome"], output["reason"]) == (
        False,
        "held",
        "zero_rows",
    )
    run = _run(loop, pg, run_id)
    assert (run["outcome"], run["reason"], run["rows"]) == ("held", "zero_rows", 0)
    copy = _copy_row(loop, pg, layer)
    assert copy["refresh_status"] == "needs_review"
    assert copy["source_version"] == "2:1"
    assert after == before
    stored = _row(loop, pg, f"SELECT * FROM {SCHEMA}.layer WHERE id = $1", layer)
    assert stored["size"] == 4096


def test_a_trashed_entry_is_skipped(
    loop: asyncio.AbstractEventLoop,
    pg: asyncpg.Connection,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    job_role: str,
) -> None:
    layer, table = _new_copy(loop, pg, lake)
    loop.run_until_complete(
        pg.execute(
            f"UPDATE {SCHEMA}.connection SET deleted_at = now() WHERE id = "
            f"(SELECT connection_id FROM {SCHEMA}.connection_layer WHERE layer_id = $1)",
            layer,
        )
    )

    run_id, output, before, after = _job(
        loop, pg, lake, tmp_path, layer, table, THREE_POINTS, job_role
    )

    run = _run(loop, pg, run_id)
    assert (run["outcome"], run["reason"]) == ("skipped", "source_trashed")
    assert _copy_row(loop, pg, layer)["failure_count"] == 0
    assert after == before
