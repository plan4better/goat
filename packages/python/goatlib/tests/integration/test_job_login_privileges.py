"""What a tools job's own database login can and cannot do.

Each tools job gets a login of its own: a member of the group role
``goat_job``, created by processes as ``goat_job_admin`` with ``VALID UNTIL``
the job's limit and ``ALTER ROLE ... SET role = 'goat_job'``, dropped once
expired. The grants hold against a subverted job, one that runs code of its
own choosing with its login (spec 18.5).

This file is a model of ``customer.goat_job_grants()``, not the function
itself: the function needs core's whole schema, this file a real DuckLake
catalog, so ``GOAT_JOB_GRANTS`` below restates the function's rules on a small
schema (connection, the grant table, layer, layer_project) and DuckLake's
catalog. Core's ``tests/authz/test_goat_job_grants.py`` pins the function's
full table and column list; a change to the rules changes both files.

Pinned against a real PostgreSQL and a real DuckLake catalog: the login cannot
read ``connection.secret_encrypted``, the grant table or the assistant's
schema; it updates only the status columns of a connection and inserts no
child; it writes layers and DuckLake data; it creates nothing and owns
nothing, in the lake or anywhere else, so no trigger, policy, default or
function of a job ever runs when the owner writes or reads; its DuckLake
attach turns data inlining off (``DATA_INLINING_ROW_LIMIT 0``, which the job
side of goatlib's attach has to add), and a catalog that stores its own
inlining limit makes job writes fail; the owner, not a member of the group,
reads, writes and drops what jobs wrote; the admin drops a login with a plain
DROP ROLE; an expired login cannot connect.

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
import duckdb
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

# The job's DuckLake attach option: no inlined data or deletes, so its writes
# never create a catalog table (it may not create any).
JOB_ATTACH_OPTION = "DATA_INLINING_ROW_LIMIT 0"

# Columns of connection a job reads: every column but secret_encrypted (taken
# from the table, not listed, in goat_job_grants()).
CONNECTION_READ = (
    "id",
    "name",
    "kind",
    "url",
    "config",
    "delivery",
    "auth_kind",
    "secret_hint",
    "status",
    "status_detail",
    "reached_at",
    "user_id",
    "parent_id",
    "updated_at",
)
# What a project import inserts: its own entries, no parent, no sign-in.
CONNECTION_INSERT = (
    "id",
    "name",
    "kind",
    "url",
    "config",
    "delivery",
    "auth_kind",
    "status",
    "user_id",
    "updated_at",
)
# What a refresh's outcome updates; never url, owner, parent or sign-in kind.
CONNECTION_UPDATE = ("status", "status_detail", "reached_at")

# Granted to the group by the schema owner (customer.goat_job_grants(), run at
# migration and at every processes start). {schema} is the app schema
# (customer), {lake} DuckLake's catalog schema (ducklake), {group} goat_job.
# No CREATE anywhere, no TRIGGER, no TRUNCATE, no setval, nothing granted to
# PUBLIC; the owner is not a member of the group (it has nothing to take
# over: jobs own nothing).
GOAT_JOB_GRANTS: list[str] = [
    "GRANT USAGE ON SCHEMA {schema} TO {group}",
    # The measured write set, to the column where a table carries ownership,
    # placement or sign-in state; each written table is also read.
    "GRANT SELECT, INSERT, DELETE ON {schema}.layer TO {group}",
    "GRANT UPDATE (name, updated_at) ON {schema}.layer TO {group}",
    "GRANT SELECT, INSERT ON {schema}.layer_project TO {group}",
    "GRANT UPDATE (name) ON {schema}.layer_project TO {group}",
    "GRANT SELECT ({connection_read}) ON {schema}.connection TO {group}",
    "GRANT INSERT ({connection_insert}) ON {schema}.connection TO {group}",
    "GRANT UPDATE ({connection_update}) ON {schema}.connection TO {group}",
    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {group}",
    "GRANT EXECUTE ON FUNCTION {schema}.layer_count() TO {group}",
    # DuckLake's catalog: its tables, read and written, except the stored
    # options; and the inlined tables the owner's writes create later.
    "GRANT USAGE ON SCHEMA {lake} TO {group}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {lake} TO {group}",
    "REVOKE INSERT, UPDATE, DELETE ON {lake}.ducklake_metadata FROM {group}",
    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {lake} TO {group}",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA {lake} "
    "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {group}",
]

_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    delivery text NOT NULL DEFAULT 'server',
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    secret_hint jsonb,
    status text NOT NULL DEFAULT 'unknown',
    status_detail text,
    reached_at timestamptz,
    user_id uuid,
    parent_id uuid REFERENCES {SCHEMA}.connection (id),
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
            connection_read=", ".join(CONNECTION_READ),
            connection_insert=", ".join(CONNECTION_INSERT),
            connection_update=", ".join(CONNECTION_UPDATE),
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


class _WithJobOption:
    """A DuckDB connection whose DuckLake ATTACH gains the job's option; every
    other call passes through."""

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self._con = con

    def execute(self, sql: str, *args: Any) -> Any:
        if sql.startswith("ATTACH 'ducklake:") and sql.endswith(")"):
            sql = f"{sql[:-1]}, {JOB_ATTACH_OPTION})"
        return self._con.execute(sql, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._con, name)


class JobDuckLakeManager(BaseDuckLakeManager):
    """goatlib's manager with the job's attach option: what the job side of
    the attach has to do once jobs log in as goat_job members."""

    def _attach_ducklake(self, con: Any, snapshot_version: int | None = None) -> None:
        super()._attach_ducklake(_WithJobOption(con), snapshot_version)


class Lake:
    """A read-write DuckLake attach on the scratch catalog as one login; a
    job's (the default for a login other than the owner) turns inlining off."""

    def __init__(
        self, login: Login, data_dir: Path, *, job: bool | None = None
    ) -> None:
        job = login.user != OWNER if job is None else job
        manager_class = JobDuckLakeManager if job else BaseDuckLakeManager
        self.manager = manager_class(read_only=False)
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
    """Drops the schemas and every role of the family, each step on its own:
    a failed step never leaves the CREATEROLE admin or the owner behind. The
    failures are raised together at the end."""
    failures: list[str] = []
    su = await asyncpg.connect(**_superuser())
    try:
        for schema in (SCHEMA, LAKE, ASSISTANT):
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


def owned_by_the_family() -> int:
    """Relations, functions, schemas and types the group or any of its logins
    own, in this database: none, whatever ran before."""
    return _run(
        _fetch_superuser(
            """
            WITH family AS (
                SELECT oid FROM pg_roles
                WHERE rolname = $1 OR (starts_with(rolname, $2)
                    AND rolname NOT IN ($3, $4))
            )
            SELECT (SELECT count(*) FROM pg_class WHERE relowner IN (TABLE family))
                 + (SELECT count(*) FROM pg_proc WHERE proowner IN (TABLE family))
                 + (SELECT count(*) FROM pg_namespace WHERE nspowner IN (TABLE family))
                 + (SELECT count(*) FROM pg_type WHERE typowner IN (TABLE family))
            """,
            GROUP,
            f"{GROUP}_",
            ADMIN,
            OWNER,
        )
    )[0][0]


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
DENIED_LAKE_SCHEMA = f"permission denied for schema {LAKE}$"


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


def test_login_updates_only_the_status_of_a_connection(roles: Roles) -> None:
    """A job that rewrote the address, owner or parent of someone else's
    entry would receive its sign-in at the next refresh."""
    login = create_login(roles)
    fetch(
        login,
        f"UPDATE {SCHEMA}.connection SET status = 'ok', status_detail = NULL, "
        "reached_at = now() WHERE kind = 'wfs'",
    )
    for column, value in (
        ("url", "'https://evil.example.com/wfs'"),
        ("user_id", "gen_random_uuid()"),
        ("parent_id", "id"),
        ("auth_kind", "'none'"),
        ("config", "'{}'::jsonb"),
        ("delivery", "'browser'"),
        ("secret_encrypted", "'x'"),
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED_CONNECTION):
            fetch(login, f"UPDATE {SCHEMA}.connection SET {column} = {value}")
    rows = fetch(login, f"SELECT url, status FROM {SCHEMA}.connection")
    assert [tuple(r) for r in rows] == [("https://geo.example.org/wfs", "ok")]


def test_login_inserts_entries_but_no_child(roles: Roles) -> None:
    """A child inserted directly under someone else's entry would skip
    connection_child's host check and carry the parent's sign-in."""
    login = create_login(roles)
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED_CONNECTION):
        fetch(
            login,
            f"INSERT INTO {SCHEMA}.connection (name, kind, url, parent_id) "
            f"SELECT 'Child', 'wfs', 'https://evil.example.com/wfs', id "
            f"FROM {SCHEMA}.connection",
        )
    fetch(
        login,
        f"INSERT INTO {SCHEMA}.connection (name, kind, url, auth_kind, status) "
        "VALUES ('Imported', 'wfs', 'https://geo.example.org/wfs', 'basic', "
        "'needs_sign_in')",
    )
    fetch(roles.owner, f"DELETE FROM {SCHEMA}.connection WHERE name = 'Imported'")


def test_login_writes_layers(roles: Roles) -> None:
    login = create_login(roles)
    fetch(
        login,
        f"WITH l AS (INSERT INTO {SCHEMA}.layer (name) VALUES ('Job layer') "
        f"RETURNING id) INSERT INTO {SCHEMA}.layer_project (layer_id, name) "
        f"SELECT id, 'In project' FROM l",
    )
    assert fetch(login, f"SELECT {SCHEMA}.layer_count()")[0][0] >= 1
    fetch(login, f"UPDATE {SCHEMA}.layer SET name = 'Renamed' WHERE name = 'Job layer'")
    with pytest.raises(
        asyncpg.InsufficientPrivilegeError, match="permission denied for table layer$"
    ):
        fetch(login, f"UPDATE {SCHEMA}.layer SET user_id = gen_random_uuid()")
    fetch(login, f"DELETE FROM {SCHEMA}.layer WHERE name = 'Renamed'")


def test_login_writes_ducklake_and_creates_nothing(
    roles: Roles, lake_path: Path
) -> None:
    """Creating, filling, changing and deleting from a lake table writes the
    catalog's metadata tables only: no catalog table appears, the group and
    its logins own nothing."""
    login = create_login(roles)
    before = lake_tables()
    with Lake(login, lake_path) as lake:
        lake.execute("CREATE TABLE lake.main.job_t AS SELECT range AS x FROM range(50)")
        lake.execute("INSERT INTO lake.main.job_t VALUES (1000), (1001)")
        lake.execute("DELETE FROM lake.main.job_t WHERE x < 3")
        lake.execute("UPDATE lake.main.job_t SET x = x + 1 WHERE x = 10")
        lake.execute("ALTER TABLE lake.main.job_t ADD COLUMN y VARCHAR")
        assert lake.execute_one("SELECT count(*) FROM lake.main.job_t") == (49,)
    assert lake_tables() == before
    assert owned_by_the_family() == 0


def test_login_cannot_plant_code(roles: Roles, lake_path: Path) -> None:
    """H1: a job that owned a catalog table could hang a trigger, policy,
    default or index expression on it that runs as the owner when geoapi,
    core or a maintenance task later writes or reads it. The job creates
    nothing and is owner of nothing, so each step of that attack is refused,
    as the group and as the login itself."""
    with Lake(roles.owner, lake_path) as lake:
        lake.execute(
            "CREATE TABLE lake.main.owner_t AS SELECT range AS x FROM range(30)"
        )
        lake.execute("DELETE FROM lake.main.owner_t WHERE x < 2")
    (inlined, *_) = sorted(
        t for t in lake_tables(OWNER) if t.startswith("ducklake_inlined_delete_")
    )
    login = create_login(roles)
    for statement in (
        f"CREATE TABLE {LAKE}.job_made (x int)",
        f"CREATE FUNCTION {LAKE}.job_made() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RETURN NEW; END $$",
        f"CREATE VIEW {LAKE}.job_made AS SELECT 1",
    ):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError, match=DENIED_LAKE_SCHEMA
        ):
            fetch(login, statement)
    with pytest.raises(
        asyncpg.InsufficientPrivilegeError,
        match=f"permission denied for table {inlined}$",
    ):
        fetch(
            login,
            f"CREATE TRIGGER job_made BEFORE INSERT ON {LAKE}.{inlined} FOR EACH ROW "
            "EXECUTE FUNCTION pg_catalog.suppress_redundant_updates_trigger()",
        )
    for statement in (
        f"ALTER TABLE {LAKE}.{inlined} ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY job_made ON {LAKE}.{inlined} USING (true)",
        f"ALTER TABLE {LAKE}.{inlined} ALTER COLUMN begin_snapshot SET DEFAULT 1",
        f"CREATE INDEX job_made ON {LAKE}.{inlined} (begin_snapshot)",
    ):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError,
            match=f"must be owner of table {inlined}$",
        ):
            fetch(login, statement)
    # A GRANT without the grant option only warns; the privilege stays absent.
    fetch(login, f"GRANT TRIGGER ON {LAKE}.{inlined} TO {GROUP}")
    for privilege in ("TRIGGER", "TRUNCATE", "REFERENCES"):
        held = fetch(
            roles.owner,
            f"SELECT has_table_privilege('{GROUP}', '{LAKE}.{inlined}', '{privilege}')",
        )[0][0]
        assert held is False, privilege
    # As the login itself: nowhere to create anything either.
    for statement, refusal in (
        (f"CREATE TABLE {LAKE}.job_made (x int)", DENIED_LAKE_SCHEMA),
        (f"CREATE TABLE {SCHEMA}.job_made (x int)", f"for schema {SCHEMA}$"),
        ("CREATE TABLE public.job_made (x int)", "for schema public$"),
        (f"CREATE SCHEMA {GROUP}_made", f"for database {DATABASE}$"),
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match=refusal):
            _run(_execute_all(login, ["SET ROLE NONE", statement]))
    creatable = fetch(
        roles.owner,
        "SELECT nspname FROM pg_namespace WHERE has_schema_privilege("
        f"'{GROUP}', oid, 'CREATE') OR has_schema_privilege('{login.user}', oid, 'CREATE')",
    )
    assert creatable == []
    assert owned_by_the_family() == 0


def test_login_cannot_store_catalog_options(roles: Roles, lake_path: Path) -> None:
    """A stored data_inlining_row_limit beats the job's attach option, so a
    job storing one would make every later job's write fail: jobs only read
    ducklake_metadata."""
    login = create_login(roles)
    with Lake(login, lake_path) as lake:
        with pytest.raises(duckdb.Error, match="ducklake_metadata"):
            lake.execute("CALL lake.set_option('data_inlining_row_limit', 50)")
    stored = fetch(
        roles.owner,
        f"SELECT count(*) FROM {LAKE}.ducklake_metadata "
        "WHERE key = 'data_inlining_row_limit'",
    )[0][0]
    assert stored == 0


def test_a_stored_inlining_limit_stops_job_writes(
    roles: Roles, lake_path: Path
) -> None:
    """What breaks if the catalog ever stores its own inlining limit (an
    operator's set_option): job writes fail at commit, creating nothing. The
    catalog must not carry one; goatlib's job attach should check for it."""
    with Lake(roles.owner, lake_path) as lake:
        lake.execute("CALL lake.set_option('data_inlining_row_limit', 50)")
    login = create_login(roles)
    before = lake_tables()
    try:
        with Lake(login, lake_path) as lake:
            with pytest.raises(duckdb.Error, match="Failed to commit"):
                lake.execute(
                    "CREATE TABLE lake.main.stopped AS SELECT range AS x FROM range(5)"
                )
    finally:
        fetch(
            roles.owner,
            f"DELETE FROM {LAKE}.ducklake_metadata WHERE key = 'data_inlining_row_limit'",
        )
    assert lake_tables() == before
    assert owned_by_the_family() == 0


def test_owner_reads_writes_and_drops_what_jobs_wrote(
    roles: Roles, lake_path: Path
) -> None:
    """geoapi, core and the maintenance tasks run as the owner, which is not a
    member of the group: they read, change and drop a job's lake table (a
    layer edit, a layer delete, expired snapshots)."""
    member = fetch(roles.owner, f"SELECT pg_has_role('{OWNER}', '{GROUP}', 'MEMBER')")[
        0
    ][0]
    assert member is False
    login = create_login(roles)
    with Lake(login, lake_path) as lake:
        lake.execute(
            "CREATE TABLE lake.main.job_drop AS SELECT range AS x FROM range(20)"
        )
        lake.execute("DELETE FROM lake.main.job_drop WHERE x < 2")
    with Lake(roles.owner, lake_path) as lake:
        assert lake.execute_one("SELECT count(*) FROM lake.main.job_drop") == (18,)
        lake.execute("DELETE FROM lake.main.job_drop WHERE x < 5")
        lake.execute("INSERT INTO lake.main.job_drop VALUES (100)")
        assert lake.execute_one("SELECT count(*) FROM lake.main.job_drop") == (16,)
        lake.execute("DROP TABLE lake.main.job_drop")


def test_login_writes_and_drops_what_the_owner_made(
    roles: Roles, lake_path: Path
) -> None:
    """A layer the app wrote stays writable for a job, and a job can drop it.

    The pin is the job's delete of rows the owner's small insert inlined: it
    changes the inlined-data table the owner's write created (owned by the
    owner, reachable for the job only through the default privileges in
    GOAT_JOB_GRANTS)."""
    before = set(lake_tables())
    with Lake(roles.owner, lake_path) as lake:
        lake.execute("CREATE TABLE lake.main.app_t (x int)")
        lake.execute("INSERT INTO lake.main.app_t VALUES (1), (2), (3)")
    owner_made = {t: o for t, o in lake_tables().items() if t not in before}
    assert owner_made and set(owner_made.values()) == {OWNER}
    (inlined,) = [t for t in owner_made if t.startswith("ducklake_inlined_data_")]

    def ended() -> int:
        return fetch(
            roles.owner,
            f"SELECT count(*) FROM {LAKE}.{inlined} WHERE end_snapshot IS NOT NULL",
        )[0][0]

    ended_before = ended()
    login = create_login(roles)
    with Lake(login, lake_path) as lake:
        lake.execute("DELETE FROM lake.main.app_t WHERE x = 1")
        assert lake.execute_one("SELECT count(*) FROM lake.main.app_t") == (2,)
    assert ended() > ended_before
    assert set(lake_tables()) == before | set(owner_made)
    with Lake(login, lake_path) as lake:
        lake.execute("DROP TABLE lake.main.app_t")


def test_admin_drops_a_login_with_plain_drop_role(
    roles: Roles, lake_path: Path
) -> None:
    """The login owns nothing, also after it wrote, and after it tried to
    create something as itself: DROP ROLE alone."""
    login = create_login(roles)
    with Lake(login, lake_path) as lake:
        lake.execute("CREATE TABLE lake.main.plain_t AS SELECT 1 AS a")
        lake.execute("DROP TABLE lake.main.plain_t")
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _run(
            _execute_all(
                login, ["SET ROLE NONE", f"CREATE TABLE {LAKE}.self_made (x int)"]
            )
        )
    _run(_execute_all(roles.admin, [f"DROP ROLE {login.user}"]))
    gone = _run(
        _fetch_superuser("SELECT 1 FROM pg_roles WHERE rolname = $1", login.user)
    )
    assert gone == []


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
