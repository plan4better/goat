"""What the print worker's database login can do with DuckLake's catalog.

The print worker's own login is ``goat_print``, whose grants come from core's ``customer.goat_print_grants()``. Core's
``tests/authz/test_goat_print_grants.py`` pins the app schema side on core's
whole schema and keeps the lake out; this file pins the lake side on a real
catalog. A table layer's thumbnail reads the layer's first rows through a
read-only DuckLake attach as that login (``ThumbnailGeneratorTask
._table_preview``): the login finds the layer's table, describes and reads
it, also a table the owner wrote after the grants ran, and writes nothing to
the catalog and creates nothing in its schema.

Roles are cluster-wide, so the test never creates ``goat_print``. It creates
throwaway roles and drops them all: ``goat_print_test_<pid>`` (the print
login) and ``goat_print_test_<pid>_owner`` (stands for the app's database user, which
owns the schemas in production).

Runs in the ``goat_unittest`` database only, with the repository's ``.env``
in the environment (a superuser in POSTGRES_USER creates the roles):
    uv run --no-sync pytest tests/integration/test_print_login_privileges.py -m integration -v
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import asyncpg
import pytest
from goatlib.storage import BaseDuckLakeManager
from goatlib.tasks.generate_thumbnails import (
    TABLE_THUMBNAIL_MAX_ROWS,
    ItemToProcess,
    ThumbnailGeneratorTask,
)
from goatlib.utils.layer import layer_id_to_table_name

pytestmark = pytest.mark.integration

DATABASE = "goat_unittest"
PID = os.getpid()
LOGIN = f"goat_print_test_{PID}"
OWNER = f"{LOGIN}_owner"
SCHEMA = f"{LOGIN}_customer"
LAKE = f"{LOGIN}_lake"

# core's function, installed into the scratch app schema as the installers do
# (they rewrite the literal `customer.` to the schema).
GRANTS_SQL = (
    Path(__file__).resolve().parents[5]
    / "apps"
    / "core"
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "print"
    / "goat_print_grants.sql"
)

DENIED = "permission denied for"

# The app tables goat_print_grants() names, as stubs with the columns it
# grants by name: the function fails on a name the schema does not have.
_APP_TABLES = [
    f"CREATE TABLE {SCHEMA}.{table} ({columns})"
    for table, columns in {
        "layer": "id uuid PRIMARY KEY, thumbnail_url text",
        "project": "id uuid PRIMARY KEY, thumbnail_url text",
        "bundle": "id uuid PRIMARY KEY, thumbnail_url text",
        "user_project": "id int",
        "layer_project": "id int",
        "layer_project_group": "id int",
        "layer_style": "id int",
        "bundle_layer": "id int",
        "connection_layer": "layer_id uuid",
        "connection": (
            "id uuid, parent_id uuid, kind text, status text, name text, "
            "delivery text, allow_public boolean, deleted_at timestamptz, "
            "secret_encrypted text, secret_hint jsonb"
        ),
        "connection_job_grant": "id uuid",
    }.items()
]


def _server() -> dict[str, Any]:
    return {
        "host": os.getenv("POSTGRES_SERVER", "localhost"),
        "port": int(os.getenv("POSTGRES_PORT", "5432")),
        "database": DATABASE,
    }


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@dataclass(frozen=True)
class Login:
    user: str
    password: str

    def connect_args(self) -> dict[str, Any]:
        return {**_server(), "user": self.user, "password": self.password}

    def uri(self) -> str:
        s = _server()
        return (
            f"postgresql://{self.user}:{quote(self.password, safe='')}@"
            f"{s['host']}:{s['port']}/{DATABASE}"
        )


SUPERUSER = Login(
    os.getenv("POSTGRES_USER", "postgres"), os.getenv("POSTGRES_PASSWORD", "postgres")
)


async def _execute(login: Login, *statements: str) -> None:
    con = await asyncpg.connect(**login.connect_args())
    try:
        for statement in statements:
            await con.execute(statement)
    finally:
        await con.close()


async def _fetch(login: Login, sql: str, *args: Any) -> list[asyncpg.Record]:
    con = await asyncpg.connect(**login.connect_args())
    try:
        return await con.fetch(sql, *args)
    finally:
        await con.close()


def owner_lake(owner: Login, lake_path: Path) -> BaseDuckLakeManager:
    """A read-write attach as the owner, as geoapi, core and processes write."""
    manager = BaseDuckLakeManager(read_only=False)
    manager.init_from_params(
        postgres_uri=owner.uri(), storage_path=str(lake_path), catalog_schema=LAKE
    )
    return manager


def write_table(owner: Login, lake_path: Path, layer_id: str, rows: int) -> None:
    manager = owner_lake(owner, lake_path)
    try:
        manager.execute(
            f"CREATE TABLE lake.main.{layer_id_to_table_name(layer_id)} AS "
            f"SELECT range AS id, 'site ' || range AS name FROM range({rows})"
        )
    finally:
        manager.close()


def print_task(login: Login, lake_path: Path) -> ThumbnailGeneratorTask:
    """The thumbnail task with the print login's settings, as the print worker
    runs it: its own DuckLake manager, read only."""
    task = ThumbnailGeneratorTask()
    task.settings = SimpleNamespace(
        ducklake_postgres_uri=login.uri(),
        ducklake_data_dir=str(lake_path),
        ducklake_catalog_schema=LAKE,
        s3_endpoint_url=None,
        s3_access_key_id=None,
        s3_secret_access_key=None,
    )
    return task


def table_item(layer_id: str) -> ItemToProcess:
    return ItemToProcess(
        type="layer",
        id=uuid.UUID(layer_id),
        updated_at=datetime.now(timezone.utc),
        old_thumbnail_url=None,
        layer_type="table",
    )


@dataclass(frozen=True)
class World:
    owner: Login
    login: Login
    lake_path: Path
    before: str
    after: str


async def _teardown() -> None:
    con = await asyncpg.connect(**SUPERUSER.connect_args())
    try:
        for schema in (SCHEMA, LAKE):
            await con.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        for role in (LOGIN, OWNER):
            if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
                await con.execute(f"DROP OWNED BY {role} CASCADE")
                await con.execute(f"DROP ROLE {role}")
    finally:
        await con.close()


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    """The owner's catalog with one table layer, the grants run for the login,
    then a second table layer the owner wrote afterwards."""
    try:
        _run(_fetch(SUPERUSER, "SELECT 1"))
    except (OSError, asyncpg.PostgresError) as error:
        if os.getenv("CI"):
            pytest.fail(f"PostgreSQL not reachable: {error}")
        pytest.skip(f"PostgreSQL not reachable: {error}")
    owner = Login(OWNER, secrets.token_urlsafe(24))
    login = Login(LOGIN, secrets.token_urlsafe(24))
    lake_path = tmp_path_factory.mktemp("lake")
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    try:
        _run(_teardown())
        _run(
            _execute(
                SUPERUSER,
                f"CREATE ROLE {OWNER} LOGIN NOSUPERUSER NOCREATEROLE "
                f"PASSWORD '{owner.password}'",
                f"GRANT CREATE ON DATABASE {DATABASE} TO {OWNER}",
                f"CREATE ROLE {LOGIN} LOGIN PASSWORD '{login.password}'",
            )
        )
        _run(
            _execute(
                owner,
                f"CREATE SCHEMA {SCHEMA}",
                *_APP_TABLES,
                GRANTS_SQL.read_text().replace("customer.", f"{SCHEMA}."),
            )
        )
        write_table(owner, lake_path, before, rows=40)
        _run(_execute(owner, f"SELECT {SCHEMA}.goat_print_grants('{LOGIN}', '{LAKE}')"))
        write_table(owner, lake_path, after, rows=3)
        yield World(owner, login, lake_path, before, after)
    finally:
        _run(_teardown())


def test_the_print_login_reads_a_table_layers_preview(world: World) -> None:
    task = print_task(world.login, world.lake_path)
    try:
        for layer_id, rows in ((world.before, 40), (world.after, 3)):
            preview = task._table_preview(table_item(layer_id))
            assert preview is not None, layer_id
            columns, read = preview
            assert columns == ["id", "name"]
            assert len(read) == min(rows, TABLE_THUMBNAIL_MAX_ROWS)
    finally:
        task._close_ducklake()


def test_the_print_login_reads_every_catalog_table_and_writes_none(
    world: World,
) -> None:
    """The catalog's tables, those the owner's writes created after the
    grants ran included, are readable and nothing more."""
    tables = _run(
        _fetch(
            SUPERUSER,
            "SELECT tablename FROM pg_tables WHERE schemaname = $1 ORDER BY 1",
            LAKE,
        )
    )
    assert tables
    for row in tables:
        relation = f'{LAKE}."{row["tablename"]}"'
        privileges = _run(
            _fetch(
                SUPERUSER,
                "SELECT has_table_privilege($1, $2, 'SELECT') AS reads, "
                "has_table_privilege($1, $2, 'INSERT, UPDATE, DELETE, TRUNCATE') "
                "AS writes",
                LOGIN,
                relation,
            )
        )[0]
        assert (privileges["reads"], privileges["writes"]) == (True, False), relation


def test_the_print_login_creates_nothing_in_the_lake(world: World) -> None:
    for refused in (
        f"CREATE TABLE {LAKE}.planted (i int)",
        f"INSERT INTO {LAKE}.ducklake_metadata (key, value) VALUES ('data_path', '/')",
        f"DELETE FROM {LAKE}.ducklake_snapshot",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED):
            _run(_execute(world.login, refused))


def test_the_print_login_writes_only_a_thumbnail_url(world: World) -> None:
    layer = uuid.uuid4()
    _run(_execute(world.owner, f"INSERT INTO {SCHEMA}.layer VALUES ('{layer}', NULL)"))
    _run(
        _execute(
            world.login,
            f"UPDATE {SCHEMA}.layer SET thumbnail_url = 'thumbnails/x.png' "
            f"WHERE id = '{layer}'",
        )
    )
    for refused in (
        f"UPDATE {SCHEMA}.layer SET id = gen_random_uuid() WHERE id = '{layer}'",
        f"DELETE FROM {SCHEMA}.layer",
        f"INSERT INTO {SCHEMA}.layer VALUES (gen_random_uuid(), NULL)",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match=DENIED):
            _run(_execute(world.login, refused))
