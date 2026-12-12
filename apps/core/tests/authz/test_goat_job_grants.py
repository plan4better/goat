"""What `customer.goat_job_grants()` gives the group role tools jobs log in
as, held against a subverted job (spec 18.5): a job that runs code of its own
choosing with its login. Each grant is the measured write set of goatlib's
tools, nothing more:

- reads: the tables tools read, and those `customer.can` and the triggers on
  the written tables read as the caller; never the sign-in column of
  `connection`, the sealed grants, a table no job reads, or the assistant's
  schema;
- writes: the named tables, to the column where a table carries ownership,
  placement or sign-in state; never an authorization, identity or billing
  table, and on `connection` only the status columns of an existing row;
- nothing a job could plant code with: no CREATE on any schema and no
  TRIGGER, so a privileged writer or reader never runs a job's code.

Roles are cluster-wide, so the test never creates `goat_job`. It creates a
throwaway group `goat_job_test_<pid>` and one login in it, passes the group's
name to the function, and drops both in teardown. The test schema's functions
are installed by the session fixture, like every function file.
"""

import json
import os
import re
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from core.core.config import settings
from core.crud.crud_space import space as crud_space
from core.db.models.user import User
from core.db.sql.init_triggers import init_triggers
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TEST_ASSISTANT_SCHEMA
from tests.utils import make_organization

S = settings.SCHEMA
GROUP = f"goat_job_test_{os.getpid()}"
LOGIN = f"{GROUP}_login"
PARENT = UUID("00000000-0000-0000-0000-00000000a001")
IMPORTED = "Imported by a job"

# The write set goat_job_grants() grants, mirrored here so a change to either
# side fails this test: table -> privilege -> None (the whole table) or the
# columns. Every other table of the app schema gets no write at all.
WRITES: dict[str, dict[str, tuple[str, ...] | None]] = {
    "layer": {
        "INSERT": None,
        "UPDATE": (
            "name",
            "description",
            "tags",
            "type",
            "feature_layer_type",
            "feature_layer_geometry_type",
            "extent",
            "size",
            "data_type",
            "url",
            "field_config",
            "other_properties",
            "updated_at",
        ),
        "DELETE": None,
    },
    "layer_project": {
        "INSERT": None,
        "UPDATE": (
            "layer_id",
            "name",
            "order",
            "shareable",
            "other_properties",
            "active_style_id",
            "updated_at",
        ),
    },
    "layer_project_group": {"INSERT": None, "UPDATE": ("order",), "DELETE": None},
    "layer_style": {"INSERT": None},
    "layer_style_revision": {"INSERT": None},
    "layer_serial_counter": {"INSERT": None, "UPDATE": ("last_value", "updated_at")},
    "project": {
        "INSERT": None,
        "UPDATE": ("layer_order", "builder_config", "custom_basemaps", "updated_at"),
    },
    "user_project": {"INSERT": None},
    "folder": {"INSERT": None},
    "workflow": {"INSERT": None, "UPDATE": ("config", "updated_at")},
    "report_layout": {"INSERT": None},
    "bundle": {
        "INSERT": None,
        "UPDATE": ("status", "dataset_metadata", "layers_revision", "updated_at"),
        "DELETE": None,
    },
    "bundle_artifact": {
        "INSERT": None,
        "UPDATE": (
            "build_status",
            "job_id",
            "storage_path",
            "size",
            "revision",
            "properties",
            "updated_at",
        ),
    },
    "bundle_dependency": {"UPDATE": ("built_revision",)},
    "bundle_layer": {"INSERT": None},
    "connection": {
        "INSERT": (
            "id",
            "name",
            "kind",
            "url",
            "config",
            "delivery",
            "auth_kind",
            "status",
            "user_id",
            "space_id",
            "folder_id",
            "updated_at",
        ),
        "UPDATE": (
            "status",
            "status_detail",
            "checked_at",
            "failing_since",
            "reached_at",
        ),
    },
    "connection_layer": {
        "INSERT": (
            "layer_id",
            "connection_id",
            "resource",
            "legend_urls",
            "styles",
            "state",
            "refresh_status",
            "updated_at",
            "schedule_freq",
            "schedule_time",
            "schedule_weekday",
            "schedule_monthday",
            "schedule_tz",
        ),
        "UPDATE": (
            "refresh_status",
            "failure_count",
            "last_refresh_at",
            "last_success_at",
            "next_refresh_at",
            "review",
            "source_version",
            "waive_check",
        ),
    },
    "connection_refresh_run": {
        "INSERT": None,
        "UPDATE": (
            "finished_at",
            "outcome",
            "reason",
            "message",
            "rows",
            "bytes",
            "pages",
            "capped",
        ),
    },
}

# Tables jobs read beyond the written ones: what customer.can() and the
# triggers on written tables read as the caller, and what tools read.
READS_ONLY = (
    "organization",
    "permission",
    "resource",
    "resource_grant",
    "resource_permission",
    "role",
    "role_permission",
    "space",
    "team",
    "template",
    "uploaded_asset",
    "user",
    "user_role",
    "user_team",
)

# What jobs read of connection, column by column; never the sign-in or its
# hint, and nothing a later migration adds until it is named here.
CONNECTION_READ = (
    "id",
    "name",
    "kind",
    "url",
    "config",
    "delivery",
    "auth_kind",
    "status",
    "status_detail",
    "checked_at",
    "failing_since",
    "reached_at",
    "user_id",
    "space_id",
    "folder_id",
    "parent_id",
    "deleted_at",
    "restricted",
    "gallery_id",
    "created_at",
    "updated_at",
)

# What jobs read of project_public: a published snapshot, for the columns a
# refresh would drop (goatlib.connections.columns_in_use); never the password.
PROJECT_PUBLIC_READ = ("project_id", "config")

# A refusal on this object, as opposed to "permission denied for schema",
# which a missing USAGE would raise for every object alike.
DENIED = "permission denied for table {}$"


def _server() -> dict[str, object]:
    return {
        "host": settings.POSTGRES_SERVER,
        "port": settings.POSTGRES_PORT,
        "database": settings.POSTGRES_DB,
    }


# goat_job_grants() takes the DuckLake catalog schema from this setting. The
# test database is shared, and another run may hold a schema `ducklake` there
# for a moment: naming one that does not exist keeps the lake out of this
# test (goatlib's test_job_login_privileges.py runs it on a real catalog).
NO_LAKE = f"{GROUP}_no_lake"


async def _superuser() -> asyncpg.Connection:
    admin = await asyncpg.connect(
        **_server(),
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
    )
    await admin.execute(f"SET goat.ducklake_catalog_schema = '{NO_LAKE}'")
    return admin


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
        text(
            f"DELETE FROM {S}.connection "
            "WHERE parent_id = :p OR id = :p OR name = :imported"
        ),
        {"p": PARENT, "imported": IMPORTED},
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


async def _app_tables(con: asyncpg.Connection) -> list[str]:
    rows = await con.fetch(
        "SELECT relname FROM pg_class WHERE relnamespace = $1::regnamespace "
        "AND relkind IN ('r', 'p') ORDER BY relname",
        S,
    )
    return [r["relname"] for r in rows]


async def _columns(con: asyncpg.Connection, table: str) -> list[str]:
    rows = await con.fetch(
        "SELECT attname FROM pg_attribute WHERE attrelid = $1::regclass "
        "AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
        f'{S}."{table}"',
    )
    return [r["attname"] for r in rows]


async def _refused(con: asyncpg.Connection, sql: str, table: str, *args: object):
    with pytest.raises(
        asyncpg.InsufficientPrivilegeError, match=DENIED.format(re.escape(table))
    ):
        await con.execute(sql, *args)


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
        # The parents processes recorded: a job that could write one could
        # start children for any user.
        f"SELECT * FROM {S}.child_job_parent",
        f"INSERT INTO {S}.child_job_parent VALUES "
        "('j', 'f/goat/tools/workflow_runner', gen_random_uuid(), now())",
        f"UPDATE {S}.child_job_parent SET user_id = gen_random_uuid()",
        f"DELETE FROM {S}.child_job_parent",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await goat_job_login.fetch(refused)

    rows = await goat_job_login.fetch(f"SELECT id, kind, url FROM {S}.connection")
    assert (PARENT, "ogc") in {(r["id"], r["kind"]) for r in rows}
    await goat_job_login.execute(
        f"UPDATE {S}.connection SET status = 'ok' WHERE id = $1", PARENT
    )
    # The rest of the app schema jobs read.
    await goat_job_login.fetch(f"SELECT id FROM {S}.layer LIMIT 1")
    await goat_job_login.fetch(f"SELECT id FROM {S}.connection_refresh_run LIMIT 1")


async def test_goat_job_gets_nothing_of_the_assistant_schema(
    goat_job_login: asyncpg.Connection,
) -> None:
    allowed = await goat_job_login.fetchval(
        "SELECT has_schema_privilege($1, $2, 'USAGE')", GROUP, TEST_ASSISTANT_SCHEMA
    )
    assert allowed is False


async def test_goat_job_cannot_take_over_a_connection(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """The sign-in follows url, parent_id and the owner: a job rewriting them
    on someone else's entry would receive that sign-in at its next refresh.
    The status columns of the same row stay writable."""
    for column, value in (
        ("url", "'https://evil.example.com/ows'"),
        ("user_id", "gen_random_uuid()"),
        ("parent_id", "gen_random_uuid()"),
        ("auth_kind", "'none'"),
        ("config", "'{}'::jsonb"),
        ("delivery", "'browser'"),
        ("space_id", "gen_random_uuid()"),
        ("deleted_at", "now()"),
    ):
        await _refused(
            goat_job_login,
            f"UPDATE {S}.connection SET {column} = {value} WHERE id = $1",
            "connection",
            PARENT,
        )
    await goat_job_login.execute(
        f"UPDATE {S}.connection SET status = 'failed', status_detail = 'down', "
        "checked_at = now(), failing_since = now(), reached_at = now() "
        "WHERE id = $1",
        PARENT,
    )
    row = await goat_job_login.fetchrow(
        f"SELECT url, status FROM {S}.connection WHERE id = $1", PARENT
    )
    assert tuple(row) == ("https://geo.example.org/geoserver/ows", "failed")


async def test_goat_job_inserts_entries_but_never_a_child(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A project import creates entries of its own (no sign-in, no parent).
    A child row inserted directly, under someone else's parent and on another
    host, would skip connection_child's host check and carry the parent's
    sign-in there."""
    await _refused(
        goat_job_login,
        f"INSERT INTO {S}.connection (name, kind, url, delivery, parent_id, "
        "updated_at) VALUES ('Child', 'wfs', 'https://evil.example.com/wfs', "
        "'server', $1, now())",
        "connection",
        PARENT,
    )
    await _refused(
        goat_job_login,
        f"INSERT INTO {S}.connection (name, kind, url, delivery, "
        "secret_encrypted, updated_at) VALUES ('Signed', 'wfs', "
        "'https://geo.example.org/wfs', 'server', 'x', now())",
        "connection",
    )
    await goat_job_login.execute(
        f"INSERT INTO {S}.connection (id, name, kind, url, config, delivery, "
        "auth_kind, status, user_id, space_id, folder_id, updated_at) VALUES ("
        "gen_random_uuid(), $1, 'wfs', 'https://geo.example.org/wfs', "
        "'{}'::jsonb, 'server', 'basic', 'needs_sign_in', NULL, NULL, NULL, now())",
        IMPORTED,
    )


async def test_goat_job_cannot_write_authorization_identity_or_billing(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """No INSERT, UPDATE or DELETE on the tables that decide who may do what,
    who someone is, or what an organization pays; the same login reads them
    (customer.can runs as the caller)."""
    for table in (
        "user_role",
        "resource_grant",
        "role_permission",
        "role",
        "permission",
        "resource_permission",
        "user",
        "user_team",
        "team",
        "space",
        "organization",
    ):
        await goat_job_login.fetch(f'SELECT 1 FROM {S}."{table}" LIMIT 1')
        await _refused(
            goat_job_login, f'INSERT INTO {S}."{table}" DEFAULT VALUES', table
        )
        await _refused(
            goat_job_login,
            f'UPDATE {S}."{table}" SET {(await _columns(goat_job_login, table))[0]} '
            f"= {(await _columns(goat_job_login, table))[0]} WHERE false",
            table,
        )
        await _refused(goat_job_login, f'DELETE FROM {S}."{table}" WHERE false', table)


async def test_goat_job_reads_only_what_jobs_read(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A table no job reads is not readable, whatever it holds (invitations,
    the credit ledger); project_public only to the columns named, so a
    whole-row read is refused too."""
    readable = set(WRITES) | set(READS_ONLY) | {"project_public"}
    for table in await _app_tables(goat_job_login):
        allowed = await goat_job_login.fetchval(
            "SELECT has_any_column_privilege($1, $2, 'SELECT')",
            GROUP,
            f'{S}."{table}"',
        )
        assert allowed is (table in readable), table
    for table in ("project_public", "invitation", "credit_usage", "system_setting"):
        await _refused(goat_job_login, f"SELECT * FROM {S}.{table}", table)


async def test_goat_job_reads_the_named_connection_columns_only(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """connection is read to an allowlist, so a column a later migration adds
    stays unreadable until it is named; the sign-in and its hint never are."""
    columns = await _columns(goat_job_login, "connection")
    assert set(CONNECTION_READ) <= set(columns)
    for column in columns:
        actual = await goat_job_login.fetchval(
            "SELECT has_column_privilege($1, $2, $3, 'SELECT')",
            GROUP,
            f"{S}.connection",
            column,
        )
        assert actual is (column in CONNECTION_READ), column
    for column in ("secret_encrypted", "secret_hint", "service_description"):
        await _refused(
            goat_job_login, f"SELECT {column} FROM {S}.connection", "connection"
        )
    row = await goat_job_login.fetchrow(
        f"SELECT c.kind, c.url, e.id AS entry_id, e.auth_kind, e.config "
        f"FROM {S}.connection c "
        f"JOIN {S}.connection e ON e.id = COALESCE(c.parent_id, c.id) "
        "WHERE c.id = $1 AND e.deleted_at IS NULL",
        PARENT,
    )
    assert row["entry_id"] == PARENT


async def test_goat_job_reads_published_snapshots_but_never_the_password(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A refresh reads published snapshots (project_id, config) to hold before
    it drops a column a public page uses; the password stays unreadable."""
    columns = await _columns(goat_job_login, "project_public")
    assert set(PROJECT_PUBLIC_READ) <= set(columns)
    assert "password" in columns
    for column in columns:
        actual = await goat_job_login.fetchval(
            "SELECT has_column_privilege($1, $2, $3, 'SELECT')",
            GROUP,
            f"{S}.project_public",
            column,
        )
        assert actual is (column in PROJECT_PUBLIC_READ), column
    await _refused(
        goat_job_login, f"SELECT password FROM {S}.project_public", "project_public"
    )
    await goat_job_login.fetch(
        f"SELECT project_id, config FROM {S}.project_public "
        "WHERE jsonb_path_exists(config, '$.layers[*] ? (@.layer_id == \"x\")')"
    )


async def test_goat_job_uses_only_the_sequences_of_tables_it_inserts_into(
    goat_job_login: asyncpg.Connection,
) -> None:
    """nextval on the serial or identity ids of a table jobs insert into, and
    on no other sequence of the schema."""
    sequences = await goat_job_login.fetch(
        "SELECT s.oid::regclass::text AS sequence, t.relname AS owner_table "
        "FROM pg_class s "
        "LEFT JOIN pg_depend d ON d.objid = s.oid "
        "  AND d.classid = 'pg_class'::regclass "
        "  AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') "
        "LEFT JOIN pg_class t ON t.oid = d.refobjid "
        "WHERE s.relkind = 'S' AND s.relnamespace = $1::regnamespace",
        S,
    )
    inserted = {table for table, granted in WRITES.items() if "INSERT" in granted}
    assert any(r["owner_table"] in inserted for r in sequences)
    foreign = [r for r in sequences if r["owner_table"] not in inserted]
    assert foreign, "no sequence of a table jobs do not insert into"
    for r in sequences:
        usable = await goat_job_login.fetchval(
            "SELECT has_sequence_privilege($1, $2, 'USAGE')", GROUP, r["sequence"]
        )
        assert usable is (r["owner_table"] in inserted), r["sequence"]
        setval = await goat_job_login.fetchval(
            "SELECT has_sequence_privilege($1, $2, 'UPDATE')", GROUP, r["sequence"]
        )
        assert setval is False, r["sequence"]
    name = foreign[0]["sequence"].split(".")[-1].strip('"')
    with pytest.raises(
        asyncpg.InsufficientPrivilegeError,
        match=f"permission denied for sequence {re.escape(name)}$",
    ):
        await goat_job_login.fetchval("SELECT nextval($1)", foreign[0]["sequence"])


async def test_goat_job_writes_exactly_the_measured_write_set(
    goat_job_login: asyncpg.Connection,
) -> None:
    """Every table and column of WRITES is writable, every other one is not:
    a table outside WRITES has no write privilege on any column, and a table
    written column by column has none on its other columns. Every name listed
    exists (the function skips a name that does not, so a misspelt one would
    go unnoticed there)."""
    tables = await _app_tables(goat_job_login)
    assert set(WRITES) | set(READS_ONLY) <= set(tables)
    for table, privileges in WRITES.items():
        columns = set(await _columns(goat_job_login, table))
        for listed in privileges.values():
            assert set(listed or ()) <= columns, (table, set(listed or ()) - columns)
    for table in tables:
        granted = WRITES.get(table, {})
        relation = f'{S}."{table}"'
        columns = await _columns(goat_job_login, table)
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "TRIGGER"):
            whole = await goat_job_login.fetchval(
                "SELECT has_table_privilege($1, $2, $3)", GROUP, relation, privilege
            )
            assert whole is (privilege in granted and granted[privilege] is None), (
                table,
                privilege,
            )
            if privilege not in ("INSERT", "UPDATE"):
                continue
            allowed_columns = granted.get(privilege)
            for column in columns:
                expected = privilege in granted and (
                    allowed_columns is None or column in allowed_columns
                )
                actual = await goat_job_login.fetchval(
                    "SELECT has_column_privilege($1, $2, $3, $4)",
                    GROUP,
                    relation,
                    column,
                    privilege,
                )
                assert actual is expected, (table, column, privilege)
    # And as statements, on the tables a refresh and an import write.
    for statement in (
        f"UPDATE {S}.layer SET size = size, extent = extent WHERE false",
        f"DELETE FROM {S}.layer WHERE false",
        f"UPDATE {S}.connection_layer SET failure_count = 0 WHERE false",
        # An import's copy with its schedule and first slot (`create_layer`).
        f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource, "
        "schedule_freq, schedule_time, schedule_weekday, schedule_monthday, "
        "schedule_tz) SELECT gen_random_uuid(), NULL, '{}', 'daily', NULL, NULL, "
        "NULL, NULL WHERE false",
        f"UPDATE {S}.connection_layer SET source_version = NULL, "
        "last_success_at = now(), next_refresh_at = now() WHERE false",
        f"UPDATE {S}.connection_refresh_run SET outcome = 'ok' WHERE false",
    ):
        await goat_job_login.execute(statement)
    await _refused(
        goat_job_login, f"UPDATE {S}.layer SET user_id = NULL WHERE false", "layer"
    )
    await _refused(
        goat_job_login,
        f"UPDATE {S}.connection_layer SET connection_id = NULL WHERE false",
        "connection_layer",
    )
    # A new copy gets its schedule with its row; an existing one keeps its.
    await _refused(
        goat_job_login,
        f"UPDATE {S}.connection_layer SET schedule_freq = 'off' WHERE false",
        "connection_layer",
    )


async def test_goat_job_cannot_plant_code(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A job owns nothing and can create nothing, so no trigger, default,
    policy or function of its own ever runs when a privileged role writes or
    reads (H1). Checked on every schema of the database, and as statements on
    a table jobs write."""
    creatable = await goat_job_login.fetch(
        "SELECT nspname FROM pg_namespace "
        "WHERE has_schema_privilege($1, oid, 'CREATE')",
        GROUP,
    )
    assert [r["nspname"] for r in creatable] == []
    for statement in (
        f"CREATE TABLE {S}.job_made (x int)",
        f"CREATE FUNCTION {S}.job_made() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        f"CREATE VIEW {S}.job_made AS SELECT 1",
        f"CREATE MATERIALIZED VIEW {S}.job_made AS SELECT 1",
        "CREATE TABLE public.job_made (x int)",
        "CREATE VIEW public.job_made AS SELECT 1",
    ):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError, match="permission denied for schema"
        ):
            await goat_job_login.execute(statement)
    await _refused(
        goat_job_login,
        f"CREATE TRIGGER job_made BEFORE INSERT ON {S}.layer FOR EACH ROW "
        "EXECUTE FUNCTION pg_catalog.suppress_redundant_updates_trigger()",
        "layer",
    )
    for statement in (
        f"ALTER TABLE {S}.layer ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY job_made ON {S}.layer USING (true)",
        f"ALTER TABLE {S}.layer ALTER COLUMN name SET DEFAULT 'x'",
        f"CREATE INDEX job_made ON {S}.layer (name)",
    ):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError, match="must be owner of table layer"
        ):
            await goat_job_login.execute(statement)
    await goat_job_login.execute("SET ROLE NONE")
    for statement in (
        f"CREATE TABLE {S}.job_made (x int)",
        f"CREATE VIEW {S}.job_made AS SELECT 1",
        "CREATE MATERIALIZED VIEW public.job_made AS SELECT 1",
    ):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError, match="permission denied for schema"
        ):
            await goat_job_login.execute(statement)
    await goat_job_login.execute("RESET ROLE")
    assert await _owned_by_the_job() == 0


async def _owned_by_the_job() -> int:
    """Persistent objects of any kind (tables, views, materialized views,
    sequences, functions, schemas, types) owned by the group or its login;
    temporary ones live in their session only and are left out."""
    admin = await _superuser()
    try:
        return await admin.fetchval(
            """
            WITH job AS (SELECT oid FROM pg_roles WHERE rolname IN ($1, $2)),
                 temp AS (SELECT oid FROM pg_namespace
                          WHERE nspname LIKE 'pg\\_temp\\_%'
                             OR nspname LIKE 'pg\\_toast\\_temp\\_%')
            SELECT (SELECT count(*) FROM pg_class WHERE relowner IN (TABLE job)
                      AND relnamespace NOT IN (TABLE temp))
                 + (SELECT count(*) FROM pg_proc WHERE proowner IN (TABLE job)
                      AND pronamespace NOT IN (TABLE temp))
                 + (SELECT count(*) FROM pg_namespace WHERE nspowner IN (TABLE job))
                 + (SELECT count(*) FROM pg_type WHERE typowner IN (TABLE job)
                      AND typnamespace NOT IN (TABLE temp))
            """,
            GROUP,
            LOGIN,
        )
    finally:
        await admin.close()


async def test_owner_running_functions_are_out_of_a_jobs_reach(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """Every SECURITY DEFINER function of the schema but connection_child is
    not executable by the group, however it would get there (PUBLIC
    included), and neither is goat_job_grants itself nor the print role's
    goat_print_grants. The counting triggers are installed first, as a
    deploy does."""
    await init_triggers()
    admin = await _superuser()
    try:
        await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        rows = await admin.fetch(
            "SELECT p.oid::regprocedure::text AS signature, p.proname, "
            "has_function_privilege($1, p.oid, 'EXECUTE') AS executable "
            "FROM pg_proc p WHERE p.pronamespace = $2::regnamespace AND p.prosecdef",
            GROUP,
            S,
        )
        grants_runnable = [
            await admin.fetchval(
                "SELECT has_function_privilege($1, $2, 'EXECUTE')", GROUP, signature
            )
            for signature in (
                f"{S}.goat_job_grants(text)",
                f"{S}.goat_print_grants(text, text)",
            )
        ]
    finally:
        await admin.close()
    names = {r["proname"] for r in rows}
    assert {"log_storage_usage", "log_project_count", "connection_child"} <= names
    for r in rows:
        assert r["executable"] is (r["proname"] == "connection_child"), r["signature"]
    assert grants_runnable == [False, False]


async def test_goat_job_cannot_hang_a_counting_trigger_on_its_own_table(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A temporary table of the job's own, with the counting trigger
    functions attached, would move organization counters as their owner. The
    job may create the table (TEMP is everyone's), but not attach them."""
    await init_triggers()
    await goat_job_login.execute(
        "CREATE TEMP TABLE job_counts (id uuid, user_id uuid, space_id uuid, "
        "size bigint, is_template_source boolean)"
    )
    for function in ("log_storage_usage", "log_project_count"):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError,
            match=rf"permission denied for function (\S+\.)?{function}$",
        ):
            await goat_job_login.execute(
                f"CREATE TRIGGER count_{function} AFTER INSERT ON job_counts "
                f"FOR EACH ROW EXECUTE FUNCTION {S}.{function}()"
            )


async def test_storage_trigger_counts_only_layers(db_session: AsyncSession) -> None:
    """Attached to another table (by any role that may, the assistant's role
    holds EXECUTE on every function of the schema), log_storage_usage refuses
    instead of counting."""
    await init_triggers()
    await db_session.execute(
        text(f"CREATE TABLE {S}.not_layers (user_id uuid, space_id uuid, size bigint)")
    )
    await db_session.execute(
        text(
            f"CREATE TRIGGER count_me AFTER INSERT ON {S}.not_layers "
            f"FOR EACH ROW EXECUTE FUNCTION {S}.log_storage_usage()"
        )
    )
    await db_session.commit()
    try:
        with pytest.raises(Exception, match="counts only the layers table"):
            await db_session.execute(
                text(f"INSERT INTO {S}.not_layers VALUES (NULL, NULL, 1048576)")
            )
        await db_session.rollback()
    finally:
        await db_session.execute(text(f"DROP TABLE {S}.not_layers"))
        await db_session.commit()


async def test_goat_job_cannot_plant_an_ogc_entry_or_offers(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """An OGC entry's offers decide which hosts its sign-in may reach, so
    offers are trusted only when the server wrote them: a job inserts no OGC
    entry and no row carrying offers. Its other writes on the same table
    still work, also on an OGC entry with offers."""
    offers = json.dumps(
        {"offers": [{"kind": "wfs", "url": "https://evil.example.com/wfs"}]}
    )
    for kind, config in (("ogc", "{}"), ("wfs", offers), ("ogc", offers)):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError, match="offers are written by the server"
        ):
            await goat_job_login.execute(
                f"INSERT INTO {S}.connection (name, kind, url, config, delivery, "
                "updated_at) VALUES ($1, $2, 'https://evil.example.com/ows', "
                "$3::jsonb, 'server', now())",
                IMPORTED,
                kind,
                config,
            )
    await goat_job_login.execute(
        f"INSERT INTO {S}.connection (name, kind, url, config, delivery, "
        "updated_at) VALUES ($1, 'wfs', 'https://geo.example.org/wfs', "
        "'{}'::jsonb, 'server', now())",
        IMPORTED,
    )
    await goat_job_login.execute(
        f"UPDATE {S}.connection SET status = 'ok', reached_at = now() WHERE id = $1",
        PARENT,
    )
    assert (
        await goat_job_login.fetchval(
            f"SELECT config ? 'offers' FROM {S}.connection WHERE id = $1", PARENT
        )
        is True
    )


async def test_goat_job_grants_fails_when_a_job_could_reach_more(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """The run ends by checking what the role can do in the end, through
    PUBLIC too, and fails instead of warning: CREATE on a schema, a kept-back
    function, a sign-in column."""
    admin = await _superuser()
    scratch = f"{GROUP}_scratch"
    breaches = (
        (
            [
                f"CREATE SCHEMA {scratch}",
                f"GRANT CREATE ON SCHEMA {scratch} TO {GROUP}",
            ],
            [f"DROP SCHEMA {scratch}"],
            "can create objects in schema",
        ),
        (
            [f"GRANT EXECUTE ON FUNCTION {S}.ai_credits_left(uuid) TO PUBLIC"],
            [f"REVOKE EXECUTE ON FUNCTION {S}.ai_credits_left(uuid) FROM PUBLIC"],
            "can execute",
        ),
        (
            [f"GRANT SELECT (secret_hint) ON {S}.connection TO PUBLIC"],
            [f"REVOKE SELECT (secret_hint) ON {S}.connection FROM PUBLIC"],
            "can read the sign-in",
        ),
        (
            [f"GRANT SELECT ON {S}.connection_job_grant TO PUBLIC"],
            [f"REVOKE SELECT ON {S}.connection_job_grant FROM PUBLIC"],
            "can read the sign-in",
        ),
        (
            [f"GRANT SELECT (password) ON {S}.project_public TO PUBLIC"],
            [f"REVOKE SELECT (password) ON {S}.project_public FROM PUBLIC"],
            "can read a public project's password",
        ),
        (
            [f"GRANT INSERT ON {S}.child_job_parent TO PUBLIC"],
            [f"REVOKE INSERT ON {S}.child_job_parent FROM PUBLIC"],
            "can reach the recorded parent jobs",
        ),
    )
    try:
        for breach, repair, refusal in breaches:
            for statement in breach:
                await admin.execute(statement)
            try:
                with pytest.raises(asyncpg.RaiseError, match=refusal):
                    await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
            finally:
                for statement in repair:
                    await admin.execute(statement)
        await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
    finally:
        await admin.close()


@pytest.mark.parametrize(
    ("table", "refusal"),
    [
        ("connection_job_grant", "would reach a sign-in"),
        ("child_job_parent", "would let a job start jobs for any user"),
        ("project_public", "would reach a public project's password"),
    ],
)
async def test_goat_job_grants_refuses_to_list_a_guarded_table(
    db: AsyncSession, goat_job_login: asyncpg.Connection, table: str, refusal: str
) -> None:
    """An edit that puts a guarded table on the function's own read list
    fails the run before anything is granted."""
    admin = await _superuser()
    function = f"{S}.goat_job_grants(text)"
    original = await admin.fetchval(
        "SELECT pg_get_functiondef($1::regprocedure)", function
    )
    marker = "read_only CONSTANT text[] := ARRAY["
    assert original.count(marker) == 1
    try:
        await admin.execute(original.replace(marker, f"{marker}'{table}', "))
        with pytest.raises(asyncpg.RaiseError, match=refusal):
            await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        assert not await admin.fetchval(
            "SELECT has_table_privilege($1, $2, 'SELECT')", GROUP, f"{S}.{table}"
        )
    finally:
        await admin.execute(original)
        await admin.close()


async def test_goat_job_grants_refuses_to_list_the_public_password(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """An edit that adds the password to project_public's column list fails
    the run before anything is granted."""
    admin = await _superuser()
    function = f"{S}.goat_job_grants(text)"
    original = await admin.fetchval(
        "SELECT pg_get_functiondef($1::regprocedure)", function
    )
    listed = "ARRAY['project_id', 'config']"
    assert original.count(listed) == 1
    try:
        await admin.execute(
            original.replace(listed, "ARRAY['project_id', 'config', 'password']")
        )
        with pytest.raises(
            asyncpg.RaiseError, match="would reach a public project's password"
        ):
            await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        assert not await admin.fetchval(
            "SELECT has_column_privilege($1, $2, 'password', 'SELECT')",
            GROUP,
            f"{S}.project_public",
        )
    finally:
        await admin.execute(original)
        await admin.close()


async def test_goat_job_calls_connection_child(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """connection_child runs as its owner: the only way a job creates a
    child, with the parent's host check; the direct INSERT stays refused."""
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
    for call, refusal in (
        (
            f"SELECT {S}.connection_child($1, 'wms', 'https://evil.example.com/wms')",
            "is not on the server of",
        ),
        (
            f"SELECT {S}.connection_child($1, 'postgres', "
            "'https://geo.example.org/geoserver/wms')",
            "is not a service kind",
        ),
        (
            f"SELECT {S}.connection_child($1, 'wfs', "
            "'https://geo.example.org/geoserver/wfs', 'x'' OR true')",
            "is not a protocol",
        ),
    ):
        with pytest.raises(asyncpg.InvalidParameterValueError, match=refusal):
            await goat_job_login.fetchval(call, PARENT)
    await _refused(
        goat_job_login,
        f"INSERT INTO {S}.connection (name, kind, url, delivery, parent_id, "
        "updated_at) VALUES ('Child', 'wms', 'https://evil.example.com/wms', "
        "'server', $1, now())",
        "connection",
        PARENT,
    )


async def test_goat_job_project_insert_keeps_the_count(
    db_session: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """log_project_count runs as its owner: a job's project insert (project
    import) moves organization.used_projects, which the job cannot write
    itself, and the function counts nothing but the projects table."""
    await init_triggers()
    org = make_organization()
    db_session.add(org)
    await db_session.commit()
    org_id = org.id
    user = User(
        id=uuid4(),
        email=f"{uuid4().hex}@example.org",
        firstname="Job",
        lastname="Owner",
        organization_id=org.id,
    )
    db_session.add(user)
    await db_session.commit()
    home = await crud_space.ensure_root_folder(
        db_session, (await crud_space.ensure_organization(db_session, org.id)).id
    )
    await db_session.commit()

    async def used() -> int:
        return (
            await db_session.execute(
                text(f"SELECT used_projects FROM {S}.organization WHERE id = :i"),
                {"i": org_id},
            )
        ).scalar_one()

    project_id, user_id = uuid4(), user.id
    before = await used()
    await goat_job_login.execute(
        f"INSERT INTO {S}.project (id, user_id, folder_id, name, updated_at) "
        "VALUES ($1, $2, $3, 'Imported', now())",
        project_id,
        user_id,
        home,
    )
    assert await used() == before + 1
    await _refused(
        goat_job_login,
        f"UPDATE {S}.organization SET used_projects = 0 WHERE id = $1",
        "organization",
        org_id,
    )
    await db_session.execute(
        text(f"DELETE FROM {S}.project WHERE id = :i"), {"i": project_id}
    )
    await db_session.commit()
    assert await used() == before

    # Attached to any other table, it refuses instead of counting.
    await db_session.execute(
        text(
            f"CREATE TABLE {S}.not_projects (user_id uuid, space_id uuid, "
            "is_template_source boolean)"
        )
    )
    await db_session.execute(
        text(
            f"CREATE TRIGGER count_me AFTER INSERT ON {S}.not_projects "
            f"FOR EACH ROW EXECUTE FUNCTION {S}.log_project_count()"
        )
    )
    await db_session.commit()
    try:
        with pytest.raises(Exception, match="counts only the projects table"):
            await db_session.execute(
                text(f"INSERT INTO {S}.not_projects VALUES (:u, NULL, false)"),
                {"u": user_id},
            )
        await db_session.rollback()
        assert await used() == before
    finally:
        await db_session.execute(text(f"DROP TABLE {S}.not_projects"))
        await db_session.commit()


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
    assert (
        await goat_job_login.fetchval(
            f"SELECT {S}.can('layer', $1::uuid, $1::uuid, 'read')", PARENT
        )
        is False
    )


async def test_billing_functions_stay_kept_back_by_name(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """The billing functions are kept back by name, not only because they run
    as their owner: one turned SECURITY INVOKER is still not granted."""
    admin = await _superuser()
    signature = f"{S}.ai_credits_left(uuid)"
    try:
        await admin.execute(f"ALTER FUNCTION {signature} SECURITY INVOKER")
        await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        granted = await admin.fetchval(
            "SELECT has_function_privilege($1, $2, 'EXECUTE')", GROUP, signature
        )
        assert granted is False
    finally:
        await admin.execute(f"ALTER FUNCTION {signature} SECURITY DEFINER")
        await admin.close()


async def test_guards_are_installed_once_and_never_wait_long(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A run that finds the guard as wanted leaves it alone (no lock on the
    table at a start). When it has to install it while a writer holds the
    table, or replace it while a reader does, it gives up after a few seconds
    and names the table."""
    admin = await _superuser()
    reader = await _superuser()
    guard_oid = (
        "SELECT oid FROM pg_trigger WHERE tgname = 'connection_job_guard' "
        "AND tgrelid = $1::regclass"
    )
    try:
        first = await admin.fetchval(guard_oid, f"{S}.connection")
        assert first is not None
        await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        assert await admin.fetchval(guard_oid, f"{S}.connection") == first

        await admin.execute(f"DROP TRIGGER connection_job_guard ON {S}.connection")
        stale = (
            f"CREATE CONSTRAINT TRIGGER connection_job_guard AFTER INSERT OR UPDATE "
            f"ON {S}.connection FOR EACH ROW "
            f"EXECUTE FUNCTION {S}.connection_job_guard('{GROUP}_other')"
        )
        for setup, lock in (
            (None, "ROW EXCLUSIVE"),  # missing guard, a writer holds the table
            (stale, "ACCESS SHARE"),  # a guard for another role, a reader holds it
        ):
            if setup:
                await admin.execute(setup)
            transaction = reader.transaction()
            await transaction.start()
            await reader.execute(f"LOCK TABLE {S}.connection IN {lock} MODE")
            try:
                with pytest.raises(
                    asyncpg.LockNotAvailableError,
                    match=f"{re.escape(S)}.connection stayed locked for 5 seconds",
                ):
                    await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
            finally:
                await transaction.rollback()
        await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
        assert await admin.fetchval(guard_oid, f"{S}.connection") is not None
    finally:
        await reader.close()
        await admin.close()


async def test_goat_job_grants_puts_a_disabled_guard_back(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A disabled guard does not count as in place: the run installs it again
    (and its last check would fail on one still missing)."""
    admin = await _superuser()
    try:
        await admin.execute(
            f"ALTER TABLE {S}.connection DISABLE TRIGGER connection_job_guard"
        )
        try:
            await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
            enabled = await admin.fetchval(
                "SELECT tgenabled FROM pg_trigger WHERE tgname = "
                "'connection_job_guard' AND tgrelid = $1::regclass",
                f"{S}.connection",
            )
            assert enabled == b"O"
        finally:
            await admin.execute(
                f"ALTER TABLE {S}.connection ENABLE TRIGGER connection_job_guard"
            )
    finally:
        await admin.close()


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


POSTGIS_SCHEMA = (
    "SELECT n.nspname FROM pg_extension e "
    "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'postgis'"
)


async def test_goat_job_uses_postgis_where_public_is_hardened(
    db: AsyncSession, goat_job_login: asyncpg.Connection
) -> None:
    """A deployment may take USAGE on the PostGIS schema (usually `public`)
    away from PUBLIC. The run then grants it to the role itself, so a job
    still finds ST_* functions by name; their EXECUTE stays PUBLIC's."""
    admin = await _superuser()
    try:
        postgis = await admin.fetchval(POSTGIS_SCHEMA)
        if postgis is None or postgis == S:
            pytest.skip("PostGIS is not in a schema of its own here")
        acl = await admin.fetchval(
            "SELECT nspacl::text[] FROM pg_namespace WHERE nspname = $1", postgis
        )
        await admin.execute(f'REVOKE USAGE ON SCHEMA "{postgis}" FROM PUBLIC')
        try:
            await admin.execute(f"SELECT {S}.goat_job_grants($1)", GROUP)
            assert await goat_job_login.fetchval("SELECT current_user") == GROUP
            point = await goat_job_login.fetchval(
                "SELECT ST_AsText(ST_GeomFromText('POINT(1 1)', 4326))"
            )
            assert point == "POINT(1 1)"
            assert await admin.fetchval(
                "SELECT has_schema_privilege($1, $2, 'USAGE')", GROUP, postgis
            )
            assert await admin.fetchval(
                "SELECT has_function_privilege($1, $2, 'EXECUTE')",
                GROUP,
                f'"{postgis}".st_geomfromtext(text, integer)',
            )
            # USAGE only: the role still creates nothing there.
            assert not await admin.fetchval(
                "SELECT has_schema_privilege($1, $2, 'CREATE')", GROUP, postgis
            )
        finally:
            await admin.execute(f'GRANT USAGE ON SCHEMA "{postgis}" TO PUBLIC')
        restored = await admin.fetchval(
            "SELECT nspacl::text[] FROM pg_namespace WHERE nspname = $1", postgis
        )
        # GRANT appends PUBLIC's entry again, so compare entries, not order.
        assert set(restored) == set(acl)
    finally:
        await admin.close()


@pytest.mark.unit
def test_goat_job_grants_runs_on_without_postgis() -> None:
    """Without PostGIS, or with it in the app schema, the run grants no
    other schema and goes on: the lookup only guards one GRANT. Checked on
    the file, since the shared test database cannot drop PostGIS."""
    sql = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "core"
        / "db"
        / "sql"
        / "functions"
        / "connections"
        / "goat_job_grants.sql"
    ).read_text()
    guard = re.search(
        r"WHERE e\.extname = 'postgis';\s*"
        r"IF postgis_schema IS NOT NULL AND postgis_schema <> app_schema THEN\s*"
        r"(?P<body>.*?)\s*END IF;",
        sql,
        re.DOTALL,
    )
    assert guard is not None
    assert guard["body"] == (
        "EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', postgis_schema, role_name);"
    )
