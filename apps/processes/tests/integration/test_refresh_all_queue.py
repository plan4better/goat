"""Refresh all now against Postgres: the copies that fit start at once, the
rest are queued for the dispatcher, whose next tick starts them once
capacity frees; and the copy lookup of the generic process route.

Runs on a throwaway schema in the ``goat_unittest`` database, dropped at the
end: the store's tables as migration 0028 creates them (the partial unique
index on running runs verbatim), the columns of ``connection``, ``layer``
and ``user`` the routes and the store read, and a stand-in for
``layer_write_allowed``. The access check allows everything (conftest),
Windmill is a fake and grants go to conftest's memory store. Run with the
repository's ``.env`` in the environment:
    set -a; . ../../.env; set +a
    uv run --no-sync pytest tests/integration/test_refresh_all_queue.py -m integration -v
"""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
import pytest
from goatlib.config.postgres import asyncpg_connect_args, transaction_pooler_enabled
from goatlib.connections import refresh_store
from goatlib.connections.refresh import RunResult
from goatlib.connections.refresh_store import Capacity

from processes.config import settings
from processes.routers import refresh
from processes.services import access, dispatcher, job_logins, job_submit

DATABASE = "goat_unittest"
SCHEMA = f"refresh_all_test_{os.getpid()}"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))
POOLER = transaction_pooler_enabled()
#: Two jobs per entry, as the spec's capacity has it.
TWO_PER_ENTRY = Capacity(total=10, per_connection=2, per_host=2)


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
CREATE TABLE {SCHEMA}."user" (
    id uuid PRIMARY KEY,
    organization_id uuid
);
CREATE TABLE {SCHEMA}.layer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid REFERENCES {SCHEMA}."user" (id) ON DELETE SET NULL,
    deleted_at timestamptz
);
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    kind text NOT NULL DEFAULT 'wfs',
    url text NOT NULL,
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    status text NOT NULL DEFAULT 'unknown',
    status_detail text,
    checked_at timestamptz,
    failing_since timestamptz,
    reached_at timestamptz,
    parent_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE CASCADE,
    deleted_at timestamptz
);
CREATE TABLE {SCHEMA}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCHEMA}.layer (id) ON DELETE CASCADE,
    connection_id uuid REFERENCES {SCHEMA}.connection (id) ON DELETE SET NULL,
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
    waive_check text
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
    requested_by uuid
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
-- Stand-in for core's rule: a layer's owner may write it.
CREATE FUNCTION {SCHEMA}.layer_write_allowed(layer_id_input uuid, user_id_input uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM {SCHEMA}.layer l
                   WHERE l.id = layer_id_input AND l.user_id = user_id_input)
$$;
"""


class FakeWindmill:
    """Submissions recorded, each answered with a fresh job id."""

    def __init__(self) -> None:
        self.submitted: list[dict[str, Any]] = []

    async def run_script_async(
        self, script_path: str, args: dict[str, Any], parent_job: str | None = None
    ) -> str:
        job_id = str(uuid.uuid4())
        self.submitted.append({"script_path": script_path, "args": args, "job": job_id})
        return job_id

    async def get_job_status(self, job_id: str) -> dict[str, Any]:
        return {"type": "QueuedJob", "running": True, "canceled": False}


@pytest.fixture
async def pg(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[asyncpg.Pool]:
    try:
        pool = await asyncpg.create_pool(
            host=HOST,
            port=PORT,
            user=os.getenv("POSTGRES_USER", "postgres"),
            password=os.getenv("POSTGRES_PASSWORD", "postgres"),
            database=DATABASE,
            min_size=1,
            max_size=3,
            timeout=5,
            **asyncpg_connect_args("goat-refresh-all-test", POOLER),
        )
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await pool.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await pool.execute(_DDL)
    monkeypatch.setattr(settings, "CUSTOMER_SCHEMA", SCHEMA)
    monkeypatch.setattr(settings, "CONNECTION_REFRESH_DISPATCH", True)
    monkeypatch.setattr(settings, "BILLING_ENABLED", False)

    async def get_pool() -> asyncpg.Pool:
        return pool

    monkeypatch.setattr(access, "get_pool", get_pool)

    async def no_logins(**kwargs: Any) -> int:
        return 0

    # The role admin's cleanup acts on the whole server's job logins.
    monkeypatch.setattr(job_logins, "drop_expired_job_logins", no_logins)
    try:
        yield pool
    finally:
        await pool.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await pool.close()


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch, fake_grant_store: Any) -> FakeWindmill:
    windmill = FakeWindmill()
    monkeypatch.setattr(job_submit, "windmill_client", windmill)
    return windmill


async def add_entry(pg: asyncpg.Pool, name: str = "Geodaten Stadt") -> uuid.UUID:
    return await pg.fetchval(
        f"INSERT INTO {SCHEMA}.connection (name, url) VALUES ($1, $2) RETURNING id",
        name,
        "https://geo.example.org/wfs",
    )


async def add_copy(
    pg: asyncpg.Pool,
    connection_id: uuid.UUID,
    *,
    freq: str,
    due: datetime | None,
    layer_id: uuid.UUID | None = None,
) -> uuid.UUID:
    owner = uuid.uuid4()
    await pg.execute(
        f'INSERT INTO {SCHEMA}."user" (id, organization_id) VALUES ($1, $2)',
        owner,
        uuid.uuid4(),
    )
    layer = await pg.fetchval(
        f"INSERT INTO {SCHEMA}.layer (id, user_id) "
        "VALUES (COALESCE($1, gen_random_uuid()), $2) RETURNING id",
        layer_id,
        owner,
    )
    await pg.execute(
        f"INSERT INTO {SCHEMA}.connection_layer (layer_id, connection_id, "
        "schedule_freq, schedule_tz, next_refresh_at, refresh_status) "
        "VALUES ($1, $2, $3, 'Europe/Berlin', $4, 'updated')",
        layer,
        connection_id,
        freq,
        due,
    )
    return layer


async def copy_of(pg: asyncpg.Pool, layer: uuid.UUID) -> dict[str, Any]:
    return dict(
        await pg.fetchrow(
            f"SELECT * FROM {SCHEMA}.connection_layer WHERE layer_id = $1", layer
        )
    )


async def runs_of(pg: asyncpg.Pool, layer: uuid.UUID) -> list[dict[str, Any]]:
    rows = await pg.fetch(
        f"SELECT * FROM {SCHEMA}.connection_refresh_run WHERE layer_id = $1 "
        "ORDER BY started_at",
        layer,
    )
    return [dict(row) for row in rows]


async def test_refresh_all_queued_start_when_capacity_frees(
    pg: asyncpg.Pool, fakes: FakeWindmill
) -> None:
    """Four writable copies (two Off), two per entry: two start, two are
    queued; once the two finish, one tick starts both queued copies, the Off
    one logged ``manual``."""
    entry = await add_entry(pg)
    later = datetime.now(timezone.utc) + timedelta(hours=6)
    # In layer order: Off, daily, Off, daily; the first two start.
    ids = sorted(uuid.uuid4() for _ in range(4))
    plan = [("off", None), ("daily", later), ("off", None), ("daily", later)]
    layers = [
        await add_copy(pg, entry, freq=freq, due=due, layer_id=layer)
        for layer, (freq, due) in zip(ids, plan)
    ]
    caller = uuid.uuid4()
    at = datetime.now(timezone.utc)

    counts = await refresh.refresh_connection(
        pg, user_id=caller, connection_id=entry, now=at, capacity=TWO_PER_ENTRY
    )

    assert counts == {"started": 2, "queued": 2, "skipped": 0}
    started, queued = layers[:2], layers[2:]
    assert sorted(s["args"]["layer_id"] for s in fakes.submitted) == sorted(
        str(layer) for layer in started
    )
    batches = set()
    for layer in started:
        (run,) = await runs_of(pg, layer)
        assert (run["outcome"], run["trigger"], run["requested_by"]) == (
            "running",
            "manual",
            caller,
        )
        sent = next(s for s in fakes.submitted if s["args"]["run_id"] == str(run["id"]))
        assert run["job_id"] == sent["job"]
        batches.add(run["batch_id"])
    assert len(batches) == 1
    for layer in queued:
        assert await runs_of(pg, layer) == []
        assert (await copy_of(pg, layer))["next_refresh_at"] == at

    # Capacity full: a tick starts nothing yet.
    tick_at = at + timedelta(seconds=30)
    ticker = dispatcher.RefreshDispatcher(
        pool=pg,
        capacity=TWO_PER_ENTRY,
        windmill=fakes,  # type: ignore[arg-type]
    )
    assert (await ticker.tick(tick_at)).claimed == 0

    # The two running runs finish; the next tick starts both queued copies.
    async with pg.acquire() as conn:
        for layer in started:
            (run,) = await runs_of(pg, layer)
            await refresh_store.finish_run(
                conn,
                SCHEMA,
                run["id"],
                RunResult(outcome="ok", rows=3),
                now=tick_at,
                default_tz=None,
            )
    report = await ticker.tick(tick_at + timedelta(seconds=30))

    assert report.claimed == 2 and report.submitted == 2
    off_queued, daily_queued = queued
    (off_run,) = await runs_of(pg, off_queued)
    (daily_run,) = await runs_of(pg, daily_queued)
    assert (off_run["outcome"], off_run["trigger"]) == ("running", "manual")
    assert (daily_run["outcome"], daily_run["trigger"]) == ("running", "schedule")
    assert off_run["job_id"] is not None and daily_run["job_id"] is not None
    assert (await copy_of(pg, off_queued))["next_refresh_at"] is None
    assert (await copy_of(pg, daily_queued))["next_refresh_at"] > at
    assert len(fakes.submitted) == 4


async def test_refresh_now_of_one_copy(pg: asyncpg.Pool, fakes: FakeWindmill) -> None:
    entry = await add_entry(pg)
    layer = await add_copy(pg, entry, freq="daily", due=None)
    owner = await pg.fetchval(
        f"SELECT user_id FROM {SCHEMA}.layer WHERE id = $1", layer
    )
    caller = uuid.uuid4()
    at = datetime.now(timezone.utc)

    status, body = await refresh.refresh_copy(
        pg, user_id=caller, layer_id=layer, retry=False, now=at
    )

    assert status == 202
    (run,) = await runs_of(pg, layer)
    assert body == {"run_id": str(run["id"]), "job_id": run["job_id"]}
    assert (run["trigger"], run["requested_by"]) == ("manual", caller)
    [sent] = fakes.submitted
    assert sent["args"]["user_id"] == str(owner)
    assert sent["job"] == run["job_id"]

    # A second one while it runs.
    status, body = await refresh.refresh_copy(
        pg, user_id=caller, layer_id=layer, retry=True, now=at
    )
    assert (status, body) == (409, {"detail": "Refreshing already"})
    assert len(fakes.submitted) == 1


async def test_refresh_now_of_a_copy_whose_connection_is_gone(
    pg: asyncpg.Pool, fakes: FakeWindmill
) -> None:
    """A purged connection leaves the copy row without a connection: the run
    Refresh now starts ends at once, skipped and not counted, never left
    running for recovery."""
    entry = await add_entry(pg)
    layer = await add_copy(pg, entry, freq="off", due=None)
    await pg.execute(f"DELETE FROM {SCHEMA}.connection WHERE id = $1", entry)
    caller = uuid.uuid4()

    status, body = await refresh.refresh_copy(
        pg, user_id=caller, layer_id=layer, retry=False, now=datetime.now(timezone.utc)
    )

    (run,) = await runs_of(pg, layer)
    assert (status, body) == (
        200,
        {
            "run_id": str(run["id"]),
            "outcome": "skipped",
            "reason": "source_trashed",
            "message": "Not refreshed: the connection is in the trash or deleted.",
        },
    )
    assert (run["outcome"], run["reason"], run["requested_by"]) == (
        "skipped",
        "source_trashed",
        caller,
    )
    copy = await copy_of(pg, layer)
    assert copy["refresh_status"] != "refreshing"
    assert copy["failure_count"] == 0
    assert fakes.submitted == []


@pytest.mark.parametrize("parent", [False, True], ids=["entry", "child"])
async def test_refresh_now_of_a_copy_whose_connection_is_in_the_trash(
    pg: asyncpg.Pool, fakes: FakeWindmill, parent: bool
) -> None:
    """A trashed entry (for a child: its parent) is not read: the run ends
    skipped and not counted, and the schedule stays, so restoring the
    connection resumes it at its next slot (spec 12.10)."""
    entry = await add_entry(pg)
    source = entry
    if parent:
        source = await pg.fetchval(
            f"INSERT INTO {SCHEMA}.connection (name, url, parent_id) "
            "VALUES ('WFS', 'https://geo.example.org/wfs', $1) RETURNING id",
            entry,
        )
    slot = datetime.now(timezone.utc) + timedelta(hours=6)
    layer = await add_copy(pg, source, freq="daily", due=slot)
    await pg.execute(
        f"UPDATE {SCHEMA}.connection SET deleted_at = now() WHERE id = $1", entry
    )

    status, body = await refresh.refresh_copy(
        pg,
        user_id=uuid.uuid4(),
        layer_id=layer,
        retry=False,
        now=datetime.now(timezone.utc),
    )

    (run,) = await runs_of(pg, layer)
    assert (status, body["outcome"], body["reason"]) == (
        200,
        "skipped",
        "source_trashed",
    )
    assert (run["outcome"], run["reason"]) == ("skipped", "source_trashed")
    copy = await copy_of(pg, layer)
    assert (copy["schedule_freq"], copy["next_refresh_at"]) == ("daily", slot)
    assert (copy["refresh_status"], copy["failure_count"]) == ("updated", 0)
    assert fakes.submitted == []


async def test_linked_copy_names_the_entry(pg: asyncpg.Pool) -> None:
    parent = await add_entry(pg, "OGC Dienste Stadt")
    child = await pg.fetchval(
        f"INSERT INTO {SCHEMA}.connection (name, url, parent_id) "
        "VALUES ('WFS', 'https://geo.example.org/wfs', $1) RETURNING id",
        parent,
    )
    layer = await add_copy(pg, child, freq="weekly", due=None)
    plain = await pg.fetchval(f"INSERT INTO {SCHEMA}.layer DEFAULT VALUES RETURNING id")

    found = await refresh.linked_copy(layer)

    assert found == refresh.LinkedCopy(
        schedule_freq="weekly",
        connection_id=parent,
        connection_name="OGC Dienste Stadt",
    )
    assert await refresh.linked_copy(plain) is None
    assert await refresh.linked_copy("not-a-layer") is None
    # A copy whose connection was purged is still a copy.
    await pg.execute(f"DELETE FROM {SCHEMA}.connection WHERE id = $1", parent)
    assert await refresh.linked_copy(layer) == refresh.LinkedCopy(
        schedule_freq="weekly", connection_id=None, connection_name=None
    )


async def test_copies_of_entry(pg: asyncpg.Pool) -> None:
    parent = await add_entry(pg, "OGC Dienste Stadt")
    child = await pg.fetchval(
        f"INSERT INTO {SCHEMA}.connection (name, url, parent_id) "
        "VALUES ('WFS', 'https://geo.example.org/wfs', $1) RETURNING id",
        parent,
    )
    other = await add_entry(pg, "Andere")
    own = await add_copy(pg, parent, freq="off", due=None)
    of_child = await add_copy(pg, child, freq="daily", due=None)
    deleted = await add_copy(pg, child, freq="daily", due=None)
    await pg.execute(
        f"UPDATE {SCHEMA}.layer SET deleted_at = now() WHERE id = $1", deleted
    )
    await add_copy(pg, other, freq="daily", due=None)

    assert await refresh.copies_of_entry(pg, parent) == sorted([own, of_child])
