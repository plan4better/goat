"""The parent record against Postgres: written by `submit_job`, read by the
child route, expired records cleared on the next write.

Runs on a throwaway schema in the ``goat_unittest`` database
(``child_job_parent`` as migration 0028 creates it), dropped at the end, with
the repository's ``.env`` in the environment:
    set -a; . ../../.env; set +a
    uv run --no-sync pytest tests/integration/test_child_job_parents.py -m integration -v
"""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest

from processes.config import settings
from processes.services import child_jobs

DATABASE = "goat_unittest"
SCHEMA = f"child_job_parent_test_{os.getpid()}"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))
RUNNER = child_jobs.WORKFLOW_RUNNER_PATH
USER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"
#: Taken at import, before conftest's autouse fixture replaces them.
RECORD = child_jobs.record_parent
RECORDED = child_jobs.recorded_parent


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
CREATE TABLE {SCHEMA}.child_job_parent (
    job_id text PRIMARY KEY,
    script_path text NOT NULL,
    user_id uuid NOT NULL,
    expires_at timestamptz NOT NULL
);
"""


@pytest.fixture
async def pool(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[asyncpg.Pool]:
    try:
        pool = await asyncpg.create_pool(
            host=HOST,
            port=PORT,
            user=os.getenv("POSTGRES_USER", "postgres"),
            password=os.getenv("POSTGRES_PASSWORD", "postgres"),
            database=DATABASE,
            min_size=1,
            max_size=2,
            timeout=5,
        )
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await pool.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await pool.execute(_DDL)
    monkeypatch.setattr(settings, "CUSTOMER_SCHEMA", SCHEMA)
    monkeypatch.setattr(child_jobs, "RECORD_WAIT_SECONDS", 0.5)
    try:
        yield pool
    finally:
        await pool.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await pool.close()


async def test_a_recorded_parent_reads_back(pool: asyncpg.Pool) -> None:
    await RECORD(pool, JOB, RUNNER, USER)
    assert await RECORDED(pool, JOB) == (RUNNER, USER)
    left = await pool.fetchval(
        f"SELECT expires_at - now() FROM {SCHEMA}.child_job_parent WHERE job_id = $1",
        JOB,
    )
    assert left.total_seconds() > child_jobs.PARENT_RECORD_SECONDS - 60


async def test_an_unrecorded_job_is_no_parent(pool: asyncpg.Pool) -> None:
    await RECORD(pool, JOB, RUNNER, USER)
    assert await RECORDED(pool, str(uuid.uuid4())) is None


async def test_an_expired_record_is_no_parent_and_goes_on_the_next_write(
    pool: asyncpg.Pool,
) -> None:
    await pool.execute(
        f"INSERT INTO {SCHEMA}.child_job_parent VALUES "
        "($1, $2, $3, now() - interval '1 second')",
        JOB,
        RUNNER,
        USER,
    )
    assert await RECORDED(pool, JOB) is None
    other = str(uuid.uuid4())
    await RECORD(pool, other, RUNNER, USER)
    rows = await pool.fetch(f"SELECT job_id FROM {SCHEMA}.child_job_parent")
    assert [row["job_id"] for row in rows] == [other]


async def test_a_record_written_while_the_route_waits_is_found(
    pool: asyncpg.Pool,
) -> None:
    """The parent can start before `submit_job` wrote its record."""
    import asyncio

    async def late() -> None:
        await asyncio.sleep(0.2)
        await RECORD(pool, JOB, RUNNER, USER)

    writer = asyncio.create_task(late())
    assert await RECORDED(pool, JOB) == (RUNNER, USER)
    await writer
