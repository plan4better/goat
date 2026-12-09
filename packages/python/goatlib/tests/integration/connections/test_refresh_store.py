"""The refresh run store against Postgres: claims, runs, pause, recovery and
housekeeping.

Runs on a throwaway schema in the ``goat_unittest`` database, dropped at the
end: ``connection_layer``, ``connection_refresh_run``,
``connection_job_grant`` and ``child_job_parent`` as migration 0028 creates
them (its CHECK constraints and the partial unique index on running runs
verbatim), with the columns of ``connection``, ``layer`` and ``user`` the
store reads. One test runs ``finish_run`` as a throwaway role holding exactly
the privileges core's ``goat_job_grants()`` gives tools jobs on these tables,
since the refresh job writes its own outcome with its job login. Run with the
repository's ``.env`` in the environment:
    set -a; . ../../../.env; set +a
    uv run --no-sync pytest tests/integration/connections/test_refresh_store.py -m integration -v
With POSTGRES_TRANSACTION_POOLER set, POSTGRES_SERVER and POSTGRES_PORT name
a pooler in transaction mode and every connection here goes through it
without a statement cache (as processes connects); the pooler test runs only
then.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from goatlib.config.postgres import asyncpg_connect_args, transaction_pooler_enabled
from goatlib.connections.model import NO_LONGER_OFFERED_BY_THE_SERVER
from goatlib.connections.refresh import MESSAGES, PAUSE_AFTER, RunResult
from goatlib.connections.refresh_store import (
    Capacity,
    Claim,
    attach_run_job,
    claim_due,
    claim_of_run,
    finish_run,
    finish_run_of_job,
    housekeeping,
    record_skip,
    recover_stale,
    start_run,
    start_runs,
)
from goatlib.connections.schedule import Schedule, next_refresh_at

DATABASE = "goat_unittest"
PID = os.getpid()
SCHEMA = f"refresh_store_test_{PID}"
JOB_ROLE = f"goat_job_test_{PID}_refresh"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))
POOLER = transaction_pooler_enabled()
BER = "Europe/Berlin"
#: 01:30 in Berlin: inside the night window, which ends at 04:00 UTC.
NOW = datetime(2027, 3, 1, 0, 30, tzinfo=timezone.utc)
WIDE = Capacity(total=100, per_connection=100, per_host=100)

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
    # The fixtures run on the session loop (asyncio_default_fixture_loop_scope).
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.skipif(
        not _database_reachable(), reason=f"no database at {HOST}:{PORT}"
    ),
]

_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}."user" (
    id uuid PRIMARY KEY,
    organization_id uuid
);
CREATE TABLE {SCHEMA}.layer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL DEFAULT 'layer',
    user_id uuid REFERENCES {SCHEMA}."user" (id) ON DELETE SET NULL,
    deleted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL DEFAULT 'test',
    kind text NOT NULL DEFAULT 'wfs',
    url text NOT NULL,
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
    CONSTRAINT ck_connection_layer_schedule_freq
        CHECK (schedule_freq IN ('off', 'hourly', 'daily', 'weekly', 'monthly')),
    CONSTRAINT ck_connection_layer_schedule_time
        CHECK (schedule_time IN ('06:00', '12:00', '18:00')),
    CONSTRAINT ck_connection_layer_schedule_weekday
        CHECK (schedule_weekday BETWEEN 1 AND 7),
    CONSTRAINT ck_connection_layer_schedule_monthday
        CHECK (schedule_monthday IN (1, 5, 10, 15, 20, 28)),
    CONSTRAINT ck_connection_layer_refresh_status
        CHECK (refresh_status IN ('updated', 'refreshing', 'paused', 'needs_review')),
    CONSTRAINT ck_connection_layer_waive_check
        CHECK (waive_check IN ('column_removed', 'zero_rows'))
);
CREATE INDEX ix_connection_layer_due ON {SCHEMA}.connection_layer (next_refresh_at)
    WHERE next_refresh_at IS NOT NULL;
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
CREATE TABLE {SCHEMA}.connection_job_grant (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    connection_id uuid,
    job_id text,
    ciphertext bytea NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE TABLE {SCHEMA}.child_job_parent (
    job_id text PRIMARY KEY,
    script_path text NOT NULL,
    user_id uuid NOT NULL,
    expires_at timestamptz NOT NULL
);
"""


async def connect() -> asyncpg.Connection:
    return await asyncpg.connect(
        host=HOST,
        port=PORT,
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", "postgres"),
        database=DATABASE,
        timeout=5,
        **asyncpg_connect_args("goat-refresh-store-test", POOLER),
    )


@pytest.fixture
async def pg() -> AsyncIterator[asyncpg.Connection]:
    try:
        conn = await connect()
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await conn.execute(_DDL)
    try:
        yield conn
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await conn.close()


# Fixtures in the scratch schema


async def add_user(pg: asyncpg.Connection) -> uuid.UUID:
    user = uuid.uuid4()
    await pg.execute(
        f'INSERT INTO {SCHEMA}."user" (id, organization_id) VALUES ($1, $2)',
        user,
        uuid.uuid4(),
    )
    return user


async def add_connection(
    pg: asyncpg.Connection,
    url: str = "https://geo.example.org/wfs",
    *,
    parent_id: uuid.UUID | None = None,
    deleted: bool = False,
) -> uuid.UUID:
    return await pg.fetchval(
        f"INSERT INTO {SCHEMA}.connection (url, parent_id, deleted_at, updated_at) "
        "VALUES ($1, $2, $3, $4) RETURNING id",
        url,
        parent_id,
        NOW - timedelta(days=3) if deleted else None,
        NOW - timedelta(days=10),
    )


async def add_copy(
    pg: asyncpg.Connection,
    connection_id: uuid.UUID,
    *,
    freq: str = "daily",
    due: datetime | None = NOW,
    weekday: int | None = None,
    owner: uuid.UUID | None = None,
    failure_count: int = 0,
    refresh_status: str = "updated",
    review: dict[str, Any] | None = None,
) -> uuid.UUID:
    if owner is None:
        owner = await add_user(pg)
    layer = await pg.fetchval(
        f"INSERT INTO {SCHEMA}.layer (user_id) VALUES ($1) RETURNING id", owner
    )
    await pg.execute(
        f"INSERT INTO {SCHEMA}.connection_layer (layer_id, connection_id, "
        "schedule_freq, schedule_weekday, schedule_tz, next_refresh_at, "
        "failure_count, refresh_status, review) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb)",
        layer,
        connection_id,
        freq,
        weekday,
        BER,
        due,
        failure_count,
        refresh_status,
        json.dumps(review) if review is not None else None,
    )
    return layer


async def copy_row(pg: asyncpg.Connection, layer: uuid.UUID) -> dict[str, Any]:
    row = dict(
        await pg.fetchrow(
            f"SELECT * FROM {SCHEMA}.connection_layer WHERE layer_id = $1", layer
        )
    )
    if isinstance(row["review"], str):
        row["review"] = json.loads(row["review"])
    return row


async def runs(pg: asyncpg.Connection, layer: uuid.UUID) -> list[dict[str, Any]]:
    rows = await pg.fetch(
        f"SELECT * FROM {SCHEMA}.connection_refresh_run WHERE layer_id = $1 "
        "ORDER BY started_at, finished_at NULLS LAST",
        layer,
    )
    return [dict(row) for row in rows]


async def connection_row(pg: asyncpg.Connection, cid: uuid.UUID) -> dict[str, Any]:
    return dict(
        await pg.fetchrow(f"SELECT * FROM {SCHEMA}.connection WHERE id = $1", cid)
    )


def slot(layer: uuid.UUID, *, after: datetime = NOW, freq: str = "daily") -> datetime:
    found = next_refresh_at(Schedule(freq=freq, tz=BER), layer, after=after)  # type: ignore[arg-type]
    assert found is not None
    return found


async def claim(
    pg: asyncpg.Connection, capacity: Capacity = Capacity(), now: datetime = NOW
) -> list[Claim]:
    claims = await claim_due(pg, SCHEMA, now=now, capacity=capacity, default_tz=None)
    assert claims is not None
    return claims


async def finish(
    pg: asyncpg.Connection, run_id: uuid.UUID, result: RunResult, now: datetime = NOW
) -> None:
    await finish_run(pg, SCHEMA, run_id, result, now=now, default_tz=None)


async def manual(
    pg: asyncpg.Connection, layer: uuid.UUID, trigger: str = "manual"
) -> uuid.UUID:
    run = await start_run(
        pg,
        SCHEMA,
        layer_id=layer,
        trigger=trigger,
        requested_by=None,
        now=NOW,  # type: ignore[arg-type]
    )
    assert run is not None
    return run


# Claims


async def _claim_concurrently(
    pg: asyncpg.Connection, make: Callable[[], Awaitable[asyncpg.Connection]]
) -> None:
    cid = await add_connection(pg)
    layers = {await add_copy(pg, cid) for _ in range(20)}
    first, second = await make(), await make()
    try:
        results = await asyncio.gather(
            claim_due(first, SCHEMA, now=NOW, capacity=WIDE, default_tz=None),
            claim_due(second, SCHEMA, now=NOW, capacity=WIDE, default_tz=None),
        )
    finally:
        await first.close()
        await second.close()
    claimed = [c.layer_id for result in results if result for c in result]
    assert sorted(claimed) == sorted(layers)
    # One tick may find the lock taken (None) or, a moment later, nothing
    # left to claim ([]); either way no layer is claimed twice.
    assert all(result is None or isinstance(result, list) for result in results)
    for layer in layers:
        (run,) = await runs(pg, layer)
        assert (run["outcome"], run["trigger"]) == ("running", "schedule")
    total = await pg.fetchval(f"SELECT count(*) FROM {SCHEMA}.connection_refresh_run")
    assert total == 20


async def test_two_claimers_one_run(pg: asyncpg.Connection) -> None:
    await _claim_concurrently(pg, connect)


@pytest.mark.skipif(
    not POOLER, reason="set POSTGRES_TRANSACTION_POOLER and point POSTGRES_PORT at it"
)
async def test_claim_via_pooler(pg: asyncpg.Connection) -> None:
    """Through the pooler each statement may run on another server session:
    the advisory lock is transaction-scoped and no statement is prepared."""
    await _claim_concurrently(pg, connect)


async def test_claim_contents(pg: asyncpg.Connection) -> None:
    parent = await add_connection(pg, "https://ows.example.org/ogc")
    child = await add_connection(
        pg, "https://ows.example.org/wfs?service=WFS", parent_id=parent
    )
    owner = await add_user(pg)
    layer = await add_copy(pg, child, owner=owner)

    (claimed,) = await claim(pg)

    org = await pg.fetchval(
        f'SELECT organization_id FROM {SCHEMA}."user" WHERE id = $1', owner
    )
    assert claimed.layer_id == layer
    assert (claimed.connection_id, claimed.entry_id) == (child, parent)
    assert (claimed.owner_id, claimed.organization_id) == (owner, org)
    assert claimed.host == "ows.example.org"
    (run,) = await runs(pg, layer)
    assert run["id"] == claimed.run_id and run["batch_id"] == claimed.batch_id
    assert (run["started_at"], run["connection_id"]) == (NOW, child)
    assert run["requested_by"] is None and run["job_id"] is None
    row = await copy_row(pg, layer)
    assert row["refresh_status"] == "refreshing"
    assert row["next_refresh_at"] == slot(layer)


async def test_claim_skips_what_is_not_due(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    later = await add_copy(pg, cid, due=NOW + timedelta(minutes=1))
    unscheduled = await add_copy(pg, cid, freq="off", due=None)
    gone = await add_copy(pg, cid)
    await pg.execute(
        f"UPDATE {SCHEMA}.layer SET deleted_at = $2 WHERE id = $1", gone, NOW
    )
    running = await add_copy(pg, cid)
    await manual(pg, running)
    orphan = await add_copy(pg, cid)
    await pg.execute(
        f"UPDATE {SCHEMA}.connection_layer SET connection_id = NULL "
        "WHERE layer_id = $1",
        orphan,
    )

    # A copy with a running run is left to it, also when its entry is trashed
    # meanwhile: no skip is written beside the run, its slot stays.
    trashed = await add_connection(pg, "https://old.example.org/wfs", deleted=True)
    running_in_trash = await add_copy(pg, trashed)
    await manual(pg, running_in_trash)

    assert await claim(pg, WIDE) == []
    for layer in (later, unscheduled, gone, orphan):
        assert await runs(pg, layer) == []
    assert len(await runs(pg, running)) == 1
    assert len(await runs(pg, running_in_trash)) == 1
    assert (await copy_row(pg, running_in_trash))["next_refresh_at"] == NOW


async def test_claim_returns_none_while_another_tick_holds_the_lock(
    pg: asyncpg.Connection,
) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    holder = await connect()
    try:
        async with holder.transaction():
            assert await holder.fetchval(
                "SELECT pg_try_advisory_xact_lock("
                "hashtextextended('goat.connection_refresh_dispatch', 0))"
            )
            assert (
                await claim_due(pg, SCHEMA, now=NOW, capacity=WIDE, default_tz=None)
                is None
            )
    finally:
        await holder.close()
    assert await runs(pg, layer) == []
    assert len(await claim(pg)) == 1


async def test_capacity(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layers = [await add_copy(pg, cid, due=NOW - timedelta(minutes=i)) for i in range(5)]

    claimed = await claim(pg)

    assert len(claimed) == 2
    # Oldest due first.
    assert {c.layer_id for c in claimed} == set(layers[3:])
    assert claimed[0].batch_id == claimed[1].batch_id
    for i, layer in enumerate(layers[:3]):
        row = await copy_row(pg, layer)
        assert row["next_refresh_at"] == NOW - timedelta(minutes=i)
        assert row["refresh_status"] == "updated"
        assert await runs(pg, layer) == []
    # Running runs count on the next tick.
    assert await claim(pg) == []


async def test_capacity_in_total(pg: asyncpg.Connection) -> None:
    entries = [
        await add_connection(pg, f"https://geo{i}.example.org/wfs") for i in range(6)
    ]
    for cid in entries:
        await add_copy(pg, cid)
        await add_copy(pg, cid)

    claimed = await claim(pg)

    assert len(claimed) == 10
    # One batch per entry. Which two copies wait depends on the random layer
    # ids, so five or six entries are claimed.
    entries = {c.entry_id for c in claimed}
    assert len({c.batch_id for c in claimed}) == len(entries)
    assert len({(c.entry_id, c.batch_id) for c in claimed}) == len(entries)
    assert await claim(pg) == []


async def test_capacity_per_host(pg: asyncpg.Connection) -> None:
    one = await add_connection(pg, "https://geo.example.org/wfs")
    two = await add_connection(pg, "https://GEO.example.org/other")
    three = await add_connection(pg, "https://maps.example.com/wfs")
    for cid in (one, two, three):
        await add_copy(pg, cid)
        await add_copy(pg, cid)

    claimed = await claim(pg)

    hosts = sorted(c.host for c in claimed)
    assert hosts == ["geo.example.org"] * 2 + ["maps.example.com"] * 2


async def test_queued_off_copy_claimed_as_manual(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    off = await add_copy(pg, cid, freq="off", due=NOW)
    daily = await add_copy(pg, cid, due=NOW)

    claimed = await claim(pg)

    assert {c.layer_id for c in claimed} == {off, daily}
    (off_run,) = await runs(pg, off)
    (daily_run,) = await runs(pg, daily)
    assert off_run["trigger"] == "manual"
    assert daily_run["trigger"] == "schedule"
    assert (await copy_row(pg, off))["next_refresh_at"] is None
    assert (await copy_row(pg, daily))["next_refresh_at"] == slot(daily)


async def test_broken_schedule_is_skipped_and_not_claimed_again(
    pg: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    """A weekly row without a weekday reads as off; claimed because its stale
    next_refresh_at was due, it is skipped once and its slot cleared."""
    cid = await add_connection(pg)
    broken = await add_copy(pg, cid, freq="weekly", weekday=None, failure_count=1)

    assert await claim(pg) == []

    (run,) = await runs(pg, broken)
    assert (run["outcome"], run["reason"], run["finished_at"]) == ("skipped", None, NOW)
    assert run["message"]
    row = await copy_row(pg, broken)
    assert row["next_refresh_at"] is None
    assert (row["failure_count"], row["refresh_status"]) == (1, "updated")
    assert await claim(pg, now=NOW + timedelta(minutes=1)) == []
    assert len(await runs(pg, broken)) == 1


async def test_trashed_entry_skipped(pg: asyncpg.Connection) -> None:
    parent = await add_connection(pg, "https://ows.example.org/ogc", deleted=True)
    child = await add_connection(pg, "https://ows.example.org/wfs", parent_id=parent)
    layer = await add_copy(pg, child, failure_count=2)
    trashed_off = await add_copy(pg, child, freq="off", due=NOW)

    assert await claim(pg) == []

    (run,) = await runs(pg, layer)
    assert (run["outcome"], run["reason"]) == ("skipped", "source_trashed")
    assert (run["started_at"], run["finished_at"], run["trigger"]) == (
        NOW,
        NOW,
        "schedule",
    )
    row = await copy_row(pg, layer)
    assert row["failure_count"] == 2
    assert row["next_refresh_at"] == slot(layer)
    assert row["refresh_status"] == "updated"
    (off_run,) = await runs(pg, trashed_off)
    assert (off_run["reason"], off_run["trigger"]) == ("source_trashed", "manual")
    assert (await copy_row(pg, trashed_off))["next_refresh_at"] is None


# Starting, attaching, finishing


async def test_refreshing_already(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, freq="off", due=None)
    asker = uuid.uuid4()

    run = await start_run(
        pg, SCHEMA, layer_id=layer, trigger="manual", requested_by=asker, now=NOW
    )

    assert run is not None
    assert (await copy_row(pg, layer))["refresh_status"] == "refreshing"
    (row,) = await runs(pg, layer)
    assert (row["trigger"], row["requested_by"], row["connection_id"]) == (
        "manual",
        asker,
        cid,
    )
    again = await start_run(
        pg, SCHEMA, layer_id=layer, trigger="retry", requested_by=asker, now=NOW
    )
    assert again is None
    assert len(await runs(pg, layer)) == 1


async def test_start_run_needs_a_copy(pg: asyncpg.Connection) -> None:
    with pytest.raises(LookupError):
        await start_run(
            pg,
            SCHEMA,
            layer_id=uuid.uuid4(),
            trigger="manual",
            requested_by=None,
            now=NOW,
        )


async def test_attach_run_job(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    run = await manual(pg, layer)

    await attach_run_job(pg, SCHEMA, run, "job-1")

    assert (await runs(pg, layer))[0]["job_id"] == "job-1"
    await pg.execute(
        f"INSERT INTO {SCHEMA}.connection_job_grant (connection_id, job_id, "
        "ciphertext, expires_at) VALUES ($1, 'job-1', '\\x00', $2)",
        cid,
        NOW - timedelta(seconds=1),
    )
    counts = await housekeeping(pg, SCHEMA, now=NOW, daily=False)
    (row,) = await runs(pg, layer)
    assert (row["outcome"], row["reason"]) == ("skipped", "queue_wait")
    assert row["message"] == MESSAGES["queue_wait"]
    assert counts["grants"] == 1 and counts["queue_wait"] == 1


async def test_attach_to_a_finished_run_changes_nothing(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    run = await manual(pg, layer)
    await finish(pg, run, RunResult(outcome="cancelled"))

    await attach_run_job(pg, SCHEMA, run, "late-job")

    assert (await runs(pg, layer))[0]["job_id"] is None


async def test_ok_run_writes_its_fields(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(
        pg, cid, failure_count=2, review={"reason": "zero_rows", "detail": None}
    )
    await pg.execute(
        f"UPDATE {SCHEMA}.connection_layer SET waive_check = 'zero_rows' WHERE layer_id = $1",
        layer,
    )
    (claimed,) = await claim(pg)
    result = RunResult(
        outcome="ok",
        message="Refreshed: 3 rows",
        rows=3,
        bytes=1_024,
        pages=1,
        source_version="3:42",
    )

    await finish(pg, claimed.run_id, result, now=NOW + timedelta(minutes=2))

    (run,) = await runs(pg, layer)
    assert run["finished_at"] == NOW + timedelta(minutes=2)
    assert (run["outcome"], run["reason"], run["message"]) == (
        "ok",
        None,
        "Refreshed: 3 rows",
    )
    assert (run["rows"], run["bytes"], run["pages"], run["capped"]) == (
        3,
        1_024,
        1,
        False,
    )
    row = await copy_row(pg, layer)
    assert row["refresh_status"] == "updated"
    assert (row["failure_count"], row["review"], row["waive_check"]) == (0, None, None)
    assert (
        row["last_success_at"] == row["last_refresh_at"] == NOW + timedelta(minutes=2)
    )
    assert row["source_version"] == "3:42"
    assert row["next_refresh_at"] == slot(layer)


async def test_a_run_finishes_once(pg: asyncpg.Connection) -> None:
    """housekeeping and the redeem route may both finish one run."""
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    run = await manual(pg, layer)

    await finish(pg, run, RunResult(outcome="failed", reason="timeout"))
    await finish(pg, run, RunResult(outcome="failed", reason="unreachable"))

    (row,) = await runs(pg, layer)
    assert row["reason"] == "timeout"
    assert (await copy_row(pg, layer))["failure_count"] == 1


async def test_message_is_cut(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    run = await manual(pg, layer)

    await finish(
        pg, run, RunResult(outcome="failed", reason="timeout", message="x" * 900)
    )

    assert len((await runs(pg, layer))[0]["message"]) == 500


async def test_pause_after_three(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    failed = RunResult(outcome="failed", reason="timeout")
    for i in range(PAUSE_AFTER):
        (claimed,) = await claim(pg, now=NOW + timedelta(days=i))
        await finish(pg, claimed.run_id, failed, now=NOW + timedelta(days=i))
        row = await copy_row(pg, layer)
        assert row["failure_count"] == i + 1
        if i + 1 < PAUSE_AFTER:
            assert row["refresh_status"] == "updated"
            assert row["next_refresh_at"] is not None
            await pg.execute(
                f"UPDATE {SCHEMA}.connection_layer SET next_refresh_at = $2 "
                "WHERE layer_id = $1",
                layer,
                NOW + timedelta(days=i + 1),
            )
    row = await copy_row(pg, layer)
    assert (row["refresh_status"], row["next_refresh_at"]) == ("paused", None)

    retry = await manual(pg, layer, "retry")
    await finish(pg, retry, failed, now=NOW + timedelta(days=4))

    row = await copy_row(pg, layer)
    assert row["failure_count"] == PAUSE_AFTER
    assert (row["refresh_status"], row["next_refresh_at"]) == ("paused", None)


@pytest.mark.parametrize(
    "reason", ["credits", "storage", "owner_missing", "queue_wait", "source_trashed"]
)
async def test_not_counted(pg: asyncpg.Connection, reason: str) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, failure_count=1)
    outcome = "held" if reason in ("storage", "owner_missing") else "skipped"
    for _ in range(5):
        await record_skip(
            pg,
            SCHEMA,
            layer_id=layer,
            trigger="schedule",
            outcome=outcome,  # type: ignore[arg-type]
            reason=reason,  # type: ignore[arg-type]
            requested_by=None,
            now=NOW,
            default_tz=None,
        )
    assert (await copy_row(pg, layer))["failure_count"] == 1
    finished = await runs(pg, layer)
    assert len(finished) == 5
    assert {(r["outcome"], r["reason"]) for r in finished} == {(outcome, reason)}
    assert all(r["job_id"] is None and r["finished_at"] == NOW for r in finished)


async def test_cancelled_not_counted(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, failure_count=2)
    run = await manual(pg, layer)

    await finish(pg, run, RunResult(outcome="cancelled"))

    row = await copy_row(pg, layer)
    assert (row["failure_count"], row["refresh_status"]) == (2, "updated")


async def test_record_skip_finishes_the_claimed_run(pg: asyncpg.Connection) -> None:
    """The dispatcher's owner and credit checks come after the claim: the
    claimed run is the one that ends, no second run is written."""
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    (claimed,) = await claim(pg)

    run = await record_skip(
        pg,
        SCHEMA,
        layer_id=layer,
        trigger="schedule",
        outcome="held",
        reason="owner_missing",
        requested_by=None,
        now=NOW,
        default_tz=None,
    )

    assert run == claimed.run_id
    (row,) = await runs(pg, layer)
    assert (row["outcome"], row["reason"]) == ("held", "owner_missing")
    assert row["message"] == MESSAGES["owner_missing"]
    copy = await copy_row(pg, layer)
    assert copy["refresh_status"] == "needs_review"
    assert copy["review"] == {"reason": "owner_missing", "detail": None}
    assert copy["next_refresh_at"] is None


async def test_record_skip_beside_a_submitted_run_is_refused(
    pg: asyncpg.Connection,
) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    run = await manual(pg, layer)
    await attach_run_job(pg, SCHEMA, run, "job-2")

    with pytest.raises(RuntimeError, match="Refreshing already"):
        await record_skip(
            pg,
            SCHEMA,
            layer_id=layer,
            trigger="manual",
            outcome="skipped",
            reason="credits",
            requested_by=None,
            now=NOW,
            default_tz=None,
        )
    assert len(await runs(pg, layer)) == 1


async def test_zero_rows_keeps_schedule(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    (claimed,) = await claim(pg)
    tonight = (await copy_row(pg, layer))["next_refresh_at"]

    await finish(pg, claimed.run_id, RunResult(outcome="held", reason="zero_rows"))

    row = await copy_row(pg, layer)
    assert row["refresh_status"] == "needs_review"
    assert row["review"] == {"reason": "zero_rows", "detail": None}
    assert row["next_refresh_at"] == tonight == slot(layer)


@pytest.mark.parametrize(
    "reason", ["geometry_changed", "column_removed", "owner_missing"]
)
async def test_hold_stops_schedule(pg: asyncpg.Connection, reason: str) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    (claimed,) = await claim(pg)
    detail = {"columns": ["betreiber"]} if reason == "column_removed" else None

    await finish(
        pg,
        claimed.run_id,
        RunResult(outcome="held", reason=reason, review_detail=detail),  # type: ignore[arg-type]
    )

    row = await copy_row(pg, layer)
    assert row["next_refresh_at"] is None
    assert row["review"] == {"reason": reason, "detail": detail}
    assert row["failure_count"] == 0


async def test_retry_success_unpauses(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, due=None, failure_count=3, refresh_status="paused")
    retry = await manual(pg, layer, "retry")

    await finish(pg, retry, RunResult(outcome="ok", source_version="1:1"))

    row = await copy_row(pg, layer)
    assert (row["refresh_status"], row["failure_count"]) == ("updated", 0)
    assert row["next_refresh_at"] == slot(layer)


async def test_a_failure_keeps_a_needs_review(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    review = {"reason": "zero_rows", "detail": None}
    layer = await add_copy(pg, cid, refresh_status="needs_review", review=review)
    (claimed,) = await claim(pg)

    await finish(pg, claimed.run_id, RunResult(outcome="failed", reason="timeout"))

    row = await copy_row(pg, layer)
    assert (row["refresh_status"], row["review"]) == ("needs_review", review)


# The connection a run reports on


async def test_connection_failure_short_circuit(pg: asyncpg.Connection) -> None:
    parent = await add_connection(pg, "https://ows.example.org/ogc")
    wfs = await add_connection(pg, "https://ows.example.org/wfs", parent_id=parent)
    sibling = await add_connection(pg, "https://ows.example.org/wms", parent_id=parent)
    a = await add_copy(pg, wfs)
    # Tonight in Berlin: before 05:00 local, which is 04:00 UTC.
    b = await add_copy(pg, wfs, due=NOW + timedelta(hours=1))
    c = await add_copy(pg, sibling, due=NOW + timedelta(hours=3, minutes=20))
    tomorrow = await add_copy(pg, wfs, due=NOW + timedelta(hours=23))
    off = await add_copy(pg, wfs, freq="off", due=None)
    # Queued by "Refresh all now" while Off: no scheduled copy, not skipped.
    queued_off = await add_copy(pg, wfs, freq="off", due=NOW + timedelta(hours=1))
    # Running: left to its run.
    busy = await add_copy(pg, wfs, due=NOW + timedelta(hours=1))
    await manual(pg, busy)
    other_entry = await add_copy(
        pg,
        await add_connection(pg, "https://ows.example.org/x"),
        due=NOW + timedelta(hours=1),
    )
    (claimed,) = await claim(pg)
    assert claimed.layer_id == a
    message = "The service could not be reached"

    await finish(
        pg,
        claimed.run_id,
        RunResult(outcome="failed", reason="unreachable", message=message),
    )

    for layer, was in (
        (b, NOW + timedelta(hours=1)),
        (c, NOW + timedelta(hours=3, minutes=20)),
    ):
        (run,) = await runs(pg, layer)
        assert (run["outcome"], run["reason"]) == ("skipped", "connection_failing")
        assert (run["finished_at"], run["batch_id"]) == (NOW, claimed.batch_id)
        row = await copy_row(pg, layer)
        assert row["failure_count"] == 1
        assert row["next_refresh_at"] == slot(layer, after=was)
        assert row["next_refresh_at"] > was
    for layer in (tomorrow, off, queued_off, other_entry):
        assert await runs(pg, layer) == []
        assert (await copy_row(pg, layer))["failure_count"] == 0
    assert [r["outcome"] for r in await runs(pg, busy)] == ["running"]
    assert (await copy_row(pg, busy))["failure_count"] == 0
    assert (await copy_row(pg, a))["failure_count"] == 1
    status = await connection_row(pg, wfs)
    assert (status["status"], status["status_detail"]) == ("failed", message)
    assert status["failing_since"] == status["checked_at"] == NOW
    assert status["updated_at"] == NOW - timedelta(days=10)

    # A later failure keeps the first failing_since.
    run = await manual(pg, a)
    later = NOW + timedelta(hours=2)
    await finish(
        pg,
        run,
        RunResult(outcome="failed", reason="sign_in_refused", message="401"),
        now=later,
    )
    status = await connection_row(pg, wfs)
    assert (status["status"], status["status_detail"]) == ("needs_sign_in", "401")
    assert (status["failing_since"], status["checked_at"]) == (NOW, later)


async def test_ok_sets_reached(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    await pg.execute(
        f"UPDATE {SCHEMA}.connection SET status = 'failed', status_detail = 'x', "
        "failing_since = $2 WHERE id = $1",
        cid,
        NOW - timedelta(days=1),
    )
    layer = await add_copy(pg, cid)
    (claimed,) = await claim(pg)

    await finish(pg, claimed.run_id, RunResult(outcome="ok", source_version="v"))

    row = await connection_row(pg, cid)
    assert (row["status"], row["status_detail"], row["failing_since"]) == (
        "ok",
        None,
        None,
    )
    assert row["reached_at"] == row["checked_at"] == NOW
    assert row["updated_at"] == NOW - timedelta(days=10)
    assert (await copy_row(pg, layer))["refresh_status"] == "updated"


async def test_a_run_leaves_a_service_no_longer_offered(
    pg: asyncpg.Connection,
) -> None:
    """A copy of a service its server no longer offers still runs on its
    schedule; a good run neither clears "No longer offered by the server"
    nor marks the service reached: only an apply on its entry does."""
    cid = await add_connection(pg)
    failing_since = NOW - timedelta(days=1)
    await pg.execute(
        f"UPDATE {SCHEMA}.connection SET status = 'failed', status_detail = $2, "
        "failing_since = $3 WHERE id = $1",
        cid,
        NO_LONGER_OFFERED_BY_THE_SERVER,
        failing_since,
    )
    layer = await add_copy(pg, cid)
    (claimed,) = await claim(pg)

    await finish(pg, claimed.run_id, RunResult(outcome="ok", source_version="v"))

    row = await connection_row(pg, cid)
    assert (row["status"], row["status_detail"], row["failing_since"]) == (
        "failed",
        NO_LONGER_OFFERED_BY_THE_SERVER,
        failing_since,
    )
    assert (row["reached_at"], row["checked_at"]) == (None, None)
    assert (await copy_row(pg, layer))["refresh_status"] == "updated"


async def test_a_hold_after_the_read_clears_a_failed_status(
    pg: asyncpg.Connection,
) -> None:
    """R-T22-2: a failed run, then a run whose read returned zero rows (held):
    the service was reached, so the connection is ok again."""
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    run = await manual(pg, layer)
    await finish(
        pg, run, RunResult(outcome="failed", reason="unreachable", message="gone")
    )
    assert (await connection_row(pg, cid))["status"] == "failed"

    run = await manual(pg, layer)
    later = NOW + timedelta(hours=1)
    await finish(
        pg, run, RunResult(outcome="held", reason="zero_rows", rows=0), now=later
    )

    row = await connection_row(pg, cid)
    assert (row["status"], row["status_detail"], row["failing_since"]) == (
        "ok",
        None,
        None,
    )
    assert row["reached_at"] == row["checked_at"] == later
    assert (await copy_row(pg, layer))["refresh_status"] == "needs_review"


async def test_an_owner_hold_leaves_a_failed_status(pg: asyncpg.Connection) -> None:
    """owner_missing is decided before any read: a failed status stays."""
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    run = await manual(pg, layer)
    await finish(
        pg, run, RunResult(outcome="failed", reason="unreachable", message="gone")
    )

    run = await manual(pg, layer)
    await finish(
        pg,
        run,
        RunResult(outcome="held", reason="owner_missing"),
        now=NOW + timedelta(hours=1),
    )

    row = await connection_row(pg, cid)
    assert (row["status"], row["status_detail"], row["checked_at"]) == (
        "failed",
        "gone",
        NOW,
    )


async def test_other_failures_leave_the_connection(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    other = await add_copy(pg, cid, due=NOW + timedelta(hours=1))
    run = await manual(pg, layer)

    await finish(pg, run, RunResult(outcome="failed", reason="timeout"))

    row = await connection_row(pg, cid)
    assert (row["status"], row["checked_at"]) == ("unknown", None)
    assert await runs(pg, other) == []


# Recovery and housekeeping


async def test_stale(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    ended, cancelled, alive, fresh, unsubmitted = [
        await add_copy(pg, cid) for _ in range(5)
    ]
    jobs = {
        ended: "job-ended",
        cancelled: "job-cancelled",
        alive: "job-alive",
        fresh: "job-fresh",
    }
    for layer in (ended, cancelled, alive, fresh, unsubmitted):
        run = await manual(pg, layer)
        if layer in jobs:
            await attach_run_job(pg, SCHEMA, run, jobs[layer])
        started = NOW - timedelta(minutes=10 if layer == fresh else 50)
        await pg.execute(
            f"UPDATE {SCHEMA}.connection_refresh_run SET started_at = $2 WHERE id = $1",
            run,
            started,
        )
    asked: list[str] = []

    async def job_ended(job_id: str) -> bool | str:
        asked.append(job_id)
        return {"job-ended": True, "job-cancelled": "cancelled", "job-alive": False}[
            job_id
        ]

    recovered = await recover_stale(pg, SCHEMA, now=NOW, job_ended=job_ended)

    assert recovered == 3
    assert sorted(asked) == ["job-alive", "job-cancelled", "job-ended"]
    assert [(r["outcome"], r["reason"]) for r in await runs(pg, ended)] == [
        ("failed", "interrupted")
    ]
    assert (await copy_row(pg, ended))["failure_count"] == 1
    assert [(r["outcome"], r["reason"]) for r in await runs(pg, cancelled)] == [
        ("cancelled", None)
    ]
    assert (await copy_row(pg, cancelled))["failure_count"] == 0
    assert [(r["outcome"], r["reason"]) for r in await runs(pg, unsubmitted)] == [
        ("failed", "interrupted")
    ]
    assert (await runs(pg, alive))[0]["outcome"] == "running"
    assert (await runs(pg, fresh))[0]["outcome"] == "running"


async def test_expired_grant_queue_wait(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, failure_count=1)
    (claimed,) = await claim(pg)
    await attach_run_job(pg, SCHEMA, claimed.run_id, "job-3")
    grants = [
        ("job-3", NOW - timedelta(seconds=1)),
        (None, NOW),
        ("job-live", NOW + timedelta(minutes=5)),
    ]
    for job, expires in grants:
        await pg.execute(
            f"INSERT INTO {SCHEMA}.connection_job_grant (connection_id, job_id, "
            "ciphertext, expires_at) VALUES ($1, $2, '\\x00', $3)",
            cid,
            job,
            expires,
        )

    counts = await housekeeping(pg, SCHEMA, now=NOW, daily=False)

    (run,) = await runs(pg, layer)
    assert (run["outcome"], run["reason"]) == ("skipped", "queue_wait")
    row = await copy_row(pg, layer)
    assert row["failure_count"] == 1
    assert row["next_refresh_at"] == slot(layer)
    left = await pg.fetch(f"SELECT job_id FROM {SCHEMA}.connection_job_grant")
    assert [r["job_id"] for r in left] == ["job-live"]
    assert counts["grants"] == 2 and counts["queue_wait"] == 1


async def test_expired_child_job_parents(pg: asyncpg.Connection) -> None:
    user = uuid.uuid4()
    for job, expires in (
        ("old", NOW - timedelta(hours=1)),
        ("edge", NOW),
        ("live", NOW + timedelta(hours=1)),
    ):
        await pg.execute(
            f"INSERT INTO {SCHEMA}.child_job_parent VALUES ($1, 'f/goat/x', $2, $3)",
            job,
            user,
            expires,
        )

    counts = await housekeeping(pg, SCHEMA, now=NOW, daily=False)

    left = await pg.fetch(f"SELECT job_id FROM {SCHEMA}.child_job_parent")
    assert [r["job_id"] for r in left] == ["live"]
    assert counts["child_job_parents"] == 2


async def test_runs_older_than_90_days(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    for days in (91, 89):
        run = await manual(pg, layer)
        await finish(pg, run, RunResult(outcome="ok", source_version="v"))
        await pg.execute(
            f"UPDATE {SCHEMA}.connection_refresh_run SET started_at = $2 WHERE id = $1",
            run,
            NOW - timedelta(days=days),
        )
    ancient_running = await add_copy(pg, cid)
    stuck = await manual(pg, ancient_running)
    await pg.execute(
        f"UPDATE {SCHEMA}.connection_refresh_run SET started_at = $2 WHERE id = $1",
        stuck,
        NOW - timedelta(days=200),
    )

    assert (await housekeeping(pg, SCHEMA, now=NOW, daily=False))["runs"] == 0
    counts = await housekeeping(pg, SCHEMA, now=NOW, daily=True)

    assert counts["runs"] == 1
    (kept,) = await runs(pg, layer)
    assert kept["started_at"] == NOW - timedelta(days=89)
    assert len(await runs(pg, ancient_running)) == 1


# The job's own login


def _job_write_set() -> list[tuple[str, str, list[str] | None]]:
    """The (table, privilege, columns) rows goat_job_grants.sql grants jobs
    on the tables finish_run touches."""
    source = GRANTS_SQL.read_text()
    found = []
    for table, privilege, columns in re.findall(
        r"\('(connection|connection_layer|connection_refresh_run|layer)',\s*"
        r"'(SELECT|INSERT|UPDATE|DELETE)',\s*(NULL(?:::text\[\])?|ARRAY\[[^\]]*\])\)",
        source,
    ):
        names = None if columns.startswith("NULL") else re.findall(r"'(\w+)'", columns)
        found.append((table, privilege, names))
    assert {(t, p) for t, p, _ in found} >= {
        ("connection", "SELECT"),
        ("connection", "UPDATE"),
        ("connection_layer", "UPDATE"),
        ("connection_refresh_run", "INSERT"),
        ("connection_refresh_run", "UPDATE"),
    }
    return found


@pytest.fixture
async def job_role(pg: asyncpg.Connection) -> AsyncIterator[str]:
    await pg.execute(f"DROP ROLE IF EXISTS {JOB_ROLE}")
    await pg.execute(f"CREATE ROLE {JOB_ROLE} NOLOGIN")
    try:
        await pg.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {JOB_ROLE}")
        for table, privilege, columns in _job_write_set():
            # Columns the scratch tables leave out are skipped, as
            # goat_job_grants() skips columns a schema does not have yet.
            present = {
                row["column_name"]
                for row in await pg.fetch(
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
            await pg.execute(
                f"GRANT {privilege}{listed} ON {SCHEMA}.{table} TO {JOB_ROLE}"
            )
            # Every written table is also read, except connection.
            if table != "connection" and privilege != "SELECT":
                await pg.execute(f"GRANT SELECT ON {SCHEMA}.{table} TO {JOB_ROLE}")
        yield JOB_ROLE
    finally:
        await pg.execute("RESET ROLE")
        await pg.execute(f"DROP OWNED BY {JOB_ROLE}")
        await pg.execute(f"DROP ROLE {JOB_ROLE}")


async def test_the_job_login_can_finish_its_run(
    pg: asyncpg.Connection, job_role: str
) -> None:
    """finish_run writes only what goat_job_grants() lets a job write: run
    outcome columns, the copy's refresh columns, the connection's status."""
    cid = await add_connection(pg)
    ok_layer = await add_copy(pg, cid)
    failing = await add_copy(pg, cid)
    sibling = await add_copy(pg, cid, due=NOW + timedelta(hours=1))
    paused = await add_copy(pg, cid, failure_count=2)
    claimed = {c.layer_id: c.run_id for c in await claim(pg, WIDE)}

    await pg.execute(f"SET ROLE {job_role}")
    await finish(
        pg, claimed[ok_layer], RunResult(outcome="ok", source_version="v", rows=3)
    )
    await finish(pg, claimed[paused], RunResult(outcome="failed", reason="timeout"))
    await finish(
        pg,
        claimed[failing],
        RunResult(outcome="failed", reason="unreachable", message="m"),
    )
    await pg.execute("RESET ROLE")

    assert (await copy_row(pg, ok_layer))["source_version"] == "v"
    assert (await copy_row(pg, paused))["refresh_status"] == "paused"
    assert [r["reason"] for r in await runs(pg, sibling)] == ["connection_failing"]
    assert (await connection_row(pg, cid))["status"] == "failed"


async def test_schedule_time_column_round_trips(pg: asyncpg.Connection) -> None:
    """A fixed daily time is read from the time column as the schedule's
    "06:00", so the claimed row's next slot is the 06:00 one."""
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    await pg.execute(
        f"UPDATE {SCHEMA}.connection_layer SET schedule_time = $2 WHERE layer_id = $1",
        layer,
        time(6, 0),
    )

    await claim(pg)

    expected = next_refresh_at(
        Schedule(freq="daily", time="06:00", tz=BER), layer, after=NOW
    )
    assert (await copy_row(pg, layer))["next_refresh_at"] == expected


# Review fixes: lock order, the job's finish, bounded claims


async def _wait_until_blocked(pg: asyncpg.Connection, pid: int) -> None:
    """Until the backend ``pid`` waits on a lock (at most 3 seconds)."""
    for _ in range(60):
        waiting = await pg.fetchval(
            "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = $1",
            pid,
        )
        if waiting:
            return
        await asyncio.sleep(0.05)


async def test_a_finish_waits_for_a_refresh_now_instead_of_deadlocking(
    pg: asyncpg.Connection,
) -> None:
    """The job finishes its run while a Refresh now of the same copy holds
    the copy: the finish waits on the copy (it has not touched the run yet),
    the Refresh now sees the running run and answers "Refreshing already",
    then the finish goes through. Taking the run first would deadlock here,
    and the job's good refresh would end as an interrupted failure later."""
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    (claimed,) = await claim(pg)
    route, job = await connect(), await connect()
    try:
        async with route.transaction():
            await route.execute(
                f"SELECT 1 FROM {SCHEMA}.connection_layer WHERE layer_id = $1 "
                "FOR UPDATE",
                layer,
            )
            finishing = asyncio.create_task(
                finish(job, claimed.run_id, RunResult(outcome="ok", source_version="v"))
            )
            await _wait_until_blocked(pg, job.get_server_pid())
            assert not finishing.done()
            again = await asyncio.wait_for(
                start_run(
                    route,
                    SCHEMA,
                    layer_id=layer,
                    trigger="manual",
                    requested_by=None,
                    now=NOW,
                ),
                timeout=5,
            )
            assert again is None
        await asyncio.wait_for(finishing, timeout=5)
    finally:
        await route.close()
        await job.close()
    (run,) = await runs(pg, layer)
    assert (run["outcome"], run["finished_at"]) == ("ok", NOW)
    assert (await copy_row(pg, layer))["refresh_status"] == "updated"


async def test_finish_run_of_job(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    other = await add_copy(pg, cid)
    run = await manual(pg, layer)
    await attach_run_job(pg, SCHEMA, run, "job-redeem")
    await manual(pg, other)
    waited = RunResult(
        outcome="skipped", reason="queue_wait", message=MESSAGES["queue_wait"]
    )
    pool = await asyncpg.create_pool(
        host=HOST,
        port=PORT,
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", "postgres"),
        database=DATABASE,
        min_size=1,
        max_size=1,
        **asyncpg_connect_args("goat-refresh-store-test", POOLER),
    )
    try:
        assert (
            await finish_run_of_job(pool, SCHEMA, "job-redeem", waited, now=NOW) == run
        )
        # Finished once: a second call finds no running run of the job.
        assert (
            await finish_run_of_job(pg, SCHEMA, "job-redeem", waited, now=NOW) is None
        )
        assert (
            await finish_run_of_job(pg, SCHEMA, "job-unknown", waited, now=NOW) is None
        )
    finally:
        await pool.close()
    (row,) = await runs(pg, layer)
    assert (row["outcome"], row["reason"]) == ("skipped", "queue_wait")
    assert (await copy_row(pg, layer))["failure_count"] == 0
    assert [r["outcome"] for r in await runs(pg, other)] == ["running"]


async def test_record_skip_ends_the_named_run(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid)
    (claimed,) = await claim(pg)
    # Even when the claim's job was attached already, the named run ends.
    await attach_run_job(pg, SCHEMA, claimed.run_id, "job-4")

    run = await record_skip(
        pg,
        SCHEMA,
        layer_id=layer,
        trigger="schedule",
        outcome="skipped",
        reason="credits",
        requested_by=None,
        now=NOW,
        default_tz=None,
        run_id=claimed.run_id,
    )

    assert run == claimed.run_id
    (row,) = await runs(pg, layer)
    assert (row["outcome"], row["reason"]) == ("skipped", "credits")
    other = await add_copy(pg, cid)
    with pytest.raises(ValueError, match="no run of layer"):
        await record_skip(
            pg,
            SCHEMA,
            layer_id=other,
            trigger="schedule",
            outcome="skipped",
            reason="credits",
            requested_by=None,
            now=NOW,
            default_tz=None,
            run_id=claimed.run_id,
        )


async def test_housekeeping_finishes_only_the_runs_of_grants_it_deleted(
    pg: asyncpg.Connection,
) -> None:
    cid = await add_connection(pg)
    expired, live, redeemed = [await add_copy(pg, cid) for _ in range(3)]
    for layer, job in ((expired, "job-x"), (live, "job-live"), (redeemed, "job-r")):
        await attach_run_job(pg, SCHEMA, await manual(pg, layer), job)
    for job, expires in (("job-x", NOW), ("job-live", NOW + timedelta(seconds=1))):
        await pg.execute(
            f"INSERT INTO {SCHEMA}.connection_job_grant (connection_id, job_id, "
            "ciphertext, expires_at) VALUES ($1, $2, '\\x00', $3)",
            cid,
            job,
            expires,
        )
    # job-r redeemed its grant (deleted on redemption): its run is the job's.

    counts = await housekeeping(pg, SCHEMA, now=NOW, daily=False)

    assert (counts["grants"], counts["queue_wait"]) == (1, 1)
    assert [r["reason"] for r in await runs(pg, expired)] == ["queue_wait"]
    for layer in (live, redeemed):
        assert [r["outcome"] for r in await runs(pg, layer)] == ["running"]


async def test_one_failing_check_does_not_stop_recovery(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    broken, ended = await add_copy(pg, cid), await add_copy(pg, cid)
    for layer, job, minutes in ((broken, "job-err", 60), (ended, "job-end", 50)):
        run = await manual(pg, layer)
        await attach_run_job(pg, SCHEMA, run, job)
        await pg.execute(
            f"UPDATE {SCHEMA}.connection_refresh_run SET started_at = $2 WHERE id = $1",
            run,
            NOW - timedelta(minutes=minutes),
        )

    async def job_ended(job_id: str) -> bool:
        if job_id == "job-err":
            raise RuntimeError("the job stack does not answer")
        return True

    assert await recover_stale(pg, SCHEMA, now=NOW, job_ended=job_ended) == 1
    assert [r["outcome"] for r in await runs(pg, broken)] == ["running"]
    assert [r["reason"] for r in await runs(pg, ended)] == ["interrupted"]


async def test_a_manual_refresh_after_the_slot_moves_it_on(
    pg: asyncpg.Connection,
) -> None:
    """Refresh now ran while the slot passed (the copy was not claimable):
    the ok run sets the next slot instead of leaving a due one."""
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, due=NOW - timedelta(minutes=3))
    run = await manual(pg, layer)

    await finish(pg, run, RunResult(outcome="ok", source_version="v"))

    assert (await copy_row(pg, layer))["next_refresh_at"] == slot(layer)
    assert await claim(pg) == []


async def test_an_off_copy_is_never_paused(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, freq="off", due=None, failure_count=2)
    run = await manual(pg, layer)

    await finish(pg, run, RunResult(outcome="failed", reason="timeout"))

    row = await copy_row(pg, layer)
    assert (row["failure_count"], row["refresh_status"]) == (3, "updated")
    assert row["next_refresh_at"] is None


async def test_held_back_copies_never_hide_another_connections_copy(
    pg: asyncpg.Connection,
) -> None:
    """More than a page of due copies of one entry at its cap (a Refresh all
    now on a large entry) comes first in due order; a due copy of another
    connection, after them, is still claimed in the same tick."""
    from goatlib.connections.refresh_store import DUE_LIMIT

    crowded = await add_connection(pg, "https://crowded.example.org/wfs")
    owner = await add_user(pg)
    await pg.execute(
        f"""
        WITH made AS (
            INSERT INTO {SCHEMA}.layer (user_id)
            SELECT $1 FROM generate_series(1, $3) RETURNING id
        )
        INSERT INTO {SCHEMA}.connection_layer (layer_id, connection_id,
            schedule_freq, schedule_tz, next_refresh_at, refresh_status)
        SELECT id, $2, 'daily', 'Europe/Berlin', $4, 'updated' FROM made
        """,
        owner,
        crowded,
        DUE_LIMIT + 5,
        NOW - timedelta(hours=1),
    )
    other = await add_copy(
        pg, await add_connection(pg, "https://other.example.com/wfs")
    )

    claimed = await claim(pg)

    assert sorted(c.host for c in claimed) == [
        "crowded.example.org",
        "crowded.example.org",
        "other.example.com",
    ]
    assert other in {c.layer_id for c in claimed}
    left = await pg.fetchval(
        f"SELECT count(*) FROM {SCHEMA}.connection_layer "
        "WHERE connection_id = $1 AND next_refresh_at = $2",
        crowded,
        NOW - timedelta(hours=1),
    )
    assert left == DUE_LIMIT + 3


async def test_a_tick_reads_pages_until_its_capacity_is_full(
    pg: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from goatlib.connections import refresh_store

    monkeypatch.setattr(refresh_store, "DUE_LIMIT", 2)
    refresh_store._sql.cache_clear()
    try:
        trashed = await add_connection(pg, deleted=True)
        skipped = [
            await add_copy(pg, trashed, due=NOW - timedelta(minutes=10 - i))
            for i in range(3)
        ]
        # Pages of two: the three trashed copies take two pages in one tick.
        assert await claim(pg) == []
        assert [len(await runs(pg, layer)) for layer in skipped] == [1, 1, 1]

        # Page one holds first and second (due 2 min ago); page two holds
        # later (a trashed copy due 1 min ago), which a read page would skip.
        two_min_ago = NOW - timedelta(minutes=2)
        first = await add_copy(
            pg, await add_connection(pg, "https://a.example.org/w"), due=two_min_ago
        )
        second = await add_copy(
            pg, await add_connection(pg, "https://b.example.org/w"), due=two_min_ago
        )
        later = await add_copy(pg, trashed, due=NOW - timedelta(minutes=1))
        (claimed,) = await claim(pg, Capacity(total=1))
        # Capacity full after the first page: no further page is read.
        assert claimed.layer_id in {first, second}
        assert await runs(pg, later) == []
        # The next tick reads on and skips it.
        assert await claim(pg, Capacity(total=1)) == []
        assert [r["reason"] for r in await runs(pg, later)] == ["source_trashed"]
    finally:
        monkeypatch.undo()
        refresh_store._sql.cache_clear()


async def test_a_manual_hold_after_the_slot_moves_it_on(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, due=NOW - timedelta(minutes=3))
    run = await manual(pg, layer)

    await finish(pg, run, RunResult(outcome="held", reason="zero_rows"))

    row = await copy_row(pg, layer)
    assert (row["refresh_status"], row["next_refresh_at"]) == (
        "needs_review",
        slot(layer),
    )


async def test_one_failing_queue_wait_finish_does_not_stop_the_others(
    pg: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from goatlib.connections import refresh_store

    cid = await add_connection(pg)
    layers = [await add_copy(pg, cid) for _ in range(2)]
    run_ids = []
    for i, layer in enumerate(layers):
        run = await manual(pg, layer)
        run_ids.append(run)
        await attach_run_job(pg, SCHEMA, run, f"job-q{i}")
        await pg.execute(
            f"UPDATE {SCHEMA}.connection_refresh_run SET started_at = $2 WHERE id = $1",
            run,
            NOW - timedelta(minutes=10 - i),
        )
        await pg.execute(
            f"INSERT INTO {SCHEMA}.connection_job_grant (connection_id, job_id, "
            "ciphertext, expires_at) VALUES ($1, $2, '\\x00', $3)",
            cid,
            f"job-q{i}",
            NOW,
        )
    real = refresh_store._finish

    async def flaky(conn, sql, run_id, result, **kwargs):  # type: ignore[no-untyped-def]
        if run_id == run_ids[0]:
            raise RuntimeError("lost the connection")
        return await real(conn, sql, run_id, result, **kwargs)

    monkeypatch.setattr(refresh_store, "_finish", flaky)
    counts = await housekeeping(pg, SCHEMA, now=NOW, daily=False)

    assert (counts["grants"], counts["queue_wait"]) == (2, 1)
    assert [r["reason"] for r in await runs(pg, layers[1])] == ["queue_wait"]


# Refresh all now


async def refresh_all(
    pg: asyncpg.Connection,
    layers: list[uuid.UUID],
    *,
    asker: uuid.UUID | None = None,
    capacity: Capacity = Capacity(),
) -> tuple[list[Claim], list[uuid.UUID]]:
    return await start_runs(
        pg,
        SCHEMA,
        layer_ids=layers,
        trigger="manual",
        requested_by=asker,
        now=NOW,
        capacity=capacity,
    )


async def test_start_runs_within_capacity(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    owner = await add_user(pg)
    org = await pg.fetchval(
        f'SELECT organization_id FROM {SCHEMA}."user" WHERE id = $1', owner
    )
    later = NOW + timedelta(hours=5)
    slots: dict[uuid.UUID, datetime | None] = {}
    for freq, due in (("off", None), ("daily", later)) * 2:
        slots[await add_copy(pg, cid, freq=freq, due=due, owner=owner)] = due
    layers = sorted(slots)
    asker = uuid.uuid4()

    # In layer id order whatever order they are named in.
    claims, queued = await refresh_all(pg, layers[::-1], asker=asker)

    assert [c.layer_id for c in claims] == layers[:2]
    assert queued == layers[2:]
    assert len({c.batch_id for c in claims}) == 1
    for c in claims:
        assert (c.connection_id, c.entry_id, c.owner_id, c.organization_id) == (
            cid,
            cid,
            owner,
            org,
        )
        assert c.host == "geo.example.org"
        (run,) = await runs(pg, c.layer_id)
        assert run["id"] == c.run_id
        assert (run["outcome"], run["trigger"], run["requested_by"]) == (
            "running",
            "manual",
            asker,
        )
        assert (run["batch_id"], run["job_id"], run["started_at"]) == (
            c.batch_id,
            None,
            NOW,
        )
        assert (await copy_row(pg, c.layer_id))["refresh_status"] == "refreshing"
    # The started copies keep their slot; the queued ones are due now.
    for layer in layers[:2]:
        assert (await copy_row(pg, layer))["next_refresh_at"] == slots[layer]
    for layer in queued:
        row = await copy_row(pg, layer)
        assert row["next_refresh_at"] == NOW
        assert row["refresh_status"] == "updated"
        assert await runs(pg, layer) == []


async def test_start_runs_count_what_is_running(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    busy = await add_copy(pg, cid, freq="off", due=None)
    await manual(pg, busy)
    other = await add_connection(pg, "https://maps.example.com/wfs")
    elsewhere = await add_copy(pg, other, freq="off", due=None)
    await manual(pg, elsewhere)
    layers = sorted([await add_copy(pg, cid, freq="off", due=None) for _ in range(2)])

    # One slot left for the entry.
    claims, queued = await refresh_all(pg, layers)
    assert [c.layer_id for c in claims] == layers[:1]
    assert queued == layers[1:]

    # None left in total.
    more = await add_copy(pg, other, freq="off", due=None)
    claims, queued = await refresh_all(
        pg, [more], capacity=Capacity(total=3, per_connection=5, per_host=5)
    )
    assert (claims, queued) == ([], [more])


async def test_start_runs_per_host(pg: asyncpg.Connection) -> None:
    one = await add_connection(pg, "https://geo.example.org/wfs")
    two = await add_connection(pg, "https://GEO.example.org/other")
    await manual(pg, await add_copy(pg, two, freq="off", due=None))
    layers = sorted([await add_copy(pg, one, freq="off", due=None) for _ in range(2)])

    claims, queued = await refresh_all(pg, layers)

    assert [c.layer_id for c in claims] == layers[:1]
    assert queued == layers[1:]


async def test_start_runs_leave_a_running_copy(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    busy = await add_copy(pg, cid)
    run = await manual(pg, busy)

    claims, queued = await refresh_all(pg, [busy])

    assert (claims, queued) == ([], [])
    (row,) = await runs(pg, busy)
    assert (row["id"], row["outcome"]) == (run, "running")
    assert (await copy_row(pg, busy))["next_refresh_at"] == NOW


async def test_start_runs_count_a_child_with_its_entry(pg: asyncpg.Connection) -> None:
    parent = await add_connection(pg, "https://geo.example.org/ows")
    wms = await add_connection(pg, "https://geo.example.org/wms", parent_id=parent)
    wfs = await add_connection(pg, "https://geo.example.org/wfs", parent_id=parent)
    await manual(pg, await add_copy(pg, wms, freq="off", due=None))
    await manual(pg, await add_copy(pg, wms, freq="off", due=None))
    layer = await add_copy(pg, wfs, freq="off", due=None)

    claims, queued = await refresh_all(
        pg, [layer], capacity=Capacity(total=10, per_connection=2, per_host=10)
    )

    assert (claims, queued) == ([], [layer])


async def test_start_runs_skip_what_is_no_copy(pg: asyncpg.Connection) -> None:
    claims, queued = await refresh_all(pg, [uuid.uuid4()])
    assert (claims, queued) == ([], [])


async def test_start_runs_wait_for_a_tick(pg: asyncpg.Connection) -> None:
    cid = await add_connection(pg)
    layer = await add_copy(pg, cid, freq="off", due=None)
    holder = await connect()
    try:
        async with holder.transaction():
            assert await holder.fetchval(
                "SELECT pg_try_advisory_xact_lock("
                "hashtextextended('goat.connection_refresh_dispatch', 0))"
            )
            started = asyncio.create_task(refresh_all(pg, [layer]))
            await asyncio.sleep(0.3)
            assert not started.done()
        claims, _ = await asyncio.wait_for(started, timeout=5)
    finally:
        await holder.close()
    assert [c.layer_id for c in claims] == [layer]


async def test_claim_of_run(pg: asyncpg.Connection) -> None:
    parent = await add_connection(pg, "https://geo.example.org/ows")
    child = await add_connection(pg, "https://maps.example.com/wfs", parent_id=parent)
    owner = await add_user(pg)
    layer = await add_copy(pg, child, owner=owner)
    run = await manual(pg, layer)

    found = await claim_of_run(pg, SCHEMA, run)

    assert found is not None
    assert (found.run_id, found.layer_id, found.connection_id, found.entry_id) == (
        run,
        layer,
        child,
        parent,
    )
    assert (found.owner_id, found.host) == (owner, "maps.example.com")
    assert found.trashed is False
    (row,) = await runs(pg, layer)
    assert found.batch_id == row["batch_id"]
    assert await claim_of_run(pg, SCHEMA, uuid.uuid4()) is None


async def test_claim_of_run_says_when_the_entry_is_in_the_trash(
    pg: asyncpg.Connection,
) -> None:
    # A live child of a trashed parent: its trash is its entry's.
    parent = await add_connection(pg, "https://geo.example.org/ows", deleted=True)
    child = await add_connection(pg, "https://geo.example.org/wfs", parent_id=parent)
    standalone = await add_connection(pg, "https://maps.example.com/wfs", deleted=True)
    for cid in (child, standalone):
        layer = await add_copy(pg, cid)
        found = await claim_of_run(pg, SCHEMA, await manual(pg, layer))
        assert found is not None and found.trashed is True
