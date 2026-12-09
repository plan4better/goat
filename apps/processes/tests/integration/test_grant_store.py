"""The grant store against Postgres: issue, bind, redeem once.

The statements of ``processes.services.grants`` run on a throwaway schema in
the ``goat_unittest`` database (``connection`` and ``connection_job_grant``
as migration 0028 creates them, the columns the store reads), dropped at
the end. Windmill's answer for a token and the access check are faked: the
token binding has its own test (test_windmill_job_token.py), the access SQL
its own in core (tests/authz/test_processes_access_sql.py).

Runs with the repository's ``.env`` in the environment:
    set -a; . ../../.env; set +a
    uv run --no-sync pytest tests/integration/test_grant_store.py -m integration -v
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from cryptography.fernet import Fernet
from goatlib.grants import decode_key, unseal
from goatlib.secrets import SecretBox

from processes.config import settings
from processes.services import grants, job_logins
from processes.services.grants import (
    ConnectionNotAllowed,
    GrantBindingError,
    GrantExpiredError,
    GrantNotFound,
    attach_job,
    issue_grant,
    redeem,
)
from processes.services.job_logins import JobCredentials

DATABASE = "goat_unittest"
SCHEMA = f"grant_store_test_{os.getpid()}"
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
    pytest.mark.skipif(
        not _database_reachable(), reason=f"no database at {HOST}:{PORT}"
    ),
]

USER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"
OTHER_JOB = "01a23228-98ce-763f-9d7d-99c70a75df91"
PASSWORD = "p4ssw0rd-integration"
KEY = Fernet.generate_key().decode()

_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL DEFAULT 'test',
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    parent_id uuid REFERENCES {SCHEMA}.connection (id),
    deleted_at timestamptz
);
CREATE TABLE {SCHEMA}.connection_job_grant (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    connection_id uuid,
    job_id text,
    ciphertext bytea NOT NULL,
    expires_at timestamptz NOT NULL
);
"""


@pytest.fixture
async def pool(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[asyncpg.Pool]:
    login = {
        "host": HOST,
        "port": PORT,
        "user": os.getenv("POSTGRES_USER", "postgres"),
        "password": os.getenv("POSTGRES_PASSWORD", "postgres"),
        "database": DATABASE,
    }
    try:
        pool = await asyncpg.create_pool(**login, min_size=1, max_size=4, timeout=5)
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await pool.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await pool.execute(_DDL)

    async def allow(user_id: Any, entries: list[dict[str, str]]) -> list:
        return []

    async def job_of_token(token: str) -> str | None:
        return JOB if token == "wm-token" else None

    monkeypatch.setattr(settings, "CUSTOMER_SCHEMA", SCHEMA)
    monkeypatch.setattr(
        settings, "CONNECTION_SECRETS_KEY", type(settings.CONNECTION_SECRETS_KEY)(KEY)
    )
    monkeypatch.setattr("processes.services.access.denied_references", allow)
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: None)
    monkeypatch.setattr(grants.windmill_client, "job_of_token", job_of_token)
    try:
        yield pool
    finally:
        await pool.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await pool.close()


async def add_connection(
    pool: asyncpg.Pool,
    *,
    kind: str = "wfs",
    url: str = "https://geo.example.org/wfs",
    auth_kind: str = "basic",
    config: dict[str, Any] | None = None,
    parent_id: uuid.UUID | None = None,
    username: str = "reader",
) -> uuid.UUID:
    secret = (
        SecretBox([KEY]).encrypt({"username": username, "password": PASSWORD})
        if auth_kind != "none"
        else None
    )
    return await pool.fetchval(
        f"INSERT INTO {SCHEMA}.connection "
        "(kind, url, config, auth_kind, secret_encrypted, parent_id) "
        "VALUES ($1, $2, $3::jsonb, $4, $5, $6) RETURNING id",
        kind,
        url,
        json.dumps(config or {}),
        auth_kind,
        secret,
        parent_id,
    )


async def issue(pool: asyncpg.Pool, connection_id: uuid.UUID | None) -> Any:
    return await issue_grant(
        pool,
        connection_id=connection_id,
        credentials=JobCredentials(db=True),
        user_id=USER,
    )


def opened(issued: Any, ciphertext: bytes) -> Any:
    return unseal(ciphertext, decode_key(issued.key), grant_id=str(issued.grant_id))


async def test_issue_bind_redeem_once(pool: asyncpg.Pool) -> None:
    cid = await add_connection(pool)
    issued = await issue(pool, cid)
    row = await pool.fetchrow(
        f"SELECT connection_id, job_id, ciphertext, "
        "expires_at - now() AS left FROM "
        f"{SCHEMA}.connection_job_grant WHERE id = $1",
        issued.grant_id,
    )
    assert row["connection_id"] == cid
    assert row["job_id"] is None
    assert PASSWORD.encode() not in row["ciphertext"]
    assert 3590 < row["left"].total_seconds() <= 3600

    await attach_job(pool, issued.grant_id, JOB)
    ciphertext = await redeem(pool, issued.grant_id, "wm-token")
    bundle = opened(issued, ciphertext)
    assert bundle.signin.password == PASSWORD
    assert bundle.signin.hosts == ("geo.example.org",)
    with pytest.raises(GrantNotFound):
        await redeem(pool, issued.grant_id, "wm-token")
    assert (
        await pool.fetchval(f"SELECT count(*) FROM {SCHEMA}.connection_job_grant") == 0
    )


async def test_child_grant_uses_parent_signin(pool: asyncpg.Pool) -> None:
    parent = await add_connection(
        pool,
        kind="ogc",
        url="https://geo.example.org/ows",
        config={"offers": [{"url": "https://features.example.org/wfs"}]},
        username="parent-reader",
    )
    child = await add_connection(
        pool,
        kind="wfs",
        url="https://features.example.org/wfs",
        auth_kind="none",
        parent_id=parent,
    )
    issued = await issue(pool, child)
    await attach_job(pool, issued.grant_id, JOB)
    bundle = opened(issued, await redeem(pool, issued.grant_id, "wm-token"))
    assert bundle.connection_id == str(child)
    assert bundle.signin.username == "parent-reader"
    assert bundle.signin.hosts == ("features.example.org",)


async def test_redeem_other_job_refused(pool: asyncpg.Pool) -> None:
    issued = await issue(pool, None)
    await attach_job(pool, issued.grant_id, OTHER_JOB)
    with pytest.raises(GrantBindingError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert await pool.fetchval(
        f"SELECT count(*) FROM {SCHEMA}.connection_job_grant WHERE id = $1",
        issued.grant_id,
    )


async def test_redeem_expired(pool: asyncpg.Pool) -> None:
    issued = await issue(pool, None)
    await attach_job(pool, issued.grant_id, JOB)
    await pool.execute(
        f"UPDATE {SCHEMA}.connection_job_grant "
        "SET expires_at = now() - interval '1 second' WHERE id = $1",
        issued.grant_id,
    )
    with pytest.raises(GrantExpiredError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert not await pool.fetchval(
        f"SELECT count(*) FROM {SCHEMA}.connection_job_grant WHERE id = $1",
        issued.grant_id,
    )


async def test_redeem_expired_with_another_jobs_token(pool: asyncpg.Pool) -> None:
    """Another running job's token: 403 and the row stays; the grant's own
    job then gets 410 and the row goes."""
    issued = await issue(pool, None)
    await attach_job(pool, issued.grant_id, OTHER_JOB)
    await pool.execute(
        f"UPDATE {SCHEMA}.connection_job_grant "
        "SET expires_at = now() - interval '1 second' WHERE id = $1",
        issued.grant_id,
    )
    with pytest.raises(GrantBindingError):
        await redeem(pool, issued.grant_id, "wm-token")
    count = f"SELECT count(*) FROM {SCHEMA}.connection_job_grant WHERE id = $1"
    assert await pool.fetchval(count, issued.grant_id) == 1
    await pool.execute(
        f"UPDATE {SCHEMA}.connection_job_grant SET job_id = $2 WHERE id = $1",
        issued.grant_id,
        JOB,
    )
    with pytest.raises(GrantExpiredError):
        await redeem(pool, issued.grant_id, "wm-token")
    assert await pool.fetchval(count, issued.grant_id) == 0


async def test_redeem_waits_for_job_id(pool: asyncpg.Pool) -> None:
    issued = await issue(pool, None)

    async def submitted_later() -> None:
        await asyncio.sleep(1)
        await attach_job(pool, issued.grant_id, JOB)

    later = asyncio.create_task(submitted_later())
    assert await redeem(pool, issued.grant_id, "wm-token")
    await later


async def test_concurrent_redeems_hand_over_once(pool: asyncpg.Pool) -> None:
    issued = await issue(pool, None)
    await attach_job(pool, issued.grant_id, JOB)
    results = await asyncio.gather(
        *(redeem(pool, issued.grant_id, "wm-token") for _ in range(4)),
        return_exceptions=True,
    )
    assert sum(isinstance(r, bytes) for r in results) == 1
    assert all(isinstance(r, bytes | GrantNotFound) for r in results)


async def test_no_grant_for_a_connection_the_user_may_not_read(
    pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def deny(user_id: Any, entries: list[dict[str, str]]) -> list:
        return entries

    monkeypatch.setattr("processes.services.access.denied_references", deny)
    cid = await add_connection(pool)
    with pytest.raises(ConnectionNotAllowed):
        await issue(pool, cid)
    assert (
        await pool.fetchval(f"SELECT count(*) FROM {SCHEMA}.connection_job_grant") == 0
    )
