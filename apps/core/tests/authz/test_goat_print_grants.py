"""What `customer.goat_print_grants()` gives the print worker's own login
(`goat_print`): what the thumbnail task reads and writes, nothing more. The print worker renders user-made maps in a headless browser,
so its login reads the tables the thumbnail queries read (`connection` to the
columns named, never the sign-in), writes `thumbnail_url` of a layer, a
project and a bundle, creates nothing and runs no function as its owner.

The last test runs the thumbnail task's own queries and its write as the
role, against core's whole schema: a table or column the task
starts to read without a grant here fails it, as the missing grant on
`connection_layer` failed every thumbnail on a cluster whose print login held
only hand-made grants.

Roles are cluster-wide, so the test never creates `goat_print`. It creates a
throwaway login `goat_print_test_<pid>`, passes its name to the function and
drops it in teardown. The lake is kept out, as in test_goat_job_grants.py: the
shared test database may hold another run's `ducklake` schema.
"""

import os
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from core.core.config import settings
from core.db.models._link_model import BundleLayerLink, LayerProjectLink
from core.db.models.folder import Folder
from core.db.models.layer import Layer
from core.db.models.organization import Organization
from core.db.models.project import Project
from core.db.models.user import User
from core.db.sql.init_triggers import init_triggers
from goatlib.tasks.generate_thumbnails import ThumbnailGeneratorTask
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TEST_ASSISTANT_SCHEMA

S = settings.SCHEMA
ROLE = f"goat_print_test_{os.getpid()}"
NO_LAKE = f"{ROLE}_no_lake"

# What the thumbnail queries read, mirrored here so a change to either side
# fails this test.
READS = (
    "bundle",
    "bundle_layer",
    "connection_layer",
    "layer",
    "layer_project",
    "layer_project_group",
    "layer_style",
    "project",
    "user_project",
)
CONNECTION_READ = (
    "id",
    "parent_id",
    "kind",
    "status",
    "name",
    "delivery",
    "allow_public",
    "deleted_at",
)
THUMBNAIL_WRITES = ("bundle", "layer", "project")


def _server() -> dict[str, object]:
    return {
        "host": settings.POSTGRES_SERVER,
        "port": settings.POSTGRES_PORT,
        "database": settings.POSTGRES_DB,
    }


async def _superuser() -> asyncpg.Connection:
    return await asyncpg.connect(
        **_server(), user=settings.POSTGRES_USER, password=settings.POSTGRES_PASSWORD
    )


async def _grant(admin: asyncpg.Connection, role: str = ROLE) -> None:
    await admin.execute(f"SELECT {S}.goat_print_grants($1, $2)", role, NO_LAKE)


async def _drop_role(admin: asyncpg.Connection) -> None:
    if await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ROLE):
        await admin.execute(f"DROP OWNED BY {ROLE}")
        await admin.execute(f"DROP ROLE {ROLE}")


@pytest.fixture
async def print_login() -> AsyncIterator[asyncpg.Connection]:
    """A connection as the print worker's login, after `goat_print_grants`
    ran for it (twice: it is idempotent)."""
    password = secrets.token_urlsafe(24)
    admin = await _superuser()
    try:
        await _drop_role(admin)
        await admin.execute(f"CREATE ROLE {ROLE} LOGIN PASSWORD '{password}'")
        await _grant(admin)
        await _grant(admin)
        login = await asyncpg.connect(**_server(), user=ROLE, password=password)
        try:
            yield login
        finally:
            await login.close()
    finally:
        try:
            await _drop_role(admin)
        finally:
            await admin.close()


async def _app_tables(con: asyncpg.Connection) -> list[str]:
    rows = await con.fetch(
        "SELECT relname FROM pg_class WHERE relnamespace = $1::regnamespace "
        "AND relkind IN ('r', 'p', 'v', 'm') ORDER BY relname",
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


async def test_reads_what_thumbnails_read_and_nothing_else(
    print_login: asyncpg.Connection,
) -> None:
    tables = await _app_tables(print_login)
    assert set(READS) | {"connection"} <= set(tables)
    for table in tables:
        readable = await print_login.fetchval(
            "SELECT has_table_privilege($1, $2, 'SELECT')", ROLE, f'{S}."{table}"'
        )
        assert readable is (table in READS), table
    for column in await _columns(print_login, "connection"):
        readable = await print_login.fetchval(
            "SELECT has_column_privilege($1, $2, $3, 'SELECT')",
            ROLE,
            f"{S}.connection",
            column,
        )
        assert readable is (column in CONNECTION_READ), column


async def test_writes_only_the_thumbnail_url(print_login: asyncpg.Connection) -> None:
    for table in await _app_tables(print_login):
        relation = f'{S}."{table}"'
        assert not await print_login.fetchval(
            "SELECT has_table_privilege($1, $2, "
            "'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')",
            ROLE,
            relation,
        ), table
        assert not await print_login.fetchval(
            "SELECT has_any_column_privilege($1, $2, 'INSERT, REFERENCES')",
            ROLE,
            relation,
        ), table
    writable = await print_login.fetch(
        "SELECT c.relname, a.attname FROM pg_class c "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 "
        "AND NOT a.attisdropped "
        "WHERE c.relnamespace = $1::regnamespace AND c.relkind IN ('r', 'p') "
        "AND has_column_privilege($2, c.oid, a.attnum, 'UPDATE')",
        S,
        ROLE,
    )
    assert {(r["relname"], r["attname"]) for r in writable} == {
        (table, "thumbnail_url") for table in THUMBNAIL_WRITES
    }
    sequences = await print_login.fetch(
        "SELECT c.oid::regclass::text AS name FROM pg_class c "
        "WHERE c.relnamespace = $1::regnamespace "
        "AND CASE WHEN c.relkind = 'S' "
        "THEN has_sequence_privilege($2, c.oid, 'USAGE, SELECT, UPDATE') END",
        S,
        ROLE,
    )
    assert sequences == []


async def test_creates_nothing_and_runs_nothing_as_the_owner(
    print_login: asyncpg.Connection,
) -> None:
    """No CREATE on the app schema, nothing of the assistant's schema, and
    no SECURITY DEFINER function of the app schema (the counting triggers'
    included, installed first as a deploy does), nor the grant function."""
    await init_triggers()
    assert not await print_login.fetchval(
        "SELECT has_schema_privilege($1, $2, 'CREATE')", ROLE, S
    )
    assert not await print_login.fetchval(
        "SELECT has_schema_privilege($1, $2, 'USAGE')", ROLE, TEST_ASSISTANT_SCHEMA
    )
    runnable = await print_login.fetch(
        "SELECT p.oid::regprocedure::text AS signature FROM pg_proc p "
        "WHERE p.pronamespace = $1::regnamespace "
        "AND (p.prosecdef OR p.proname = 'goat_print_grants') "
        "AND has_function_privilege($2, p.oid, 'EXECUTE')",
        S,
        ROLE,
    )
    assert runnable == []


async def test_never_reads_a_sign_in(print_login: asyncpg.Connection) -> None:
    for refused in (
        f"SELECT secret_encrypted FROM {S}.connection",
        f"SELECT secret_hint FROM {S}.connection",
        f"SELECT * FROM {S}.connection",
        f"SELECT * FROM {S}.connection_job_grant",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await print_login.fetch(refused)
    await print_login.fetch(f"SELECT id, name, kind FROM {S}.connection")


async def test_each_run_takes_back_what_the_list_does_not_name(
    print_login: asyncpg.Connection,
) -> None:
    """A grant made by hand is gone after the next run: the role holds the
    list and nothing else."""
    admin = await _superuser()
    try:
        await admin.execute(f'GRANT SELECT ON {S}."user" TO {ROLE}')
        await admin.execute(f"GRANT INSERT ON {S}.layer TO {ROLE}")
        await admin.execute(f"GRANT CREATE ON SCHEMA {S} TO {ROLE}")
        await _grant(admin)
    finally:
        await admin.close()
    assert not await print_login.fetchval(
        "SELECT has_table_privilege($1, $2, 'SELECT')", ROLE, f'{S}."user"'
    )
    assert not await print_login.fetchval(
        "SELECT has_table_privilege($1, $2, 'INSERT')", ROLE, f"{S}.layer"
    )
    assert not await print_login.fetchval(
        "SELECT has_schema_privilege($1, $2, 'CREATE')", ROLE, S
    )


async def test_does_nothing_without_the_role() -> None:
    admin = await _superuser()
    try:
        await _grant(admin, role=f"{ROLE}_absent")
    finally:
        await admin.close()


async def test_a_name_the_schema_lost_fails_the_run(
    print_login: asyncpg.Connection,
) -> None:
    """The schema is complete when a deploy runs the function, so a table or
    column its list names and the schema no longer has means the list is
    stale: the run fails instead of leaving thumbnails without the grant."""
    admin = await _superuser()
    try:
        for change, error in (
            (
                f"ALTER TABLE {S}.bundle_layer RENAME TO bundle_layer_gone",
                asyncpg.UndefinedTableError,
            ),
            (
                f"ALTER TABLE {S}.connection RENAME COLUMN delivery TO delivery_gone",
                asyncpg.UndefinedColumnError,
            ),
        ):
            renamed = admin.transaction()
            await renamed.start()
            try:
                await admin.execute(change)
                with pytest.raises(error):
                    await _grant(admin)
            finally:
                await renamed.rollback()
    finally:
        await admin.close()
    # Rolled back: the role still holds its grants.
    await print_login.fetch(f"SELECT 1 FROM {S}.bundle_layer LIMIT 1")


class _InTestSchema:
    """The thumbnail task's connection, on the test schema: its queries name
    `customer.`, as they do on every deployment."""

    def __init__(self, con: asyncpg.Connection) -> None:
        self._con = con

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("customer.", f"{S}.")

    async def fetch(self, sql: str, *args: Any) -> list[asyncpg.Record]:
        return await self._con.fetch(self._sql(sql), *args)

    async def execute(self, sql: str, *args: Any) -> str:
        return await self._con.execute(self._sql(sql), *args)


class _Pool:
    def __init__(self, con: asyncpg.Connection) -> None:
        self._con = con

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[_InTestSchema]:
        yield _InTestSchema(self._con)


async def test_the_thumbnail_task_runs_as_the_print_login(
    db_session: AsyncSession,
    print_login: asyncpg.Connection,
    make_user: Callable[..., Awaitable[User]],
    make_org: Callable[[], Awaitable[Organization]],
    make_folder: Callable[..., Awaitable[Folder]],
    make_layer: Callable[..., Awaitable[Layer]],
    make_project: Callable[..., Awaitable[Project]],
) -> None:
    """A project with a layer of a saved connection (a service of an OGC
    services entry), a feature layer, a table layer and a bundle: each is
    found, its connection read, and its thumbnail written, as the print
    login. The counting triggers are installed first, as a deploy does, so
    the layer write fires them as that login."""
    await init_triggers()
    org = await make_org()
    owner = await make_user(org.id)
    folder = await make_folder(owner, "Thumbnails")
    project = await make_project(owner, folder)
    linked = await make_layer(owner, folder)
    table = await make_layer(owner, folder)
    member = await make_layer(owner, folder)
    db_session.add(
        LayerProjectLink(
            project_id=project.id, layer_id=linked.id, name=linked.name, order=0
        )
    )
    await db_session.flush()
    entry, service = uuid4(), uuid4()
    await db_session.execute(
        text(
            f"INSERT INTO {S}.connection (id, name, kind, url, delivery, auth_kind, "
            "secret_encrypted, updated_at) VALUES (:id, 'Server', 'ogc', "
            "'https://geo.example.org/ows', 'server', 'basic', 'sealed', now())"
        ),
        {"id": entry},
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.connection (id, name, kind, url, delivery, parent_id, "
            "updated_at) VALUES (:id, 'Service', 'wms', "
            "'https://geo.example.org/wms', 'server', :entry, now())"
        ),
        {"id": service, "entry": entry},
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource) "
            'VALUES (:layer, :service, \'{"name": "roads"}\'::jsonb)'
        ),
        {"layer": linked.id, "service": service},
    )
    await db_session.execute(
        text(f"UPDATE {S}.layer SET type = 'table' WHERE id = :id"), {"id": table.id}
    )
    bundle = UUID(
        str(
            (
                await db_session.execute(
                    text(
                        f"INSERT INTO {S}.bundle (id, name, user_id, folder_id, "
                        "space_id, bundle_type, status, updated_at) VALUES "
                        "(gen_random_uuid(), 'A network', :u, :f, :s, "
                        "'street_network', 'ready', now()) RETURNING id"
                    ),
                    {"u": owner.id, "f": folder.id, "s": member.space_id},
                )
            ).scalar_one()
        )
    )
    db_session.add(BundleLayerLink(bundle_id=bundle, layer_id=member.id, role="edges"))
    await db_session.commit()

    task = ThumbnailGeneratorTask()
    task._pg_pool = _Pool(print_login)
    try:
        projects = await task._fetch_projects_to_update(
            5, project_ids=[str(project.id)]
        )
        layers = await task._fetch_layers_to_update(5, layer_ids=[str(linked.id)])
        tables = await task._fetch_table_layers_to_update(5, layer_ids=[str(table.id)])
        bundles = await task._fetch_bundles_to_update(5, bundle_ids=[str(bundle)])

        assert [p.id for p in projects] == [project.id]
        [drawn] = projects[0].layers
        assert drawn["connection"]["id"] == str(service)
        assert drawn["connection"]["name"] == "Server"
        assert drawn["connection_state"] == "ok"
        assert [layer.id for layer in layers] == [linked.id]
        assert layers[0].layers[0]["connection"]["kind"] == "wms"
        assert [t.id for t in tables] == [table.id]
        assert [b.id for b in bundles] == [bundle]

        # The scheduled run's queries: everything changed since a moment ago.
        since = datetime.now(timezone.utc) - timedelta(hours=1)
        scheduled = [
            await task._fetch_projects_to_update(50, since=since),
            await task._fetch_layers_to_update(50, since=since),
            await task._fetch_table_layers_to_update(50, since=since),
            await task._fetch_bundles_to_update(50, since=since),
        ]
        for found, expected in zip(
            scheduled, (project.id, linked.id, table.id, bundle), strict=True
        ):
            assert expected in {item.id for item in found}

        written = {
            "project": project.id,
            "layer": linked.id,
            "bundle": bundle,
        }
        for kind, item_id in written.items():
            await task._update_thumbnail_url(  # type: ignore[arg-type]
                kind, item_id, f"thumbnails/{kind}s/{item_id}_abc.png"
            )
    finally:
        task._pg_pool = None
        await db_session.execute(
            text(f"DELETE FROM {S}.connection_layer WHERE layer_id = :l"),
            {"l": linked.id},
        )
        await db_session.execute(
            text(f"DELETE FROM {S}.connection WHERE id IN (:s, :e)"),
            {"s": service, "e": entry},
        )
        await db_session.commit()

    for kind, item_id in written.items():
        url = (
            await db_session.execute(
                text(f"SELECT thumbnail_url FROM {S}.{kind} WHERE id = :id"),
                {"id": item_id},
            )
        ).scalar_one()
        assert url == f"thumbnails/{kind}s/{item_id}_abc.png", kind
