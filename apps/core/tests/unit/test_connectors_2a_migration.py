"""Migrations 0028 and 0029: keep updated, job grants and OGC service entries
(connectors phase 2 spec section 7).

0028 adds the columns a connection and a connection layer need for parents,
schedules and refresh state, the refresh log, the sealed job grants and the
connector requests, and installs the two SQL functions jobs use:
``goat_job_grants`` (what the job group may touch) and ``connection_child``
(an OGC service entry's child of one kind). 0029 marks every phase 1 WFS copy
as updated and copies ``described_at`` to ``reached_at``.

Each test runs the revisions on a scratch schema: the tables 0027 reads, as
small as its statements allow (the world of its own test), then 0026 and 0027,
then the revision under test. A fresh database gets the same tables from the
models (``init``), so the revision builds exactly what the models declare."""

import importlib.util
import json
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import psycopg.errors
import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from core.db.models import connection as models
from core.db.session import session_manager
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection
from tests.unit.test_connection_backfill_migration import WORLD

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
BEFORE = ("0026_connections", "0027_connection_backfill")

#: Every table 0028 creates or changes, with the model it must match.
MODELS = {
    "connection": models.Connection,
    "connection_layer": models.ConnectionLayer,
    "connection_refresh_run": models.ConnectionRefreshRun,
    "connection_job_grant": models.ConnectionJobGrant,
    "child_job_parent": models.ChildJobParent,
    "connector_request": models.ConnectorRequest,
}
NEW_TABLES = {
    "connection_refresh_run",
    "connection_job_grant",
    "child_job_parent",
    "connector_request",
}
NEW_CONNECTION_COLUMNS = {"parent_id", "default_schedule", "reached_at"}
NEW_LAYER_COLUMNS = {
    "schedule_freq",
    "schedule_time",
    "schedule_weekday",
    "schedule_monthday",
    "schedule_tz",
    "next_refresh_at",
    "refresh_status",
    "failure_count",
    "last_refresh_at",
    "last_success_at",
    "review",
    "source_version",
    "waive_check",
}

T0 = datetime(2025, 3, 1, 9, 0, tzinfo=UTC)
T1 = datetime(2025, 6, 1, 12, 30, tzinfo=UTC)


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"m{path.stem[:4]}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _step(module: ModuleType, step: str) -> Callable[[sa.Connection], None]:
    def run(connection: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(module, step)()

    return run


def _type(column_type: Any) -> str:
    return str(column_type.compile(dialect=postgresql.dialect()))


def _shape(inspector: sa.Inspector, table: str, schema: str) -> dict[str, Any]:
    """What `alembic check` compares, read back from the database, and the
    names of the table's CHECK constraints."""
    return {
        "columns": {
            c["name"]: (_type(c["type"]), c["nullable"], c["default"] is not None)
            for c in inspector.get_columns(table, schema)
        },
        "primary_key": set(
            inspector.get_pk_constraint(table, schema)["constrained_columns"]
        ),
        "indexes": {
            (ix["name"], tuple(ix["column_names"]), bool(ix["unique"]))
            for ix in inspector.get_indexes(table, schema)
        },
        "foreign_keys": {
            (
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                (fk.get("options") or {}).get("ondelete"),
            )
            for fk in inspector.get_foreign_keys(table, schema)
        },
        "checks": {c["name"] for c in inspector.get_check_constraints(table, schema)},
    }


def _model_shape(table: sa.Table) -> dict[str, Any]:
    """The same, as the model declares it."""
    return {
        "columns": {
            c.name: (_type(c.type), c.nullable, c.server_default is not None)
            for c in table.columns
        },
        "primary_key": {c.name for c in table.primary_key},
        "indexes": {
            (ix.name, tuple(c.name for c in ix.columns), bool(ix.unique))
            for ix in table.indexes
        },
        "foreign_keys": {
            (
                (fk.parent.name,),
                fk.target_fullname.split(".")[-2],
                fk.ondelete,
            )
            for fk in table.foreign_keys
        },
        "checks": {
            c.name for c in table.constraints if isinstance(c, sa.CheckConstraint)
        },
    }


@dataclass
class Scratch:
    connection: AsyncConnection
    m0028: ModuleType
    m0029: ModuleType
    schema: str

    async def run(self, sql: str, **params: Any) -> Any:
        return await self.connection.execute(sa.text(sql.format(s=self.schema)), params)

    async def step(self, module: ModuleType, step: str) -> None:
        await self.connection.run_sync(_step(module, step))

    async def shape(self, table: str) -> dict[str, Any]:
        return await self.connection.run_sync(
            lambda c: _shape(sa.inspect(c), table, self.schema)
        )

    async def owner(self) -> tuple[UUID, UUID, UUID]:
        """A user, a space and a folder in it."""
        user, space = uuid4(), uuid4()
        await self.run('INSERT INTO "{s}"."user" VALUES (:id)', id=user)
        await self.run('INSERT INTO "{s}".space VALUES (:id)', id=space)
        folder = (
            await self.run(
                'INSERT INTO "{s}".folder (name, space_id, user_id, updated_at) '
                "VALUES ('home', :space, :user, now()) RETURNING id",
                space=space,
                user=user,
            )
        ).scalar_one()
        return user, space, folder

    async def connection_row(
        self,
        *,
        kind: str = "wms",
        url: str = "https://geo.example.org/geoserver/wms",
        owner: tuple[UUID, UUID, UUID] | None = None,
        parent: UUID | None = None,
        config: str = "{}",
        delivery: str = "browser",
        described_at: datetime | None = None,
    ) -> UUID:
        user, space, folder = owner or (None, None, None)
        columns = "name, kind, url, config, delivery, user_id, space_id, folder_id"
        columns += ", described_at, updated_at"
        values = (
            "'Example', :kind, :url, CAST(:config AS jsonb), :delivery, :user, "
            ":space, :folder, :described_at, now()"
        )
        if parent is not None:
            columns += ", parent_id"
            values += ", :parent"
        return (
            await self.run(
                f'INSERT INTO "{{s}}".connection ({columns}) VALUES ({values}) '
                "RETURNING id",
                kind=kind,
                url=url,
                config=config,
                delivery=delivery,
                user=user,
                space=space,
                folder=folder,
                described_at=described_at,
                parent=parent,
            )
        ).scalar_one()

    async def layer(
        self, *, type: str = "feature", data_type: str | None = "wfs", updated=T0
    ) -> UUID:
        layer_id = uuid4()
        await self.run(
            'INSERT INTO "{s}".layer (id, type, data_type, created_at, updated_at) '
            "VALUES (:id, :type, :data_type, :created, :updated)",
            id=layer_id,
            type=type,
            data_type=data_type,
            created=T0,
            updated=updated,
        )
        return layer_id

    async def link(self, layer: UUID, connection: UUID) -> None:
        await self.run(
            'INSERT INTO "{s}".connection_layer (layer_id, connection_id, resource) '
            "VALUES (:layer, :connection, '{{}}'::jsonb)",
            layer=layer,
            connection=connection,
        )


@pytest.fixture
async def scratch() -> AsyncIterator[Scratch]:
    """0026 and 0027 applied to a scratch schema holding 0027's world, with
    0028 and 0029 loaded and pointed at it."""
    before = [_load(VERSIONS / f"{name}.py") for name in BEFORE]
    m0028 = _load(VERSIONS / "0028_connectors_2a.py")
    m0029 = _load(VERSIONS / "0029_connectors_2a_data.py")
    schema = f"migration_0028_{os.getpid()}"
    for module in (*before, m0028, m0029):
        module.S = schema
    async with session_manager.connect() as connection:
        # 0028 runs goat_job_grants(), which works on DuckLake's catalog
        # schema when it exists; the shared test database may hold one from
        # another run, so name one that does not.
        await connection.execute(
            sa.text(
                "SET goat.ducklake_catalog_schema = "
                f"'migration_0028_{os.getpid()}_no_lake'"
            )
        )
        await connection.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
        try:
            for statement in WORLD:
                await connection.execute(sa.text(statement.format(s=schema)))
            for module in before:
                await connection.run_sync(_step(module, "upgrade"))
            yield Scratch(connection, m0028, m0029, schema)
        finally:
            await connection.execute(
                sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            )


@pytest.mark.unit
def test_revisions_follow_the_backfill() -> None:
    m0028 = _load(VERSIONS / "0028_connectors_2a.py")
    m0029 = _load(VERSIONS / "0029_connectors_2a_data.py")
    assert (m0028.revision, m0028.down_revision) == (
        "0028_connectors_2a",
        "0027_connection_backfill",
    )
    assert (m0029.revision, m0029.down_revision) == (
        "0029_connectors_2a_data",
        "0028_connectors_2a",
    )
    m0030 = _load(VERSIONS / "0030_job_grants_postgis.py")
    assert (m0030.revision, m0030.down_revision) == (
        "0030_job_grants_postgis",
        "0029_connectors_2a_data",
    )


async def test_upgrade_matches_models(scratch: Scratch) -> None:
    """A second upgrade changes nothing, and every table 0028 creates or
    changes matches its model column for column, index for index, check for
    check, so a fresh database and a migrated one are the same."""
    await scratch.step(scratch.m0028, "upgrade")
    await scratch.step(scratch.m0028, "upgrade")

    for name, model in MODELS.items():
        assert await scratch.shape(name) == _model_shape(model.__table__), name

    connection = (await scratch.shape("connection"))["columns"]
    assert connection["parent_id"] == ("UUID", True, False)
    assert connection["default_schedule"] == ("JSONB", True, False)
    assert connection["reached_at"] == ("TIMESTAMP WITH TIME ZONE", True, False)
    layer = (await scratch.shape("connection_layer"))["columns"]
    assert layer["schedule_freq"] == ("TEXT", False, True)
    assert layer["schedule_time"] == ("TIME WITHOUT TIME ZONE", True, False)
    assert layer["failure_count"] == ("SMALLINT", False, True)
    grant = await scratch.shape("connection_job_grant")
    assert set(grant["columns"]) == {
        "id",
        "connection_id",
        "job_id",
        "ciphertext",
        "expires_at",
    }
    assert grant["columns"]["ciphertext"] == ("BYTEA", False, False)
    parents = (await scratch.shape("child_job_parent"))["columns"]
    assert parents == {
        "job_id": ("TEXT", False, False),
        "script_path": ("TEXT", False, False),
        "user_id": ("UUID", False, False),
        "expires_at": ("TIMESTAMP WITH TIME ZONE", False, False),
    }

    indexes = dict(
        (
            await scratch.run(
                "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = :s",
                s=scratch.schema,
            )
        ).all()
    )
    assert indexes["ix_connection_layer_due"].endswith(
        "WHERE (next_refresh_at IS NOT NULL)"
    )
    assert indexes["ux_connection_refresh_run_running"].endswith(
        "WHERE (outcome = 'running'::text)"
    )
    assert (
        "(connection_id, started_at DESC)"
        in (indexes["ix_connection_refresh_run_connection"])
    )
    assert indexes["ux_connection_parent_kind"].endswith(
        "(parent_id, kind) WHERE (parent_id IS NOT NULL)"
    )


async def test_alembic_check_finds_nothing(scratch: Scratch) -> None:
    """What CI's `alembic check` runs, on the migrated scratch tables: the
    models' copies in the scratch schema produce no upgrade operation."""
    await scratch.step(scratch.m0028, "upgrade")
    metadata = sa.MetaData()
    for referent in ("user", "space", "folder", "layer"):
        sa.Table(
            referent,
            metadata,
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
            schema=scratch.schema,
        )
    for model in MODELS.values():
        model.__table__.to_metadata(metadata, schema=scratch.schema)

    def include_object(obj: Any, name: str, type_: str, reflected: bool, _: Any):
        table = obj if type_ == "table" else getattr(obj, "table", None)
        return table is None or table.name in MODELS

    def diff(connection: sa.Connection) -> list[Any]:
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                "include_schemas": True,
                "include_object": include_object,
                "include_name": lambda name, type_, _: (
                    type_ != "schema" or name == scratch.schema
                ),
            },
        )
        return compare_metadata(context, metadata)

    assert await scratch.connection.run_sync(diff) == []


async def test_one_running_run_per_layer(scratch: Scratch) -> None:
    await scratch.step(scratch.m0028, "upgrade")
    layer = await scratch.layer()

    async def run(outcome: str) -> None:
        await scratch.run(
            'INSERT INTO "{s}".connection_refresh_run '
            "(layer_id, batch_id, trigger, outcome) "
            "VALUES (:layer, gen_random_uuid(), 'manual', :outcome)",
            layer=layer,
            outcome=outcome,
        )

    await run("ok")
    await run("running")
    with pytest.raises(sa.exc.IntegrityError) as raised:
        await run("running")
    assert isinstance(raised.value.orig, psycopg.errors.UniqueViolation)
    await run("failed")

    row = (
        await scratch.run(
            'SELECT outcome, capped, started_at FROM "{s}".connection_refresh_run '
            "WHERE outcome = 'failed'"
        )
    ).one()
    assert row.capped is False and row.started_at is not None


async def test_schedule_checks(scratch: Scratch) -> None:
    """Only the schedules and states the app offers can be stored."""
    await scratch.step(scratch.m0028, "upgrade")
    layer = await scratch.layer()
    await scratch.link(layer, await scratch.connection_row(kind="wfs"))

    async def update(assignment: str) -> None:
        await scratch.run(
            f'UPDATE "{{s}}".connection_layer SET {assignment} WHERE layer_id = :id',
            id=layer,
        )

    for allowed in (
        "schedule_freq = 'monthly', schedule_monthday = 28",
        "schedule_freq = 'weekly', schedule_weekday = 7",
        "schedule_freq = 'daily', schedule_time = '18:00'",
        "refresh_status = 'needs_review', waive_check = 'zero_rows'",
    ):
        await update(allowed)
    for refused in (
        "schedule_monthday = 2",
        "schedule_weekday = 0",
        "schedule_time = '07:00'",
        "schedule_freq = 'yearly'",
        "refresh_status = 'broken'",
        "waive_check = 'geometry_changed'",
    ):
        with pytest.raises(sa.exc.IntegrityError) as raised:
            await update(refused)
        assert isinstance(raised.value.orig, psycopg.errors.CheckViolation), refused

    row = (
        await scratch.run(
            'SELECT schedule_freq, failure_count FROM "{s}".connection_layer'
        )
    ).one()
    assert (row.schedule_freq, row.failure_count) == ("daily", 0)

    with pytest.raises(sa.exc.IntegrityError):
        await scratch.run(
            'INSERT INTO "{s}".connection_refresh_run '
            "(layer_id, batch_id, trigger, message) "
            "VALUES (:layer, gen_random_uuid(), 'manual', repeat('x', 501))",
            layer=layer,
        )
    with pytest.raises(sa.exc.IntegrityError):
        await scratch.run(
            'INSERT INTO "{s}".connector_request (connector, text) '
            "VALUES ('oracle', repeat('x', 1001))"
        )


async def test_downgrade_refuses_with_children(scratch: Scratch) -> None:
    await scratch.step(scratch.m0028, "upgrade")
    parent = await scratch.connection_row(kind="ogc")
    await scratch.connection_row(kind="wms", parent=parent)

    with pytest.raises(RuntimeError, match="1 OGC service connections"):
        await scratch.step(scratch.m0028, "downgrade")
    assert "parent_id" in (await scratch.shape("connection"))["columns"]


async def test_downgrade_without_children(scratch: Scratch) -> None:
    """The downgrade removes what 0028 added and nothing else, and a second
    one finds nothing to do."""
    before = {
        name: await scratch.shape(name) for name in ("connection", "connection_layer")
    }
    await scratch.step(scratch.m0028, "upgrade")
    await scratch.connection_row(kind="ogc")

    await scratch.step(scratch.m0028, "downgrade")
    await scratch.step(scratch.m0028, "downgrade")

    for name, shape in before.items():
        assert await scratch.shape(name) == shape, name
    tables = await scratch.connection.run_sync(
        lambda c: set(sa.inspect(c).get_table_names(scratch.schema))
    )
    assert not tables & NEW_TABLES
    functions = (
        await scratch.run(
            "SELECT count(*) FROM pg_proc WHERE pronamespace = "
            "CAST(:s AS regnamespace)",
            s=scratch.schema,
        )
    ).scalar_one()
    assert functions == 0


async def test_data_step(scratch: Scratch) -> None:
    """Phase 1 WFS copies count as updated, with their last change as the
    last success; nothing gets a schedule; every connection was last reached
    when it was last described."""
    owner = await scratch.owner()
    wfs = await scratch.connection_row(kind="wfs", owner=owner, described_at=T1)
    wms = await scratch.connection_row(kind="wms", owner=owner)
    copy = await scratch.layer(updated=T0)
    live = await scratch.layer(type="raster", data_type="wms")
    # A layer of a WFS connection that is not a feature layer stays as it is.
    table = await scratch.layer(type="table", data_type=None)
    await scratch.link(copy, wfs)
    await scratch.link(live, wms)
    await scratch.link(table, wfs)

    await scratch.step(scratch.m0028, "upgrade")
    await scratch.step(scratch.m0029, "upgrade")
    await scratch.step(scratch.m0029, "upgrade")

    rows = {
        row.layer_id: row
        for row in await scratch.run(
            "SELECT layer_id, refresh_status, last_success_at, schedule_freq, "
            'next_refresh_at FROM "{s}".connection_layer'
        )
    }
    assert (
        rows[copy].refresh_status,
        rows[copy].last_success_at,
        rows[copy].schedule_freq,
        rows[copy].next_refresh_at,
    ) == ("updated", T0, "off", None)
    assert (rows[live].refresh_status, rows[live].last_success_at) == (None, None)
    assert (rows[table].refresh_status, rows[table].last_success_at) == (None, None)
    reached = dict(
        (await scratch.run('SELECT id, reached_at FROM "{s}".connection')).all()
    )
    assert reached == {wfs: T1, wms: None}

    await scratch.step(scratch.m0029, "downgrade")
    assert (
        await scratch.run(
            'SELECT refresh_status FROM "{s}".connection_layer WHERE layer_id = :id',
            id=copy,
        )
    ).scalar_one() == "updated"


async def test_upgrade_installs_functions(scratch: Scratch) -> None:
    """0028 installs both functions itself: its own upgrade calls one of them,
    and jobs call the other before initial_data has run. When the cluster
    already has the role goat_job, the upgrade's goat_job_grants() run also
    creates its three guard functions; both states are pinned. The downgrade
    drops those with their triggers, as it drops its own functions."""
    await scratch.step(scratch.m0028, "upgrade")
    names = (
        await scratch.run(
            "SELECT proname FROM pg_proc WHERE pronamespace = "
            "CAST(:s AS regnamespace)",
            s=scratch.schema,
        )
    ).scalars()
    role = (
        await scratch.run("SELECT count(*) FROM pg_roles WHERE rolname = 'goat_job'")
    ).scalar_one()
    guards = (
        {"connection_job_guard", "goat_job_path_guard", "goat_job_metadata_guard"}
        if role
        else set()
    )
    assert set(names) == {"goat_job_grants", "connection_child"} | guards


async def test_0030_reapplies_goat_job_grants(scratch: Scratch) -> None:
    """0030 replaces the body 0028 installed with the file's, which grants
    USAGE on the PostGIS schema, and runs it; where the function is not
    installed yet (a fresh database before `initial_data`), it does nothing."""
    m0030 = _load(VERSIONS / "0030_job_grants_postgis.py")
    m0030.S = scratch.schema

    await scratch.step(m0030, "upgrade")
    installed = (
        await scratch.run(
            "SELECT count(*) FROM pg_proc WHERE pronamespace = "
            "CAST(:s AS regnamespace) AND proname = 'goat_job_grants'",
            s=scratch.schema,
        )
    ).scalar_one()
    assert installed == 0

    await scratch.step(scratch.m0028, "upgrade")
    await scratch.run(
        'CREATE OR REPLACE FUNCTION "{s}".goat_job_grants(role_name text '
        "DEFAULT 'goat_job') RETURNS void LANGUAGE plpgsql AS $$ BEGIN END $$"
    )
    await scratch.step(m0030, "upgrade")
    body = (
        await scratch.run(
            "SELECT prosrc FROM pg_proc WHERE oid = CAST(:f AS regprocedure)",
            f=f'"{scratch.schema}".goat_job_grants(text)',
        )
    ).scalar_one()
    assert "e.extname = 'postgis'" in body
    assert "customer." not in body


async def test_0030_downgrade_drops_the_metadata_guard(scratch: Scratch) -> None:
    """The run 0030 makes installs the guard on the catalog's
    ducklake_metadata (here a throwaway role and catalog); the downgrade
    drops the guard's trigger and function, and a second one finds nothing."""
    m0030 = _load(VERSIONS / "0030_job_grants_postgis.py")
    m0030.S = scratch.schema
    role = f"migration_0030_{os.getpid()}"
    lake = f"{scratch.schema}_lake"
    await scratch.step(scratch.m0028, "upgrade")
    await scratch.step(m0030, "upgrade")
    await scratch.run(f'CREATE SCHEMA "{lake}"')
    await scratch.run(
        f'CREATE TABLE "{lake}".ducklake_metadata '
        "(key text, value text, scope text, scope_id bigint)"
    )
    await scratch.run(f'CREATE ROLE "{role}" NOLOGIN')
    no_lake = (
        await scratch.run("SELECT current_setting('goat.ducklake_catalog_schema')")
    ).scalar_one()
    try:
        await scratch.run(f"SET goat.ducklake_catalog_schema = '{lake}'")
        await scratch.run('SELECT "{s}".goat_job_grants(:role)', role=role)

        def guards() -> Any:
            return scratch.run(
                "SELECT count(*) FROM pg_trigger WHERE tgname = "
                "'goat_job_metadata_guard' AND tgrelid = CAST(:t AS regclass)",
                t=f'"{lake}".ducklake_metadata',
            )

        assert (await guards()).scalar_one() == 1
        await scratch.step(m0030, "downgrade")
        await scratch.step(m0030, "downgrade")
        assert (await guards()).scalar_one() == 0
        left = (
            await scratch.run(
                "SELECT count(*) FROM pg_proc WHERE pronamespace = "
                "CAST(:s AS regnamespace) AND proname = 'goat_job_metadata_guard'",
                s=scratch.schema,
            )
        ).scalar_one()
        assert left == 0
    finally:
        await scratch.run(f"SET goat.ducklake_catalog_schema = '{no_lake}'")
        await scratch.run(f'DROP SCHEMA IF EXISTS "{lake}" CASCADE')
        await scratch.run(f'DROP OWNED BY "{role}"')
        await scratch.run(f'DROP ROLE "{role}"')


async def test_connection_child(scratch: Scratch) -> None:
    await scratch.step(scratch.m0028, "upgrade")
    owner = await scratch.owner()
    offers = json.dumps(
        {
            "offers": [
                {"kind": "wms", "url": "https://geo.example.org/geoserver/wms"},
                {
                    "kind": "ogcapi_tiles",
                    "url": "https://tiles.example.org/ogc/tiles/v1",
                },
            ]
        }
    )
    parent = await scratch.connection_row(
        kind="ogc",
        url="https://geo.example.org/geoserver/ows",
        owner=owner,
        config=offers,
        delivery="server",
    )

    async def child(kind: str, url: str, protocol: str | None = None) -> UUID:
        return (
            await scratch.run(
                'SELECT "{s}".connection_child(:parent, :kind, :url, :protocol)',
                parent=parent,
                kind=kind,
                url=url,
                protocol=protocol,
            )
        ).scalar_one()

    wms = await child("wms", "https://GEO.example.org/geoserver/wms?SERVICE=WMS")
    assert await child("wms", "https://geo.example.org/geoserver/wms") == wms
    row = (
        await scratch.run(
            "SELECT parent_id, kind, url, user_id, space_id, folder_id, delivery, "
            'status, config, secret_encrypted FROM "{s}".connection WHERE id = :id',
            id=wms,
        )
    ).one()
    assert (row.parent_id, row.kind, row.url) == (
        parent,
        "wms",
        "https://GEO.example.org/geoserver/wms?SERVICE=WMS",
    )
    assert (row.user_id, row.space_id, row.folder_id) == owner
    assert (row.delivery, row.status, row.config) == ("server", "unknown", {})
    assert row.secret_encrypted is None

    # A host the parent's offers name, and the protocol a Features child uses.
    tiles = await child("ogcapi_tiles", "https://tiles.example.org/ogc/tiles/v1")
    wfs = await child("wfs", "https://geo.example.org/geoserver/wfs", "wfs")
    assert len({wms, tiles, wfs}) == 3
    assert (
        await scratch.run('SELECT config FROM "{s}".connection WHERE id = :id', id=wfs)
    ).scalar_one() == {"protocol": "wfs"}

    for refused in (
        "https://evil.example.com/wms",
        "https://geo.example.org.evil.example.com/wms",
        "not an address",
        # A backslash reads as a slash to WHATWG parsers: the host is evil.
        "https://evil.example.com\\@geo.example.org/wms",
        "https://geo.example.org/wms\\x",
        "https://geo.example.org/w ms",
        "https://geo.example.org/wms\n",
        "https://geo.example.org/wms\x01",
    ):
        with pytest.raises(sa.exc.DBAPIError, match="not on the server"):
            await child("wms", refused)
    with pytest.raises(sa.exc.DBAPIError, match="not a service kind"):
        await child("ogc", "https://geo.example.org/geoserver/ows")
    with pytest.raises(sa.exc.DBAPIError, match="not an OGC service entry"):
        await scratch.run(
            "SELECT \"{s}\".connection_child(:id, 'wms', "
            "'https://geo.example.org/geoserver/wms')",
            id=wms,
        )
    count = (
        await scratch.run(
            'SELECT count(*) FROM "{s}".connection WHERE parent_id = :p', p=parent
        )
    ).scalar_one()
    assert count == 3

    # The database itself keeps one child per kind.
    with pytest.raises(sa.exc.IntegrityError) as raised:
        await scratch.connection_row(kind="wms", parent=parent)
    assert isinstance(raised.value.orig, psycopg.errors.UniqueViolation)

    # A trashed parent gets no child, new or existing.
    await scratch.run(
        'UPDATE "{s}".connection SET deleted_at = now() WHERE id = :id', id=parent
    )
    for kind in ("wms", "wmts"):
        with pytest.raises(sa.exc.DBAPIError, match="is in the trash"):
            await child(kind, "https://geo.example.org/geoserver/gwc")


async def test_connection_child_parent_must_be_an_ogc_entry(scratch: Scratch) -> None:
    await scratch.step(scratch.m0028, "upgrade")
    standalone = await scratch.connection_row(kind="wms")
    with pytest.raises(sa.exc.DBAPIError, match="not an OGC service entry"):
        await scratch.run(
            "SELECT \"{s}\".connection_child(:id, 'wfs', "
            "'https://geo.example.org/geoserver/wfs')",
            id=standalone,
        )


async def test_connection_child_compares_bracketed_ipv6_hosts_whole(
    scratch: Scratch,
) -> None:
    await scratch.step(scratch.m0028, "upgrade")
    parent = await scratch.connection_row(kind="ogc", url="https://[2001:db8::1]/ows")

    async def child(url: str) -> Any:
        return await scratch.run(
            "SELECT \"{s}\".connection_child(:p, 'wms', :url)", p=parent, url=url
        )

    assert (await child("https://[2001:db8::1]:8443/wms")).scalar_one() is not None
    with pytest.raises(sa.exc.DBAPIError, match="not on the server"):
        await child("https://[2001:db8::2]/wms")


async def test_connection_child_finds_an_existing_child_without_the_parent_lock(
    scratch: Scratch,
) -> None:
    """A parent held by an edit does not block a job reusing an existing
    child; only creating a new one waits for the parent."""
    await scratch.step(scratch.m0028, "upgrade")
    parent = await scratch.connection_row(
        kind="ogc", url="https://geo.example.org/geoserver/ows"
    )

    async def child(kind: str) -> Any:
        return await scratch.run(
            'SELECT "{s}".connection_child(:p, :kind, '
            "'https://geo.example.org/geoserver/x')",
            p=parent,
            kind=kind,
        )

    wms = (await child("wms")).scalar_one()
    async with session_manager.transaction() as editor:
        await editor.execute(
            sa.text(
                f'SELECT 1 FROM "{scratch.schema}".connection WHERE id = :id FOR UPDATE'
            ),
            {"id": parent},
        )
        await scratch.run("SET lock_timeout = '1s'")
        try:
            assert (await child("wms")).scalar_one() == wms
            with pytest.raises(sa.exc.DBAPIError) as raised:
                await child("wfs")
            assert isinstance(raised.value.orig, psycopg.errors.LockNotAvailable)
        finally:
            await scratch.run("RESET lock_timeout")
