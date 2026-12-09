"""A database login of its own for each tools job, and its end.

processes creates the login as the role admin (goat_job_admin):
``goat_job_<12 hex>``, a member of the group ``goat_job``, ``VALID UNTIL`` the
job's limit plus a margin, the group set as its role, the password sent as a
SCRAM verifier. Housekeeping drops the expired ones, ending their open
sessions first (``VALID UNTIL`` only stops new connections). At start,
processes creates the group when missing and runs ``goat_job_grants()`` as
the schemas' owner, naming the DuckLake catalog schema.

Roles are cluster-wide, so these tests never create ``goat_job`` or
``goat_job_admin``: they create throwaway roles of one family and drop them
all: ``goat_job_test_<pid>`` (the group), ``goat_job_test_<pid>_<hex>``
(logins), ``goat_job_test_<pid>_admin`` (stands for goat_job_admin) and
``goat_job_test_<pid>_owner`` (stands for the app's database user).

Runs in the ``goat_unittest`` database only, with the repository's ``.env``
in the environment (a superuser in POSTGRES_USER creates the throwaway roles):
    set -a; . ../../.env; set +a
    uv run --no-sync pytest tests/integration/test_job_logins.py -m integration -v
Set JOB_LOGIN_TEST_POOLER=<host>:<port> to also connect through a PgBouncer
in transaction mode in front of the same server.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import socket
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from processes.services.job_logins import (
    JOB_LOGIN_LIFETIME_SECONDS,
    PgLogin,
    _drop_login,
    admin_holds_group,
    create_job_login,
    drop_expired_job_logins,
    drop_job_login,
    ensure_job_group,
    run_job_grants,
)


def _database_reachable() -> bool:
    try:
        socket.create_connection(
            (
                os.getenv("POSTGRES_SERVER", "localhost"),
                int(os.getenv("POSTGRES_PORT", "5432")),
            ),
            timeout=2,
        ).close()
    except OSError:
        return False
    return True


# CI's processes job has no database: skipped there, like every file here.
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _database_reachable(), reason="no database reachable"),
]

DATABASE = "goat_unittest"
PID = os.getpid()
GROUP = f"goat_job_test_{PID}"
ADMIN = f"goat_job_test_{PID}_admin"
OWNER = f"goat_job_test_{PID}_owner"
SCHEMA = f"goat_job_test_{PID}_customer"
LAKE = f"goat_job_test_{PID}_lake"
OWN = f"goat_job_test_{PID}_own"
POOLER = os.getenv("JOB_LOGIN_TEST_POOLER", "")

GRANTS_SQL = (
    Path(__file__).resolve().parents[3]
    / "core"
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "connections"
    / "goat_job_grants.sql"
)

_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    secret_hint jsonb,
    status text NOT NULL DEFAULT 'unknown',
    user_id uuid,
    parent_id uuid REFERENCES {SCHEMA}.connection (id)
);
CREATE TABLE {SCHEMA}.connection_job_grant (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id text,
    ciphertext bytea NOT NULL,
    expires_at timestamptz NOT NULL
);
INSERT INTO {SCHEMA}.connection (name, kind, url, auth_kind, secret_encrypted)
    VALUES ('Signed in', 'wfs', 'https://geo.example.org/wfs', 'basic', 'sealed');
CREATE SCHEMA {LAKE};
CREATE TABLE {LAKE}.ducklake_metadata (key text, value text, scope text, scope_id bigint);
CREATE TABLE {LAKE}.ducklake_table (table_id bigint, table_name text)
"""


def _server() -> dict[str, Any]:
    return {
        "host": os.getenv("POSTGRES_SERVER", "localhost"),
        "port": int(os.getenv("POSTGRES_PORT", "5432")),
        "database": DATABASE,
    }


def _superuser() -> dict[str, Any]:
    return {
        **_server(),
        "user": os.getenv("POSTGRES_USER", "postgres"),
        "password": os.getenv("POSTGRES_PASSWORD", "postgres"),
    }


def _login(user: str, password: str, *, pooled: bool = False) -> PgLogin:
    host, port = _server()["host"], _server()["port"]
    if pooled:
        host, raw_port = POOLER.rsplit(":", 1)
        port = int(raw_port)
    return PgLogin(
        user=user,
        password=password,
        host=host,
        port=port,
        database=DATABASE,
        transaction_pooler=pooled,
    )


ADMIN_LOGIN = _login(ADMIN, secrets.token_urlsafe(24))
OWNER_LOGIN = _login(OWNER, secrets.token_urlsafe(24))


async def _superuser_fetch(sql: str, *args: Any) -> list[asyncpg.Record]:
    con = await asyncpg.connect(**_superuser())
    try:
        return await con.fetch(sql, *args)
    finally:
        await con.close()


async def _connect(login: Any, **server: Any) -> asyncpg.Connection:
    """A session as `login` (a PgLogin or a DbLogin), directly by default."""
    return await asyncpg.connect(
        **{**_server(), **server},
        user=login.user,
        password=login.password,
        statement_cache_size=0,
    )


async def _setup() -> None:
    su = await asyncpg.connect(**_superuser())
    try:
        await su.execute(
            f"CREATE ROLE {ADMIN} LOGIN NOSUPERUSER CREATEROLE "
            f"PASSWORD '{ADMIN_LOGIN.password}'"
        )
        await su.execute(
            f"CREATE ROLE {OWNER} LOGIN NOSUPERUSER NOCREATEROLE "
            f"PASSWORD '{OWNER_LOGIN.password}'"
        )
        await su.execute(f"GRANT CREATE ON DATABASE {DATABASE} TO {OWNER}")
    finally:
        await su.close()
    owner = await _connect(OWNER_LOGIN)
    try:
        for statement in _DDL.split(";\n"):
            if statement.strip():
                await owner.execute(statement)
        await owner.execute(GRANTS_SQL.read_text().replace("customer.", f"{SCHEMA}."))
    finally:
        await owner.close()


async def _teardown() -> None:
    """Drops the schemas and every role of the family, each step on its own:
    a failed step never leaves the CREATEROLE admin or the owner behind. The
    failures are raised together at the end."""
    failures: list[str] = []
    su = await asyncpg.connect(**_superuser())
    try:
        for schema in (SCHEMA, LAKE, OWN):
            try:
                await su.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            except asyncpg.PostgresError as error:
                failures.append(f"schema {schema}: {error}")
        family = [
            r["rolname"]
            for r in await su.fetch(
                "SELECT rolname FROM pg_roles WHERE rolname = $1 "
                "OR starts_with(rolname, $2)",
                GROUP,
                f"{GROUP}_",
            )
        ]
        logins = [r for r in family if r not in (GROUP, ADMIN, OWNER)]
        for role in [*logins, GROUP, OWNER, ADMIN]:
            if role not in family:
                continue
            try:
                await su.execute(
                    "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                    "WHERE usename = $1",
                    role,
                )
                await su.execute(f"DROP OWNED BY {role} CASCADE")
            except asyncpg.PostgresError as error:
                failures.append(f"drop owned by {role}: {error}")
            try:
                await su.execute(f"DROP ROLE IF EXISTS {role}")
            except asyncpg.PostgresError as error:
                failures.append(f"role {role}: {error}")
        left = await su.fetch(
            "SELECT rolname FROM pg_roles WHERE rolname = $1 OR starts_with(rolname, $2)",
            GROUP,
            f"{GROUP}_",
        )
        if left:
            failures.append(f"roles left: {[r['rolname'] for r in left]}")
    finally:
        await su.close()
    if failures:
        raise RuntimeError("teardown: " + "; ".join(failures))


@pytest.fixture(scope="module", autouse=True)
def family() -> Iterator[None]:
    try:
        asyncio.run(_superuser_fetch("SELECT 1"))
    except (OSError, asyncpg.PostgresError) as error:
        if os.getenv("CI"):
            pytest.fail(f"PostgreSQL not reachable: {error}")
        pytest.skip(f"PostgreSQL not reachable: {error}")
    try:
        asyncio.run(_setup())
        # As processes does at start: the admin creates the group, which
        # gives it ADMIN on the group (PostgreSQL 16 and later).
        assert asyncio.run(ensure_job_group(GROUP, admin=ADMIN_LOGIN)) is True
        yield
    finally:
        asyncio.run(_teardown())


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


async def _role(name: str) -> asyncpg.Record | None:
    rows = await _superuser_fetch(
        "SELECT r.rolvaliduntil, r.rolconfig, r.rolcanlogin, a.rolpassword, "
        "pg_has_role(r.oid, $2, 'MEMBER') AS member "
        "FROM pg_roles r JOIN pg_authid a ON a.oid = r.oid WHERE r.rolname = $1",
        name,
        GROUP,
    )
    return rows[0] if rows else None


async def test_creating_the_group_again_changes_nothing() -> None:
    assert await ensure_job_group(GROUP, admin=ADMIN_LOGIN) is False
    (row,) = await _superuser_fetch(
        "SELECT rolcanlogin FROM pg_roles WHERE rolname = $1", GROUP
    )
    assert row["rolcanlogin"] is False


async def test_job_login_expires() -> None:
    now = _now()
    login = await create_job_login(now=now, group=GROUP, admin=ADMIN_LOGIN)
    assert re.fullmatch(rf"{GROUP}_[0-9a-f]{{12}}", login.user)
    assert login.role == GROUP
    assert login.valid_until == now + timedelta(seconds=JOB_LOGIN_LIFETIME_SECONDS)
    row = await _role(login.user)
    assert row is not None
    assert row["rolvaliduntil"] == now + timedelta(seconds=3100)
    assert f"role={GROUP}" in row["rolconfig"]
    assert row["rolcanlogin"] is True
    assert row["member"] is True


async def test_login_password_not_in_statement() -> None:
    """The server stores (and could log) only the SCRAM verifier; the
    plaintext still signs in, as the group."""
    login = await create_job_login(now=_now(), group=GROUP, admin=ADMIN_LOGIN)
    row = await _role(login.user)
    assert row is not None
    assert row["rolpassword"].startswith("SCRAM-SHA-256$4096:")
    assert login.password not in row["rolpassword"]
    con = await _connect(login)
    try:
        assert await con.fetchval("SELECT current_user") == GROUP
        assert await con.fetchval("SELECT session_user") == login.user
    finally:
        await con.close()


async def test_login_cannot_read_secrets() -> None:
    await run_job_grants(
        group=GROUP, login=OWNER_LOGIN, schema=SCHEMA, catalog_schema=LAKE
    )
    login = await create_job_login(now=_now(), group=GROUP, admin=ADMIN_LOGIN)
    con = await _connect(login)
    try:
        assert await con.fetchval(f"SELECT count(*) FROM {SCHEMA}.connection") == 1
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError,
            match="permission denied for table connection",
        ):
            await con.fetch(f"SELECT secret_encrypted FROM {SCHEMA}.connection")
    finally:
        await con.close()


@pytest.mark.parametrize("pooled", [False, True], ids=["direct", "pooler"])
async def test_grants_run_names_the_catalog_schema(pooled: bool) -> None:
    """The catalog schema reaches goat_job_grants() as a session setting in
    the same transaction, also through a transaction pooler."""
    if pooled and not POOLER:
        pytest.skip("set JOB_LOGIN_TEST_POOLER=<host>:<port> of a transaction pooler")
    owner = (
        OWNER_LOGIN if not pooled else _login(OWNER, OWNER_LOGIN.password, pooled=True)
    )
    su = await asyncpg.connect(**_superuser())
    try:
        await su.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {LAKE} FROM {GROUP}")
        await su.execute(f"REVOKE USAGE ON SCHEMA {LAKE} FROM {GROUP}")
        assert not await su.fetchval(
            "SELECT has_table_privilege($1, $2, 'SELECT')",
            GROUP,
            f"{LAKE}.ducklake_table",
        )
        await run_job_grants(
            group=GROUP, login=owner, schema=SCHEMA, catalog_schema=LAKE
        )
        privileges = await su.fetchrow(
            "SELECT has_table_privilege($1, $2, 'SELECT, INSERT') AS writes_tables, "
            "has_table_privilege($1, $3, 'SELECT') AS reads_metadata, "
            "has_table_privilege($1, $3, 'INSERT') AS inserts_metadata, "
            "has_table_privilege($1, $3, 'UPDATE') AS updates_metadata, "
            "has_table_privilege($1, $3, 'DELETE') AS deletes_metadata",
            GROUP,
            f"{LAKE}.ducklake_table",
            f"{LAKE}.ducklake_metadata",
        )
        assert dict(privileges) == {
            "writes_tables": True,
            "reads_metadata": True,
            # A table's row group size only, held to that by a guard trigger.
            "inserts_metadata": True,
            "updates_metadata": True,
            "deletes_metadata": False,
        }
    finally:
        await su.close()


async def test_drop_expired() -> None:
    now = _now()
    expired = await create_job_login(
        now=now - timedelta(hours=2), group=GROUP, admin=ADMIN_LOGIN
    )
    valid = await create_job_login(now=now, group=GROUP, admin=ADMIN_LOGIN)
    assert await drop_expired_job_logins(now=now, group=GROUP, admin=ADMIN_LOGIN) >= 1
    assert await _role(expired.user) is None
    assert await _role(valid.user) is not None


async def test_drop_one_login_now() -> None:
    """The login of a job that was never submitted goes at once, not when it
    expires; a second drop finds it gone."""
    login = await create_job_login(now=_now(), group=GROUP, admin=ADMIN_LOGIN)
    assert await drop_job_login(login.user, group=GROUP, admin=ADMIN_LOGIN) is True
    assert await _role(login.user) is None
    assert await drop_job_login(login.user, group=GROUP, admin=ADMIN_LOGIN) is False


async def test_a_blocked_drop_leaves_the_admin_no_membership() -> None:
    """A drop that fails (here a privilege another role granted the login
    directly, which the admin cannot revoke) rolls back the admin's grant of
    the login: the admin never stays a member of it, and so of the group.
    The login stays NOLOGIN and is left for the next run."""
    now = _now()
    login = await create_job_login(now=now, group=GROUP, admin=ADMIN_LOGIN)
    su = await asyncpg.connect(**_superuser())
    try:
        await su.execute(f"CREATE SCHEMA IF NOT EXISTS {OWN}")
        await su.execute(f"GRANT USAGE ON SCHEMA {OWN} TO {login.user}")
        later = now + timedelta(seconds=JOB_LOGIN_LIFETIME_SECONDS + 1)
        await drop_expired_job_logins(now=later, group=GROUP, admin=ADMIN_LOGIN)
        row = await _role(login.user)
        assert row is not None, "the drop was expected to fail"
        assert row["rolcanlogin"] is False
        # The admin keeps only the ADMIN-only row PostgreSQL 16 records when
        # it creates a role (no inherit, no set), never the drop's grant.
        assert (
            await su.fetchval(
                "SELECT count(*) FROM pg_auth_members m "
                "JOIN pg_roles r ON r.oid = m.roleid AND r.rolname = $1 "
                "JOIN pg_roles a ON a.oid = m.member AND a.rolname = $2 "
                "WHERE m.inherit_option OR m.set_option",
                login.user,
                ADMIN,
            )
            == 0
        )
        assert not await su.fetchval(
            "SELECT pg_has_role($1, $2, 'USAGE')", ADMIN, login.user
        )
        assert not await su.fetchval(
            "SELECT pg_has_role($1, $2, 'USAGE')", ADMIN, GROUP
        )
    finally:
        await su.execute(f"REVOKE ALL ON SCHEMA {OWN} FROM {login.user}")
        await su.execute(f"DROP ROLE IF EXISTS {login.user}")
        await su.close()


async def test_a_login_already_gone_is_skipped() -> None:
    """A concurrent sweep dropped it first: no error, not counted."""
    con = await _connect(ADMIN_LOGIN)
    try:
        assert await _drop_login(con, f"{GROUP}_0123456789ab", GROUP) is False
    finally:
        await con.close()


async def test_the_admin_holds_the_group_it_created() -> None:
    assert await admin_holds_group(GROUP, admin=ADMIN_LOGIN) is True
    foreign = f"{GROUP}_su"
    await _superuser_fetch(f"CREATE ROLE {foreign} NOLOGIN")
    try:
        assert await admin_holds_group(foreign, admin=ADMIN_LOGIN) is False
    finally:
        await _superuser_fetch(f"DROP ROLE IF EXISTS {foreign}")


async def test_drop_ends_open_sessions() -> None:
    """VALID UNTIL stops new connections only: housekeeping ends the
    sessions a job still holds before it drops the login."""
    now = _now()
    login = await create_job_login(now=now, group=GROUP, admin=ADMIN_LOGIN)
    con = await _connect(login)
    try:
        assert await con.fetchval("SELECT 1") == 1
        later = now + timedelta(seconds=JOB_LOGIN_LIFETIME_SECONDS + 1)
        assert (
            await drop_expired_job_logins(now=later, group=GROUP, admin=ADMIN_LOGIN)
            >= 1
        )
        assert await _role(login.user) is None
        assert (
            await _superuser_fetch(
                "SELECT pid FROM pg_stat_activity WHERE usename = $1", login.user
            )
            == []
        )
        with pytest.raises((asyncpg.PostgresError, asyncpg.InterfaceError, OSError)):
            await con.fetchval("SELECT 1")
    finally:
        con.terminate()


async def test_drop_takes_what_the_login_owns() -> None:
    """A login that owns something is still dropped: what it owns goes to
    the group. It can own something only where the group may create (a
    mistaken grant; goat_job_grants() fails on one), acting as itself."""
    now = _now()
    login = await create_job_login(now=now, group=GROUP, admin=ADMIN_LOGIN)
    su = await asyncpg.connect(**_superuser())
    try:
        await su.execute(f"CREATE SCHEMA IF NOT EXISTS {OWN}")
        await su.execute(f"GRANT USAGE, CREATE ON SCHEMA {OWN} TO {GROUP}")
        con = await _connect(login)
        try:
            await con.execute("SET ROLE NONE")
            await con.execute(f"CREATE TABLE {OWN}.self_made (x int)")
        finally:
            await con.close()
        (row,) = await su.fetch(
            "SELECT tableowner FROM pg_tables "
            "WHERE schemaname = $1 AND tablename = 'self_made'",
            OWN,
        )
        assert row["tableowner"] == login.user
    finally:
        await su.execute(f"REVOKE CREATE ON SCHEMA {OWN} FROM {GROUP}")
        await su.close()
    later = now + timedelta(seconds=JOB_LOGIN_LIFETIME_SECONDS + 1)
    assert await drop_expired_job_logins(now=later, group=GROUP, admin=ADMIN_LOGIN) >= 1
    assert await _role(login.user) is None
    (row,) = await _superuser_fetch(
        "SELECT tableowner FROM pg_tables WHERE schemaname = $1 AND tablename = 'self_made'",
        OWN,
    )
    assert row["tableowner"] == GROUP


async def test_drop_leaves_other_groups_alone() -> None:
    """Only the named group's logins, by membership and name: never the
    admin, the owner, or a login of another group."""
    now = _now()
    login = await create_job_login(now=now, group=GROUP, admin=ADMIN_LOGIN)
    far_future = now + timedelta(days=3650)
    other_group = f"{GROUP}_other"
    try:
        assert await ensure_job_group(other_group, admin=ADMIN_LOGIN) is True
        assert (
            await drop_expired_job_logins(
                now=far_future, group=other_group, admin=ADMIN_LOGIN
            )
            == 0
        )
        assert await _role(login.user) is not None
        for role in (ADMIN, OWNER, GROUP):
            assert await _superuser_fetch(
                "SELECT 1 FROM pg_roles WHERE rolname = $1", role
            )
    finally:
        await _superuser_fetch(f"DROP ROLE IF EXISTS {other_group}")


async def test_refuses_a_group_name_it_cannot_quote_safely() -> None:
    with pytest.raises(ValueError):
        await create_job_login(now=_now(), group='goat_job"; DROP', admin=ADMIN_LOGIN)
    with pytest.raises(ValueError):
        await drop_expired_job_logins(now=_now(), group="Goat-Job", admin=ADMIN_LOGIN)
    with pytest.raises(ValueError, match="time zone"):
        await drop_expired_job_logins(
            now=datetime.now(), group=GROUP, admin=ADMIN_LOGIN
        )


async def test_expired_login_cannot_connect() -> None:
    login = await create_job_login(
        now=_now() - timedelta(hours=2), group=GROUP, admin=ADMIN_LOGIN
    )
    with pytest.raises(asyncpg.InvalidPasswordError):
        await _connect(login)


@pytest.mark.skipif(
    not POOLER, reason="set JOB_LOGIN_TEST_POOLER=<host>:<port> of a transaction pooler"
)
async def test_expired_login_refused_on_a_new_pooled_connection() -> None:
    """A login that signed in through the pooler while valid (so the pooler
    holds a server connection for it) gets no new pooled connection once
    expired: the pooler's auth_query, not only the server, refuses it."""
    host, port = POOLER.rsplit(":", 1)
    lifetime = 4
    now = datetime.now(timezone.utc)
    login = await create_job_login(
        now=now + timedelta(seconds=lifetime - JOB_LOGIN_LIFETIME_SECONDS),
        group=GROUP,
        admin=ADMIN_LOGIN,
    )
    con = await _connect(login, host=host, port=int(port))
    try:
        assert await con.fetchval("SELECT current_user") == GROUP
    finally:
        await con.close()
    await asyncio.sleep(lifetime + 1.5)
    with pytest.raises(
        (asyncpg.InvalidPasswordError, asyncpg.ProtocolViolationError),
        match="authentication failed",
    ):
        await _connect(login, host=host, port=int(port))
