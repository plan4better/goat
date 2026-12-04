"""The refresh dispatcher against Postgres: two replicas ticking at the same
instant start each due copy once, the checks before a job end the claimed
run, and the redeem route ends the run of a job whose grant expired.

Runs on a throwaway schema in the ``goat_unittest`` database, dropped at the
end: the store's tables as migration 0028 creates them (the partial unique
index on running runs verbatim), the columns of ``connection``, ``layer`` and
``user`` the store reads, and stand-ins for ``layer_write_allowed`` and
``credits_exhausted``. Windmill is a fake; grants go to conftest's memory
store. Run with the repository's ``.env`` in the environment:
    set -a; . ../../.env; set +a
    uv run --no-sync pytest tests/integration/test_dispatcher_replicas.py -m integration -v
With POSTGRES_TRANSACTION_POOLER set, POSTGRES_SERVER and POSTGRES_PORT name
a pooler in transaction mode and every connection goes through it, as
processes connects.
"""

from __future__ import annotations

import asyncio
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
from goatlib.connections.refresh import MESSAGES
from goatlib.connections.refresh_store import Capacity

from processes.config import settings
from processes.services import access, dispatcher, grants, job_logins, job_submit
from processes.services.windmill_client import WindmillError, WindmillJobNotFound

DATABASE = "goat_unittest"
SCHEMA = f"refresh_dispatcher_test_{os.getpid()}"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))
POOLER = transaction_pooler_enabled()
WIDE = Capacity(total=100, per_connection=100, per_host=100)
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"
TOKEN = "jwt_eyJhbGciOiJIUzI1NiJ9.eyJqb2JfaWQiOiJ4In0.c2lnbmF0dXJl"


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
    url text NOT NULL,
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
-- Stand-ins for core's rules: the layers listed here are not writable by
-- their owner; organizations listed here are out of credits.
CREATE TABLE {SCHEMA}.write_denied (layer_id uuid PRIMARY KEY);
CREATE TABLE {SCHEMA}.no_credits (organization_id uuid PRIMARY KEY);
CREATE FUNCTION {SCHEMA}.layer_write_allowed(layer_id_input uuid, user_id_input uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM {SCHEMA}.layer l
                   WHERE l.id = layer_id_input AND l.user_id = user_id_input)
       AND NOT EXISTS (SELECT 1 FROM {SCHEMA}.write_denied d
                       WHERE d.layer_id = layer_id_input)
$$;
CREATE FUNCTION {SCHEMA}.credits_exhausted(p_organization_id uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM {SCHEMA}.no_credits n
                   WHERE n.organization_id = p_organization_id)
$$;
"""


async def _pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=HOST,
        port=PORT,
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", "postgres"),
        database=DATABASE,
        min_size=1,
        max_size=3,
        timeout=5,
        **asyncpg_connect_args("goat-dispatcher-test", POOLER),
    )


class FakeWindmill:
    """Submissions recorded, each answered with a fresh job id."""

    def __init__(self) -> None:
        self.submitted: list[dict[str, Any]] = []
        self.fail = False
        # Jobs it does not know (another install's), and a gate submissions
        # wait at while it is set.
        self.unknown_jobs = False
        self.asked: list[str] = []
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()

    async def run_script_async(
        self, script_path: str, args: dict[str, Any], parent_job: str | None = None
    ) -> str:
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise WindmillError("Failed to submit job: 503")
        job_id = str(uuid.uuid4())
        self.submitted.append({"script_path": script_path, "args": args, "job": job_id})
        return job_id

    async def get_job_status(self, job_id: str) -> dict[str, Any]:
        self.asked.append(job_id)
        if self.unknown_jobs:
            raise WindmillJobNotFound(job_id)
        return {"type": "QueuedJob", "running": True, "canceled": False}


@pytest.fixture
async def pools(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[asyncpg.Pool, asyncpg.Pool]]:
    try:
        first, second = await _pool(), await _pool()
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await first.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await first.execute(_DDL)
    monkeypatch.setattr(settings, "CUSTOMER_SCHEMA", SCHEMA)
    # A stack may switch dispatching off; these tests dispatch unless one
    # switches it off itself.
    monkeypatch.setattr(settings, "CONNECTION_REFRESH_DISPATCH", True)

    async def get_pool() -> asyncpg.Pool:
        return first

    monkeypatch.setattr(access, "get_pool", get_pool)

    async def no_logins(**kwargs: Any) -> int:
        return 0

    # The role admin's cleanup acts on the whole server's job logins.
    monkeypatch.setattr(job_logins, "drop_expired_job_logins", no_logins)
    try:
        yield first, second
    finally:
        await first.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await first.close()
        await second.close()


@pytest.fixture
def windmill(monkeypatch: pytest.MonkeyPatch) -> FakeWindmill:
    fake = FakeWindmill()
    monkeypatch.setattr(job_submit, "windmill_client", fake)
    return fake


async def add_copies(
    pg: asyncpg.Pool, count: int, *, connections: int = 3, due: datetime
) -> dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID]]:
    """``count`` due daily copies over ``connections`` connections, each layer
    with an owner of its own; layer id -> (connection id, owner id)."""
    entries = [
        await pg.fetchval(
            f"INSERT INTO {SCHEMA}.connection (url) VALUES ($1) RETURNING id",
            f"https://geo{n}.example.org/wfs",
        )
        for n in range(connections)
    ]
    copies = {}
    for n in range(count):
        owner = uuid.uuid4()
        await pg.execute(
            f'INSERT INTO {SCHEMA}."user" (id, organization_id) VALUES ($1, $2)',
            owner,
            uuid.uuid4(),
        )
        layer = await pg.fetchval(
            f"INSERT INTO {SCHEMA}.layer (user_id) VALUES ($1) RETURNING id", owner
        )
        connection = entries[n % connections]
        await pg.execute(
            f"INSERT INTO {SCHEMA}.connection_layer (layer_id, connection_id, "
            "schedule_freq, schedule_tz, next_refresh_at, refresh_status) "
            "VALUES ($1, $2, 'daily', 'Europe/Berlin', $3, 'updated')",
            layer,
            connection,
            due,
        )
        copies[layer] = (connection, owner)
    return copies


def now() -> datetime:
    return datetime.now(timezone.utc)


async def test_two_replicas_one_run(
    pools: tuple[asyncpg.Pool, asyncpg.Pool],
    windmill: FakeWindmill,
    fake_grant_store: Any,
) -> None:
    first, second = pools
    at = now()
    copies = await add_copies(first, 15, due=at - timedelta(minutes=1))
    replicas = [
        dispatcher.RefreshDispatcher(pool=pool, capacity=WIDE, windmill=windmill)  # type: ignore[arg-type]
        for pool in (first, second)
    ]
    reports = await asyncio.gather(*(r.tick(at) for r in replicas))

    submitted = [s["args"]["layer_id"] for s in windmill.submitted]
    assert len(submitted) == 15
    assert sorted(submitted) == sorted(str(layer) for layer in copies)
    assert sum(r.claimed for r in reports) == 15
    assert sum(r.submitted for r in reports) == 15
    assert any(r.leader for r in reports)

    runs = await first.fetch(
        f"SELECT id, layer_id, job_id, outcome FROM {SCHEMA}.connection_refresh_run"
    )
    assert len(runs) == 15
    assert {r["outcome"] for r in runs} == {"running"}
    # Each run carries the job submitted with its id.
    jobs = {s["args"]["run_id"]: s["job"] for s in windmill.submitted}
    assert {str(r["id"]): r["job_id"] for r in runs} == jobs
    for sent in windmill.submitted:
        layer = uuid.UUID(sent["args"]["layer_id"])
        assert sent["script_path"] == "f/goat/tools/layer_update"
        assert sent["args"]["user_id"] == str(copies[layer][1])
        assert set(sent["args"]) == {
            "layer_id",
            "run_id",
            "user_id",
            "_grant_id",
            "_grant_key",
        }
    # Each grant issued for the copy's owner and connection.
    issued = sorted(
        (str(g["user_id"]), str(g["connection_id"])) for g in fake_grant_store.issued
    )
    assert issued == sorted((str(o), str(c)) for c, o in copies.values())

    # A tick right after finds nothing more to start.
    again = await replicas[1].tick(at + timedelta(seconds=1))
    assert again.claimed == 0
    assert len(windmill.submitted) == 15


async def test_owner_who_cannot_write_holds_the_copy(
    pools: tuple[asyncpg.Pool, asyncpg.Pool], windmill: FakeWindmill
) -> None:
    first, _ = pools
    at = now()
    copies = await add_copies(first, 1, due=at - timedelta(minutes=1))
    [layer] = copies
    await first.execute(f"INSERT INTO {SCHEMA}.write_denied VALUES ($1)", layer)
    report = await dispatcher.RefreshDispatcher(
        pool=first,
        capacity=WIDE,
        windmill=windmill,  # type: ignore[arg-type]
    ).tick(at)
    assert report.skipped == {"owner_missing": 1}
    assert windmill.submitted == []
    run = await first.fetchrow(
        f"SELECT outcome, reason, message, job_id FROM {SCHEMA}.connection_refresh_run"
    )
    assert dict(run) == {
        "outcome": "held",
        "reason": "owner_missing",
        "message": MESSAGES["owner_missing"],
        "job_id": None,
    }
    copy = await first.fetchrow(
        f"SELECT refresh_status, failure_count, next_refresh_at "
        f"FROM {SCHEMA}.connection_layer"
    )
    assert dict(copy) == {
        "refresh_status": "needs_review",
        "failure_count": 0,
        "next_refresh_at": None,
    }


async def test_out_of_credits_skips_and_keeps_the_schedule(
    pools: tuple[asyncpg.Pool, asyncpg.Pool],
    windmill: FakeWindmill,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, _ = pools
    monkeypatch.setattr(settings, "BILLING_ENABLED", True)
    at = now()
    await add_copies(first, 1, due=at - timedelta(minutes=1))
    await first.execute(
        f'INSERT INTO {SCHEMA}.no_credits SELECT organization_id FROM {SCHEMA}."user"'
    )
    report = await dispatcher.RefreshDispatcher(
        pool=first,
        capacity=WIDE,
        windmill=windmill,  # type: ignore[arg-type]
    ).tick(at)
    assert report.skipped == {"credits": 1}
    assert windmill.submitted == []
    run = await first.fetchrow(
        f"SELECT outcome, reason FROM {SCHEMA}.connection_refresh_run"
    )
    assert dict(run) == {"outcome": "skipped", "reason": "credits"}
    copy = await first.fetchrow(
        f"SELECT failure_count, next_refresh_at FROM {SCHEMA}.connection_layer"
    )
    assert copy["failure_count"] == 0
    assert copy["next_refresh_at"] > at


async def test_a_failed_submission_fails_the_run(
    pools: tuple[asyncpg.Pool, asyncpg.Pool],
    windmill: FakeWindmill,
    fake_grant_store: Any,
) -> None:
    first, _ = pools
    windmill.fail = True
    at = now()
    await add_copies(first, 1, due=at - timedelta(minutes=1))
    report = await dispatcher.RefreshDispatcher(
        pool=first,
        capacity=WIDE,
        windmill=windmill,  # type: ignore[arg-type]
    ).tick(at)
    assert report.skipped == {"upstream_error": 1}
    run = await first.fetchrow(
        f"SELECT outcome, reason, message, job_id FROM {SCHEMA}.connection_refresh_run"
    )
    assert dict(run) == {
        "outcome": "failed",
        "reason": "upstream_error",
        "message": "Could not start the refresh",
        "job_id": None,
    }
    assert (
        await first.fetchval(f"SELECT failure_count FROM {SCHEMA}.connection_layer")
        == 1
    )
    # submit_job deleted the grant it issued for the job never started.
    assert len(fake_grant_store.discarded) == 1


async def test_a_tick_clears_expired_grants_and_parent_records(
    pools: tuple[asyncpg.Pool, asyncpg.Pool], windmill: FakeWindmill
) -> None:
    first, _ = pools
    at = now()
    copies = await add_copies(first, 1, due=at + timedelta(hours=1))
    [layer] = copies
    await first.execute(
        f"INSERT INTO {SCHEMA}.connection_refresh_run "
        "(layer_id, batch_id, trigger, started_at, job_id) "
        "VALUES ($1, gen_random_uuid(), 'schedule', $2, $3)",
        layer,
        at - timedelta(minutes=70),
        JOB,
    )
    await first.execute(
        f"INSERT INTO {SCHEMA}.connection_job_grant (job_id, ciphertext, expires_at) "
        "VALUES ($1, 'x', $2)",
        JOB,
        at - timedelta(minutes=10),
    )
    await first.execute(
        f"INSERT INTO {SCHEMA}.child_job_parent VALUES "
        "('old', 'f/goat/tools/workflow_runner', gen_random_uuid(), $1), "
        "('live', 'f/goat/tools/workflow_runner', gen_random_uuid(), $2)",
        at - timedelta(seconds=1),
        at + timedelta(hours=1),
    )
    report = await dispatcher.RefreshDispatcher(
        pool=first,
        capacity=WIDE,
        windmill=windmill,  # type: ignore[arg-type]
    ).tick(at)
    assert report.housekeeping["grants"] == 1
    assert report.housekeeping["queue_wait"] == 1
    assert report.housekeeping["child_job_parents"] == 1
    run = await first.fetchrow(
        f"SELECT outcome, reason FROM {SCHEMA}.connection_refresh_run"
    )
    assert dict(run) == {"outcome": "skipped", "reason": "queue_wait"}
    parents = await first.fetch(f"SELECT job_id FROM {SCHEMA}.child_job_parent")
    assert [p["job_id"] for p in parents] == ["live"]


async def test_redeem_expired_finishes_run(
    pools: tuple[asyncpg.Pool, asyncpg.Pool], monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _ = pools
    # The real store, not conftest's recorder.
    monkeypatch.setattr(grants, "finish_run_of_job", refresh_store.finish_run_of_job)

    async def job_of_token(token: str) -> str | None:
        return JOB if token == TOKEN else None

    monkeypatch.setattr(grants.windmill_client, "job_of_token", job_of_token)
    at = now()
    copies = await add_copies(first, 1, due=at + timedelta(hours=1))
    [layer] = copies
    await first.execute(
        f"UPDATE {SCHEMA}.connection_layer "
        "SET failure_count = 1, refresh_status = 'refreshing'"
    )
    run_id = await first.fetchval(
        f"INSERT INTO {SCHEMA}.connection_refresh_run "
        "(layer_id, batch_id, trigger, job_id) "
        "VALUES ($1, gen_random_uuid(), 'schedule', $2) RETURNING id",
        layer,
        JOB,
    )
    grant_id = await first.fetchval(
        f"INSERT INTO {SCHEMA}.connection_job_grant (job_id, ciphertext, expires_at) "
        "VALUES ($1, 'x', now() - interval '1 second') RETURNING id",
        JOB,
    )
    with pytest.raises(grants.GrantExpiredError):
        await grants.redeem(first, grant_id, TOKEN)
    run = await first.fetchrow(
        f"SELECT outcome, reason, message FROM {SCHEMA}.connection_refresh_run "
        "WHERE id = $1",
        run_id,
    )
    assert dict(run) == {
        "outcome": "skipped",
        "reason": "queue_wait",
        "message": MESSAGES["queue_wait"],
    }
    copy = await first.fetchrow(
        f"SELECT failure_count, refresh_status FROM {SCHEMA}.connection_layer"
    )
    assert dict(copy) == {"failure_count": 1, "refresh_status": "updated"}
    assert (
        await first.fetchval(f"SELECT count(*) FROM {SCHEMA}.connection_job_grant") == 0
    )


async def test_switched_off_only_clears_what_expired(
    pools: tuple[asyncpg.Pool, asyncpg.Pool],
    windmill: FakeWindmill,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another install shares the database and dispatches: this one starts
    nothing and leaves that install's stale run alone (its own Windmill does
    not know the job), but still deletes the expired grant and ends that
    job's run as a queue wait."""
    first, _ = pools
    monkeypatch.setattr(settings, "CONNECTION_REFRESH_DISPATCH", False)
    windmill.unknown_jobs = True
    at = now()
    copies = await add_copies(first, 3, due=at - timedelta(minutes=1))
    stale, waited, due = list(copies)
    other_job = "01a23228-98ce-763f-9d7d-99c70a75df91"
    for layer, job in ((stale, other_job), (waited, JOB)):
        await first.execute(
            f"INSERT INTO {SCHEMA}.connection_refresh_run "
            "(layer_id, batch_id, trigger, started_at, job_id) "
            "VALUES ($1, gen_random_uuid(), 'schedule', $2, $3)",
            layer,
            at - timedelta(minutes=70),
            job,
        )
    await first.execute(
        f"INSERT INTO {SCHEMA}.connection_job_grant (job_id, ciphertext, expires_at) "
        "VALUES ($1, 'x', $2)",
        JOB,
        at - timedelta(minutes=10),
    )
    report = await dispatcher.RefreshDispatcher(
        pool=first,
        capacity=WIDE,
        windmill=windmill,  # type: ignore[arg-type]
    ).tick(at)
    assert report.claimed == 0
    assert windmill.submitted == []
    assert windmill.asked == []
    runs = {
        r["layer_id"]: (r["outcome"], r["reason"])
        for r in await first.fetch(
            f"SELECT layer_id, outcome, reason FROM {SCHEMA}.connection_refresh_run"
        )
    }
    assert runs == {
        stale: ("running", None),
        waited: ("skipped", "queue_wait"),
    }
    assert (
        await first.fetchval(
            f"SELECT next_refresh_at FROM {SCHEMA}.connection_layer WHERE layer_id = $1",
            due,
        )
        < at
    )
    assert report.housekeeping["grants"] == 1


async def test_a_shutdown_during_a_tick_leaves_no_run_without_its_job(
    pools: tuple[asyncpg.Pool, asyncpg.Pool], windmill: FakeWindmill
) -> None:
    first, _ = pools
    at = now()
    await add_copies(first, 4, due=at - timedelta(minutes=1))
    windmill.gate = asyncio.Event()
    loop = asyncio.create_task(
        dispatcher.RefreshDispatcher(
            pool=first,
            capacity=WIDE,
            windmill=windmill,  # type: ignore[arg-type]
        ).run_forever()
    )
    await asyncio.wait_for(windmill.entered.wait(), 10)
    loop.cancel()
    await asyncio.sleep(0.1)
    assert not loop.done()
    windmill.gate.set()
    await asyncio.wait({loop}, timeout=10)
    assert loop.cancelled()
    runs = await first.fetch(
        f"SELECT outcome, job_id FROM {SCHEMA}.connection_refresh_run"
    )
    assert len(runs) == 4
    assert all(r["outcome"] == "running" and r["job_id"] for r in runs)
    assert len(windmill.submitted) == 4
