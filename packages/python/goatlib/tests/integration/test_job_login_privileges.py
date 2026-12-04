"""What a tools job's own database login can and cannot do.

Each tools job gets a login of its own: a member of the group role
``goat_job``, created by processes as ``goat_job_admin`` with ``VALID UNTIL``
the job's limit and ``ALTER ROLE ... SET role = 'goat_job'``, dropped once
expired. ``GOAT_JOB_GRANTS`` below is the privilege list
``customer.goat_job_grants()`` grants that group; ``GOAT_JOB_ADMIN_GRANTS``
is what only the role admin can grant. Both run here exactly as the
deployment runs them: the first as the schema's owner (no superuser), the
second as the role admin (CREATEROLE, no superuser).

Pinned against a real PostgreSQL and a real DuckLake catalog: the login cannot
read ``connection.secret_encrypted``, the grant table or the assistant's
schema; it reads the other connection columns, writes layers and the DuckLake
catalog; what it creates belongs to the group, which the owner can read and
drop; tables the owner's DuckLake writes created stay writable for it; the
admin can drop it; an expired login cannot connect.

Roles are cluster-wide, so the test never creates ``goat_job`` or
``goat_job_admin``. It creates throwaway roles of one family and drops them
all: ``goat_job_test_<pid>`` (the group), ``goat_job_test_<pid>_<hex>``
(logins), ``goat_job_test_<pid>_admin`` (stands for goat_job_admin) and
``goat_job_test_<pid>_owner`` (stands for the app's database user, which owns
the schemas in production).

Runs in the ``goat_unittest`` database only, with the repository's ``.env``
in the environment (a superuser in POSTGRES_USER creates the throwaway roles):
    uv run --no-sync pytest tests/integration/test_job_login_privileges.py -m integration -v
Set JOB_LOGIN_TEST_POOLER=<host>:<port> to also connect through a PgBouncer
in transaction mode in front of the same server.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import asyncpg
import pytest
from goatlib.storage import BaseDuckLakeManager

pytestmark = pytest.mark.integration

DATABASE = "goat_unittest"
PID = os.getpid()
GROUP = f"goat_job_test_{PID}"
ADMIN = f"goat_job_test_{PID}_admin"
OWNER = f"goat_job_test_{PID}_owner"
SCHEMA = f"goat_job_test_{PID}_customer"
LAKE = f"goat_job_test_{PID}_lake"
ASSISTANT = f"goat_job_test_{PID}_assistant"

# Columns of customer.connection a job may read and write: every column but
# secret_encrypted (taken from the table, not listed, in goat_job_grants()).
CONNECTION_COLUMNS = (
    "id",
    "name",
    "kind",
    "url",
    "config",
    "auth_kind",
    "secret_hint",
    "status",
    "user_id",
    "updated_at",
)

# Granted to the group by the schema owner (customer.goat_job_grants(), run at
# migration and at every processes start). {schema} is the app schema
# (customer), {lake} DuckLake's catalog schema (ducklake), {group} goat_job,
# {connection_columns} every connection column but secret_encrypted.
GOAT_JOB_GRANTS: list[str] = [
    # App schema: every table and sequence, then the secret column and the
    # grant table taken back. Tables a later migration adds get theirs when
    # goat_job_grants() runs again (no default privileges here, so a new
    # table holding secrets is never granted by accident).
    "GRANT USAGE ON SCHEMA {schema} TO {group}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {group}",
    "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {schema} TO {group}",
    "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {schema} TO {group}",
    "REVOKE ALL ON {schema}.connection_job_grant FROM {group}",
    "REVOKE ALL ON {schema}.connection FROM {group}",
    "GRANT SELECT ({connection_columns}), INSERT ({connection_columns}), "
    "UPDATE ({connection_columns}) ON {schema}.connection TO {group}",
    # DuckLake's catalog: its metadata tables, and the tables DuckLake creates
    # while writing (inlined data and deletes), whoever creates them.
    "GRANT USAGE, CREATE ON SCHEMA {lake} TO {group}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {lake} TO {group}",
    "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {lake} TO {group}",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA {lake} "
    "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {group}",
]

# Granted by the role admin, which alone holds ADMIN on the group: the owner
# becomes a member, so it reads, writes and drops what jobs created.
GOAT_JOB_ADMIN_GRANTS: list[str] = [
    "GRANT {group} TO {owner}",
]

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
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE {SCHEMA}.connection_job_grant (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    connection_id uuid,
    job_id text,
    ciphertext bytea NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE TABLE {SCHEMA}.layer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    user_id uuid,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE {SCHEMA}.layer_project (
    id serial PRIMARY KEY,
    layer_id uuid REFERENCES {SCHEMA}.layer (id) ON DELETE CASCADE,
    name text
);
CREATE FUNCTION {SCHEMA}.layer_count() RETURNS bigint
    LANGUAGE sql STABLE AS 'SELECT count(*) FROM {SCHEMA}.layer';
INSERT INTO {SCHEMA}.connection (name, kind, url, auth_kind, secret_encrypted)
    VALUES ('Signed in', 'wfs', 'https://geo.example.org/wfs', 'basic', 'sealed');
INSERT INTO {SCHEMA}.connection_job_grant (job_id, ciphertext, expires_at)
    VALUES ('job', '\\x00', now() + interval '1 hour');
CREATE SCHEMA {ASSISTANT};
CREATE TABLE {ASSISTANT}.message (id int PRIMARY KEY, text text);
INSERT INTO {ASSISTANT}.message VALUES (1, 'hello');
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


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def scram_verifier(password: str, iterations: int = 4096) -> str:
    """The SCRAM-SHA-256 verifier PostgreSQL stores for `password` (RFC 5802,
    RFC 7677), so CREATE ROLE never carries the password itself."""
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", "sha256").digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", "sha256").digest()

    def b64(raw: bytes) -> str:
        return base64.b64encode(raw).decode()

    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


@dataclass(frozen=True)
class Login:
    user: str
    password: str

    def connect_args(self, **server: Any) -> dict[str, Any]:
        return {**_server(), **server, "user": self.user, "password": self.password}

    def uri(self) -> str:
        s = _server()
        return (
            f"postgresql://{self.user}:{quote(self.password, safe='')}@"
            f"{s['host']}:{s['port']}/{DATABASE}"
        )


@dataclass(frozen=True)
class Roles:
    owner: Login
    admin: Login


async def _create_login(admin: Login, *, valid_until: datetime) -> Login:
    """A job login as processes creates it: as the role admin, member of the
    group, password sent as a SCRAM verifier, the group set as its role."""
    login = Login(f"{GROUP}_{secrets.token_hex(6)}", secrets.token_urlsafe(32))
    con = await asyncpg.connect(**admin.connect_args())
    try:
        await con.execute(
            f"CREATE ROLE {login.user} LOGIN PASSWORD "
            f"'{scram_verifier(login.password)}' "
            f"VALID UNTIL '{valid_until.isoformat()}' IN ROLE {GROUP}"
        )
        await con.execute(f"ALTER ROLE {login.user} SET role = '{GROUP}'")
    finally:
        await con.close()
    return login


def create_login(roles: Roles, *, hours: float = 2) -> Login:
    until = datetime.now(timezone.utc) + timedelta(hours=hours)
    return _run(_create_login(roles.admin, valid_until=until))


async def _fetch(login: Login, sql: str, **server: Any) -> list[asyncpg.Record]:
    con = await asyncpg.connect(**login.connect_args(**server))
    try:
        return await con.fetch(sql)
    finally:
        await con.close()


def fetch(login: Login, sql: str, **server: Any) -> list[asyncpg.Record]:
    return _run(_fetch(login, sql, **server))


async def _execute_all(login: Login, statements: list[str]) -> None:
    con = await asyncpg.connect(**login.connect_args())
    try:
        for statement in statements:
            await con.execute(statement)
    finally:
        await con.close()


def _formatted(statements: list[str]) -> list[str]:
    return [
        s.format(
            schema=SCHEMA,
            lake=LAKE,
            group=GROUP,
            owner=OWNER,
            connection_columns=", ".join(CONNECTION_COLUMNS),
        )
        for s in statements
    ]


class LakeSettings:
    """The settings BaseDuckLakeManager.init reads, for one login."""

    def __init__(self, login: Login, data_dir: Path) -> None:
        self.POSTGRES_DATABASE_URI = login.uri()
        self.DUCKLAKE_CATALOG_SCHEMA = LAKE
        self.DUCKLAKE_DATA_DIR = str(data_dir)
        self.DUCKLAKE_S3_ENDPOINT = None
        self.DUCKLAKE_S3_BUCKET = None
        self.DUCKLAKE_S3_ACCESS_KEY = None
        self.DUCKLAKE_S3_SECRET_KEY = None
        self.DATA_DIR = str(data_dir)
        self.DUCKDB_MEMORY_LIMIT = None
        self.DUCKDB_THREADS = None


class Lake:
    """A read-write DuckLake attach on the scratch catalog as one login."""

    def __init__(self, login: Login, data_dir: Path) -> None:
        self.manager = BaseDuckLakeManager(read_only=False)
        self.manager.init(LakeSettings(login, data_dir))

    def __enter__(self) -> BaseDuckLakeManager:
        return self.manager

    def __exit__(self, *_: object) -> None:
        self.manager.close()


async def _setup(roles: Roles) -> None:
    su = await asyncpg.connect(**_superuser())
    try:
        await su.execute(
            f"CREATE ROLE {OWNER} LOGIN NOSUPERUSER NOCREATEROLE "
            f"PASSWORD '{scram_verifier(roles.owner.password)}'"
        )
        await su.execute(f"GRANT CREATE ON DATABASE {DATABASE} TO {OWNER}")
        await su.execute(
            f"CREATE ROLE {ADMIN} LOGIN NOSUPERUSER CREATEROLE "
            f"PASSWORD '{scram_verifier(roles.admin.password)}'"
        )
    finally:
        await su.close()
    # processes creates the group with the role admin (Task 7), which makes
    # the admin hold ADMIN on it (PostgreSQL 16 and later).
    await _execute_all(roles.admin, [f"CREATE ROLE {GROUP} NOLOGIN"])
    await _execute_all(roles.owner, [s for s in _DDL.split(";\n") if s.strip()])


async def _teardown() -> None:
    su = await asyncpg.connect(**_superuser())
    try:
        for schema in (SCHEMA, LAKE, ASSISTANT):
            await su.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        logins = [
            r["rolname"]
            for r in await su.fetch(
                "SELECT rolname FROM pg_roles WHERE starts_with(rolname, $1)",
                f"{GROUP}_",
            )
            if r["rolname"] not in (ADMIN, OWNER)
        ]
        for role in [*logins, GROUP, ADMIN, OWNER]:
            if await su.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
                await su.execute(f"DROP OWNED BY {role} CASCADE")
                await su.execute(f"DROP ROLE {role}")
    finally:
        await su.close()


@pytest.fixture(scope="module")
def lake_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """DuckLake's data path, shared by every attach on the scratch catalog."""
    return tmp_path_factory.mktemp("lake")


@pytest.fixture(scope="module")
def roles(lake_path: Path) -> Iterator[Roles]:
    try:
        _run(_fetch_superuser("SELECT 1"))
    except (OSError, asyncpg.PostgresError) as error:
        if os.getenv("CI"):
            pytest.fail(f"PostgreSQL not reachable: {error}")
        pytest.skip(f"PostgreSQL not reachable: {error}")
    roles = Roles(
        owner=Login(OWNER, secrets.token_urlsafe(24)),
        admin=Login(ADMIN, secrets.token_urlsafe(24)),
    )
    try:
        _run(_setup(roles))
        # The owner creates DuckLake's catalog, as the bootstrap does.
        with Lake(roles.owner, lake_path):
            pass
        _run(_execute_all(roles.owner, _formatted(GOAT_JOB_GRANTS)))
        _run(_execute_all(roles.admin, _formatted(GOAT_JOB_ADMIN_GRANTS)))
        yield roles
    finally:
        _run(_teardown())


async def _fetch_superuser(sql: str, *args: Any) -> list[asyncpg.Record]:
    con = await asyncpg.connect(**_superuser())
    try:
        return await con.fetch(sql, *args)
    finally:
        await con.close()


def lake_tables(owner: str | None = None) -> dict[str, str]:
    """DuckLake's catalog tables in the scratch catalog, name -> owner."""
    rows = _run(
        _fetch_superuser(
            "SELECT tablename, tableowner FROM pg_tables WHERE schemaname = $1",
            LAKE,
        )
    )
    return {
        r["tablename"]: r["tableowner"]
        for r in rows
        if owner is None or r["tableowner"] == owner
    }


def test_login_acts_as_the_group_without_startup_options(roles: Roles) -> None:
    """ALTER ROLE ... SET role holds where a pooler drops `options`."""
    login = create_login(roles)
    row = fetch(login, "SELECT current_user, session_user")[0]
    assert (row["current_user"], row["session_user"]) == (GROUP, login.user)


def test_login_acts_as_the_group_with_role_in_server_settings(roles: Roles) -> None:
    """The startup parameter `role` (asyncpg server_settings) on a direct
    connection; through a pooler that drops it the ALTER ROLE default holds."""
    login = create_login(roles)
    row = fetch(login, "SELECT current_user", server_settings={"role": GROUP})[0]
    assert row["current_user"] == GROUP


# A refusal on a table or column (the grant set reaches the schema but not
# this object), as opposed to "permission denied for schema", which a missing
# USAGE would raise for every object alike.
DENIED_CONNECTION = "permission denied for table connection$"
DENIED_GRANT_TABLE = "permission denied for table connection_job_grant$"


def test_login_cannot_read_the_secret_column(roles: Roles) -> None:
    """Column-level: the same login reads the other columns of the same row."""
    login = create_login(roles)
    rows = fetch(login, f"SELECT id, kind, url, auth_kind FROM {SCHEMA}.connection")
    assert [r["auth_kind"] for r in rows] == ["basic"]
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED_CONNECTION):
        fetch(login, f"SELECT secret_encrypted FROM {SCHEMA}.connection")
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED_CONNECTION):
        fetch(login, f"SELECT * FROM {SCHEMA}.connection")


def test_login_cannot_read_the_grant_table(roles: Roles) -> None:
    """Table-level: the same login reads another table of the same schema."""
    login = create_login(roles)
    fetch(login, f"SELECT count(*) FROM {SCHEMA}.layer")
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED_GRANT_TABLE):
        fetch(login, f"SELECT * FROM {SCHEMA}.connection_job_grant")
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED_GRANT_TABLE):
        fetch(login, f"DELETE FROM {SCHEMA}.connection_job_grant RETURNING ciphertext")


def test_login_cannot_read_the_assistant_schema(roles: Roles) -> None:
    """Schema-level by design (nothing is granted there), while the same login
    reads the app schema."""
    login = create_login(roles)
    fetch(login, f"SELECT count(*) FROM {SCHEMA}.layer")
    with pytest.raises(
        asyncpg.InsufficientPrivilegeError,
        match=f"permission denied for schema {ASSISTANT}$",
    ):
        fetch(login, f"SELECT * FROM {ASSISTANT}.message")


def test_login_reads_and_updates_the_other_connection_columns(roles: Roles) -> None:
    login = create_login(roles)
    rows = fetch(login, f"SELECT id, kind, url FROM {SCHEMA}.connection")
    assert [r["kind"] for r in rows] == ["wfs"]
    fetch(login, f"UPDATE {SCHEMA}.connection SET status = 'ok' WHERE kind = 'wfs'")
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED_CONNECTION):
        fetch(login, f"UPDATE {SCHEMA}.connection SET secret_encrypted = 'x'")


def test_login_writes_layers(roles: Roles) -> None:
    login = create_login(roles)
    fetch(
        login,
        f"WITH l AS (INSERT INTO {SCHEMA}.layer (name) VALUES ('Job layer') "
        f"RETURNING id) INSERT INTO {SCHEMA}.layer_project (layer_id, name) "
        f"SELECT id, 'In project' FROM l",
    )
    assert fetch(login, f"SELECT {SCHEMA}.layer_count()")[0][0] >= 1
    fetch(login, f"DELETE FROM {SCHEMA}.layer WHERE name = 'Job layer'")


def test_login_writes_ducklake(roles: Roles, lake_path: Path) -> None:
    """Creating, filling and deleting from a lake table updates the catalog's
    metadata tables; a table DuckLake creates for the job (inlined deletes)
    belongs to the group."""
    login = create_login(roles)
    before = set(lake_tables())
    with Lake(login, lake_path) as lake:
        lake.execute("CREATE TABLE lake.main.job_t AS SELECT range AS x FROM range(50)")
        lake.execute("DELETE FROM lake.main.job_t WHERE x < 3")
        assert lake.execute_one("SELECT count(*) FROM lake.main.job_t") == (47,)
    created = {t: owner for t, owner in lake_tables().items() if t not in before}
    assert created, "DuckLake created no catalog table for the job's delete"
    assert all(t.startswith("ducklake_inlined_") for t in created)
    assert set(created.values()) == {GROUP}


def test_table_the_login_creates_belongs_to_the_group(roles: Roles) -> None:
    login = create_login(roles)
    fetch(login, f"CREATE TABLE {LAKE}.job_made (x int)")
    assert lake_tables()["job_made"] == GROUP


def test_owner_reads_and_drops_what_jobs_made(roles: Roles, lake_path: Path) -> None:
    """geoapi, core and the maintenance tasks run as the owner: they read what
    a job wrote and drop it (a layer delete, expired snapshots)."""
    login = create_login(roles)
    with Lake(login, lake_path) as lake:
        lake.execute(
            "CREATE TABLE lake.main.job_drop AS SELECT range AS x FROM range(20)"
        )
        lake.execute("DELETE FROM lake.main.job_drop WHERE x < 2")
    group_tables = lake_tables(GROUP)
    assert group_tables
    with Lake(roles.owner, lake_path) as lake:
        assert lake.execute_one("SELECT count(*) FROM lake.main.job_drop") == (18,)
        lake.execute("DELETE FROM lake.main.job_drop WHERE x < 5")
        lake.execute("DROP TABLE lake.main.job_drop")
    for table in group_tables:
        fetch(roles.owner, f"SELECT count(*) FROM {LAKE}.{table}")
    fetch(roles.owner, f"DROP TABLE {LAKE}.{next(iter(group_tables))}")


def test_login_writes_and_drops_what_the_owner_made(
    roles: Roles, lake_path: Path
) -> None:
    """A layer the app wrote stays writable for a job, and a job can drop it.

    The pin is the job's delete landing in the inlined-delete table the
    owner's earlier delete created (owned by the owner, reachable for the job
    only through the default privileges in GOAT_JOB_GRANTS). DuckLake's DROP
    TABLE itself only writes catalog metadata rows."""
    before = set(lake_tables())
    with Lake(roles.owner, lake_path) as lake:
        lake.execute("CREATE TABLE lake.main.app_t AS SELECT range AS x FROM range(30)")
        lake.execute("DELETE FROM lake.main.app_t WHERE x < 2")
    owner_made = {t: owner for t, owner in lake_tables().items() if t not in before}
    assert owner_made and set(owner_made.values()) == {OWNER}
    (inlined,) = [t for t in owner_made if t.startswith("ducklake_inlined_delete_")]
    rows_before = fetch(roles.owner, f"SELECT count(*) FROM {LAKE}.{inlined}")[0][0]
    login = create_login(roles)
    with Lake(login, lake_path) as lake:
        lake.execute("DELETE FROM lake.main.app_t WHERE x < 4")
        assert lake.execute_one("SELECT count(*) FROM lake.main.app_t") == (26,)
    assert set(lake_tables()) == before | set(owner_made)
    rows_after = fetch(roles.owner, f"SELECT count(*) FROM {LAKE}.{inlined}")[0][0]
    assert rows_after > rows_before
    with Lake(login, lake_path) as lake:
        lake.execute("DROP TABLE lake.main.app_t")


def test_admin_drops_a_login_that_owns_something(roles: Roles) -> None:
    """A job can SET ROLE NONE and create an object as its login, which blocks a
    plain DROP ROLE. The admin holds only ADMIN on the login (PostgreSQL 16+
    without createrole_self_grant), not its privileges, so it first takes
    them (GRANT login TO admin), then hands the objects to the group."""
    login = create_login(roles)
    _run(
        _execute_all(login, ["SET ROLE NONE", f"CREATE TABLE {LAKE}.self_made (x int)"])
    )
    assert lake_tables()["self_made"] == login.user
    with pytest.raises(asyncpg.DependentObjectsStillExistError):
        _run(_execute_all(roles.admin, [f"DROP ROLE {login.user}"]))
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _run(_execute_all(roles.admin, [f"REASSIGN OWNED BY {login.user} TO {GROUP}"]))
    _run(
        _execute_all(
            roles.admin,
            [
                f"GRANT {login.user} TO {ADMIN}",
                f"REASSIGN OWNED BY {login.user} TO {GROUP}",
                f"DROP OWNED BY {login.user}",
                f"DROP ROLE {login.user}",
            ],
        )
    )
    gone = _run(
        _fetch_superuser("SELECT 1 FROM pg_roles WHERE rolname = $1", login.user)
    )
    assert gone == []
    assert lake_tables()["self_made"] == GROUP


def test_admin_drops_a_login_with_plain_drop_role(roles: Roles) -> None:
    """With the group as its role the login owns nothing: DROP ROLE alone."""
    login = create_login(roles)
    fetch(login, f"CREATE TABLE {LAKE}.plain_made (x int)")
    _run(_execute_all(roles.admin, [f"DROP ROLE {login.user}"]))


def test_expired_login_cannot_connect(roles: Roles) -> None:
    login = create_login(roles, hours=-1)
    with pytest.raises(asyncpg.InvalidPasswordError):
        fetch(login, "SELECT 1")


@pytest.mark.skipif(
    not os.getenv("JOB_LOGIN_TEST_POOLER"),
    reason="set JOB_LOGIN_TEST_POOLER=<host>:<port> of a transaction pooler",
)
def test_login_through_the_transaction_pooler(roles: Roles) -> None:
    host, port = os.environ["JOB_LOGIN_TEST_POOLER"].rsplit(":", 1)
    login = create_login(roles)

    async def through_pooler() -> list[Any]:
        con = await asyncpg.connect(
            **login.connect_args(host=host, port=int(port)), statement_cache_size=0
        )
        try:
            found = []
            for _ in range(3):
                async with con.transaction():
                    found.append(await con.fetchval("SELECT current_user"))
            with pytest.raises(
                asyncpg.InsufficientPrivilegeError, match=DENIED_CONNECTION
            ):
                await con.fetch(f"SELECT secret_encrypted FROM {SCHEMA}.connection")
            return found
        finally:
            await con.close()

    assert _run(through_pooler()) == [GROUP, GROUP, GROUP]
