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

# A refusal on this object, as opposed to "permission denied for schema",
# which a missing USAGE would raise for every object alike.
DENIED = "permission denied for table {}$"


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
    """A table no job reads is not readable, whatever it holds (a public
    project's password, invitations, the credit ledger)."""
    readable = set(WRITES) | set(READS_ONLY)
    for table in await _app_tables(goat_job_login):
        allowed = await goat_job_login.fetchval(
            "SELECT has_any_column_privilege($1, $2, 'SELECT')",
            GROUP,
            f'{S}."{table}"',
        )
        assert allowed is (table in readable), table
    for table in ("project_public", "invitation", "credit_usage", "system_setting"):
        await _refused(goat_job_login, f"SELECT * FROM {S}.{table}", table)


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
        "CREATE TABLE public.job_made (x int)",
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
    owned = await goat_job_login.fetchval(
        "SELECT (SELECT count(*) FROM pg_class WHERE relowner = $1::regrole) "
        "+ (SELECT count(*) FROM pg_proc WHERE proowner = $1::regrole)",
        GROUP,
    )
    assert owned == 0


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
