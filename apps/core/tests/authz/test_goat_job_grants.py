"""What `customer.goat_job_grants()` gives the group role tools jobs log in
as: every table, sequence and function of the app schema, but neither the
sign-in column of `connection` nor the sealed grants, and nothing of the
assistant's schema; and that a job can create an OGC service entry's child
through `customer.connection_child`.

Roles are cluster-wide, so the test never creates `goat_job`. It creates a
throwaway group `goat_job_test_<pid>` and one login in it, passes the group's
name to the function, and drops both in teardown. The test schema's functions
are installed by the session fixture, like every function file.
"""

import json
import os
import secrets
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import pytest
from core.core.config import settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TEST_ASSISTANT_SCHEMA

S = settings.SCHEMA
GROUP = f"goat_job_test_{os.getpid()}"
LOGIN = f"{GROUP}_login"
PARENT = UUID("00000000-0000-0000-0000-00000000a001")


def _server() -> dict[str, object]:
    return {
        "host": settings.POSTGRES_SERVER,
        "port": settings.POSTGRES_PORT,
        "database": settings.POSTGRES_DB,
    }


async def _superuser() -> asyncpg.Connection:
    return await asyncpg.connect(
        **_server(),
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
    )


async def _drop_roles(admin: asyncpg.Connection) -> None:
    for role in (LOGIN, GROUP):
        exists = await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
        if exists:
            await admin.execute(f"DROP OWNED BY {role}")
            await admin.execute(f"DROP ROLE {role}")


@pytest.fixture
async def db(db_session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """A parent OGC service entry with a sign-in, and a sealed grant."""
    offers = {
        "offers": [{"kind": "wms", "url": "https://geo.example.org/geoserver/wms"}]
    }
    await db_session.execute(
        text(
            f"INSERT INTO {S}.connection (id, name, kind, url, config, delivery, "
            "auth_kind, secret_encrypted, updated_at) VALUES ("
            ":id, 'Server', 'ogc', "
            "'https://geo.example.org/geoserver/ows', CAST(:config AS jsonb), "
            "'server', 'basic', 'sealed', now())"
        ),
        {"id": PARENT, "config": json.dumps(offers)},
    )
    grant_id = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.connection_job_grant (job_id, ciphertext, "
                "expires_at) VALUES ('job', '\\x00'::bytea, "
                "now() + interval '1 hour') RETURNING id"
            )
        )
    ).scalar_one()
    await db_session.commit()
    yield db_session
    await db_session.execute(
        text(f"DELETE FROM {S}.connection WHERE parent_id = :p OR id = :p"),
        {"p": PARENT},
    )
    await db_session.execute(
        text(f"DELETE FROM {S}.connection_job_grant WHERE id = :id"), {"id": grant_id}
    )
    await db_session.commit()


@pytest.fixture
async def goat_job_login(db: AsyncSession) -> AsyncIterator[asyncpg.Connection]:
    """A connection as a job's login: a member of the test group, acting as
    it, after `goat_job_grants` ran for that group (twice: it is idempotent)."""
    password = secrets.token_urlsafe(24)
    admin = await _superuser()
    try:
        await _drop_roles(admin)
        await admin.execute(f"CREATE ROLE {GROUP} NOLOGIN")
        await admin.execute(
            f"CREATE ROLE {LOGIN} LOGIN PASSWORD '{password}' IN ROLE {GROUP}"
        )
        await admin.execute(f"ALTER ROLE {LOGIN} SET role = '{GROUP}'")
        await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        login = await asyncpg.connect(**_server(), user=LOGIN, password=password)
        try:
            yield login
        finally:
            await login.close()
    finally:
        try:
            await _drop_roles(admin)
        finally:
            await admin.close()


async def test_goat_job_cannot_read_secrets(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    assert await goat_job_login.fetchval("SELECT current_user") == GROUP
    for refused in (
        f"SELECT secret_encrypted FROM {S}.connection",
        f"SELECT * FROM {S}.connection",
        f"SELECT * FROM {S}.connection_job_grant",
        f"DELETE FROM {S}.connection_job_grant RETURNING ciphertext",
        f"UPDATE {S}.connection SET secret_encrypted = 'x'",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await goat_job_login.fetch(refused)

    rows = await goat_job_login.fetch(f"SELECT id, kind, url FROM {S}.connection")
    assert (PARENT, "ogc") in {(r["id"], r["kind"]) for r in rows}
    await goat_job_login.execute(
        f"UPDATE {S}.connection SET status = 'ok' WHERE id = $1", PARENT
    )
    # The rest of the app schema: tables and sequences.
    await goat_job_login.fetch(f"SELECT id FROM {S}.layer LIMIT 1")
    await goat_job_login.fetch(f"SELECT id FROM {S}.connection_refresh_run LIMIT 1")


async def test_goat_job_gets_nothing_of_the_assistant_schema(
    goat_job_login: asyncpg.Connection,
) -> None:
    allowed = await goat_job_login.fetchval(
        "SELECT has_schema_privilege($1, $2, 'USAGE')", GROUP, TEST_ASSISTANT_SCHEMA
    )
    assert allowed is False


async def test_goat_job_calls_connection_child(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    assert await goat_job_login.fetchval(
        "SELECT has_function_privilege($1, $2, 'EXECUTE')",
        GROUP,
        f"{S}.connection_child(uuid, text, text, text)",
    )
    child = await goat_job_login.fetchval(
        f"SELECT {S}.connection_child($1, 'wfs', "
        "'https://geo.example.org/geoserver/wfs', 'wfs')",
        PARENT,
    )
    again = await goat_job_login.fetchval(
        f"SELECT {S}.connection_child($1, 'wfs', "
        "'https://geo.example.org/geoserver/wfs')",
        PARENT,
    )
    assert child == again
    row = await goat_job_login.fetchrow(
        f"SELECT parent_id, delivery, status FROM {S}.connection WHERE id = $1",
        child,
    )
    assert tuple(row) == (PARENT, "server", "unknown")


async def test_goat_job_cannot_call_functions_revoked_from_public(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """The billing functions revoked from PUBLIC stay revoked for jobs, while
    the functions granted to them still run on the same login."""
    organization = "00000000-0000-0000-0000-0000000000b1"
    for refused, name in (
        (f"SELECT {S}.ai_credits_left('{organization}')", "ai_credits_left"),
        (
            f"SELECT {S}.charge_ai_answer('{organization}', '{organization}', "
            f"'{organization}', 1, '{{}}'::jsonb)",
            "charge_ai_answer",
        ),
    ):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError,
            match=f"permission denied for function {name}",
        ):
            await goat_job_login.fetchval(refused)
    assert await goat_job_login.fetchval(
        f"SELECT {S}.connection_child($1, 'wms', "
        "'https://geo.example.org/geoserver/wms')",
        PARENT,
    )


async def test_goat_job_grants_without_the_role_does_nothing(
    db_session: AsyncSession,
) -> None:
    missing = f"{GROUP}_missing"
    await db_session.execute(
        text(f"SELECT {S}.goat_job_grants(:role)"), {"role": missing}
    )
    # No role was made, and no privilege of the schema, its tables or its
    # functions names it.
    exists = await db_session.execute(
        text("SELECT count(*) FROM pg_roles WHERE rolname = :role"), {"role": missing}
    )
    assert exists.scalar_one() == 0
    named = await db_session.execute(
        text(
            """SELECT
                 (SELECT count(*) FROM pg_namespace
                  WHERE nspname = :schema AND nspacl::text LIKE :acl)
               + (SELECT count(*) FROM pg_class
                  WHERE relnamespace = CAST(:schema AS regnamespace)
                    AND relacl::text LIKE :acl)
               + (SELECT count(*) FROM pg_attribute a
                  JOIN pg_class c ON c.oid = a.attrelid
                  WHERE c.relnamespace = CAST(:schema AS regnamespace)
                    AND a.attacl::text LIKE :acl)
               + (SELECT count(*) FROM pg_proc
                  WHERE pronamespace = CAST(:schema AS regnamespace)
                    AND proacl::text LIKE :acl)"""
        ),
        {"schema": S, "acl": f"%{missing}=%"},
    )
    assert named.scalar_one() == 0
