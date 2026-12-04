"""Migration 0026 creates the connection tables (connections spec section 6):
the saved connections, each user's pins and last use, and what each connection
layer shows. A fresh database gets the same tables from the models (``init``),
so the revision builds exactly what the models declare and passes over them a
second time without doing anything."""

import contextlib
import importlib.util
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from core.db.models import connection as models
from core.db.models.role import RessourceTypeEnum
from core.db.session import session_manager
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

MIGRATION = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0026_connections.py"
)

#: The tables the revision creates, with the model each must match.
MODELS = {
    "connection": models.Connection,
    "connection_user": models.ConnectionUser,
    "connection_layer": models.ConnectionLayer,
}

#: The tables the new ones point at, as small as the foreign keys allow.
REFERENTS = ("user", "space", "folder", "layer")

#: Revision 0028 adds columns and indexes to two of the tables since
#: (tests/unit/test_connectors_2a_migration.py compares them with the models).
LATER = MIGRATION.with_name("0028_connectors_2a.py")


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("m0026", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _as_of_0026(name: str, shape: dict[str, Any]) -> dict[str, Any]:
    """A model's shape without what revision 0028 added to its table."""
    spec = importlib.util.spec_from_file_location("m0028", LATER)
    assert spec is not None and spec.loader is not None
    later = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(later)
    added = {
        "connection": later._connection_columns(),
        "connection_layer": later._layer_columns(),
    }.get(name, [])
    columns = {column.name for column in added}
    return {
        "columns": {k: v for k, v in shape["columns"].items() if k not in columns},
        "primary_key": shape["primary_key"],
        "indexes": {ix for ix in shape["indexes"] if not set(ix[1]) & columns},
        "foreign_keys": {
            fk for fk in shape["foreign_keys"] if not set(fk[0]) & columns
        },
    }


def _step(module: ModuleType, step: str) -> Callable[[sa.Connection], None]:
    def run(connection: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(module, step)()

    return run


@contextlib.asynccontextmanager
async def _scratch(
    label: str,
) -> AsyncIterator[tuple[AsyncConnection, ModuleType, str]]:
    """The revision pointed at a scratch schema holding only its referents."""
    module = _load()
    scratch = f"migration_0026_{label}_{os.getpid()}"
    module.S = scratch
    async with session_manager.connect() as connection:
        await connection.execute(sa.text(f'DROP SCHEMA IF EXISTS "{scratch}" CASCADE'))
        await connection.execute(sa.text(f'CREATE SCHEMA "{scratch}"'))
        try:
            for table in REFERENTS:
                await connection.execute(
                    sa.text(f'CREATE TABLE "{scratch}"."{table}" (id uuid PRIMARY KEY)')
                )
            yield connection, module, scratch
        finally:
            await connection.execute(
                sa.text(f'DROP SCHEMA IF EXISTS "{scratch}" CASCADE')
            )


def _type(column_type: Any) -> str:
    return str(column_type.compile(dialect=postgresql.dialect()))


def _shape(inspector: sa.Inspector, table: str, schema: str) -> dict[str, Any]:
    """What `alembic check` compares, read back from the database."""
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
    }


@pytest.mark.unit
def test_revision_follows_assistant_documents() -> None:
    module = _load()
    assert (module.revision, module.down_revision) == (
        "0026_connections",
        "0025_assistant_documents",
    )


@pytest.mark.unit
def test_template_and_connection_are_resource_types() -> None:
    assert RessourceTypeEnum.template.value == "template"
    assert RessourceTypeEnum.connection.value == "connection"


@pytest.mark.asyncio
async def test_upgrade_is_idempotent_and_downgrade_drops() -> None:
    """A second upgrade changes nothing; the tables match the models column for
    column, so a fresh database and a migrated one are the same; `layer` gets
    no column; the downgrade removes the three tables and nothing else."""

    def tables(connection: sa.Connection, schema: str) -> set[str]:
        return set(sa.inspect(connection).get_table_names(schema))

    def shapes(connection: sa.Connection, schema: str) -> dict[str, Any]:
        inspector = sa.inspect(connection)
        return {name: _shape(inspector, name, schema) for name in MODELS}

    def layer_columns(connection: sa.Connection, schema: str) -> set[str]:
        return {c["name"] for c in sa.inspect(connection).get_columns("layer", schema)}

    async with _scratch("shape") as (connection, module, scratch):
        await connection.run_sync(_step(module, "upgrade"))
        await connection.run_sync(_step(module, "upgrade"))

        assert await connection.run_sync(tables, scratch) == set(REFERENTS) | set(
            MODELS
        )
        found = await connection.run_sync(shapes, scratch)
        connection_columns = found["connection"]["columns"]
        assert connection_columns["description"] == ("TEXT", True, False)
        assert connection_columns["service_description"] == ("JSONB", True, False)
        assert connection_columns["described_at"] == (
            "TIMESTAMP WITH TIME ZONE",
            True,
            False,
        )
        assert found["connection_layer"]["columns"]["styles"] == ("JSONB", True, False)
        for name, model in MODELS.items():
            assert found[name] == _as_of_0026(name, _model_shape(model.__table__)), name
        assert await connection.run_sync(layer_columns, scratch) == {"id"}

        await connection.run_sync(_step(module, "downgrade"))
        assert await connection.run_sync(tables, scratch) == set(REFERENTS)


@pytest.mark.asyncio
async def test_a_new_connection_gets_the_defaults() -> None:
    async with _scratch("defaults") as (connection, module, scratch):
        await connection.run_sync(_step(module, "upgrade"))
        await connection.execute(
            sa.text(f'INSERT INTO "{scratch}".layer VALUES (gen_random_uuid())')
        )
        row = (
            await connection.execute(
                sa.text(
                    f'INSERT INTO "{scratch}".connection '
                    "(name, kind, url, delivery, updated_at) VALUES "
                    "('Example', 'wms', 'https://example.org/wms', 'browser', now()) "
                    "RETURNING id, config, auth_kind, status, allow_public, "
                    "restricted, created_at"
                )
            )
        ).one()
        assert row.id is not None and row.created_at is not None
        assert (row.config, row.auth_kind, row.status) == ({}, "none", "unknown")
        assert (row.allow_public, row.restricted) == (False, False)

        link = (
            await connection.execute(
                sa.text(
                    f'INSERT INTO "{scratch}".connection_layer '
                    "(layer_id, connection_id, resource) VALUES "
                    f"((SELECT id FROM \"{scratch}\".layer), :id, '{{}}'::jsonb) "
                    "RETURNING state, updated_at, legend_urls, styles"
                ),
                {"id": row.id},
            )
        ).one()
        assert (link.state, link.legend_urls, link.styles) == ("ok", None, None)
        assert link.updated_at is not None


@pytest.mark.asyncio
async def test_deleting_a_layer_deletes_its_connection_layer_and_purging_a_connection_keeps_it() -> (
    None
):
    """Deleting a layer takes its connection_layer row with it. Purging a
    connection keeps the rows of its layers with `connection_id` NULL (they
    then show "Source missing") and drops every user's pin."""
    async with _scratch("actions") as (connection, module, scratch):
        await connection.run_sync(_step(module, "upgrade"))

        async def run(sql: str, **params: Any) -> Any:
            return await connection.execute(sa.text(sql.format(s=scratch)), params)

        ids = {
            name: (await run("SELECT gen_random_uuid()")).scalar_one()
            for name in ("user", "space", "folder", "kept", "deleted", "connection")
        }
        for table in ("user", "space", "folder"):
            await run(f'INSERT INTO "{{s}}"."{table}" VALUES (:id)', id=ids[table])
        for layer in ("kept", "deleted"):
            await run('INSERT INTO "{s}".layer VALUES (:id)', id=ids[layer])
        await run(
            'INSERT INTO "{s}".connection (id, name, kind, url, delivery, '
            "user_id, space_id, folder_id, updated_at) VALUES (:id, 'Example', "
            "'wms', 'https://example.org/wms', 'browser', :user, :space, :folder, "
            "now())",
            id=ids["connection"],
            user=ids["user"],
            space=ids["space"],
            folder=ids["folder"],
        )
        await run(
            'INSERT INTO "{s}".connection_user (connection_id, user_id, pinned_at) '
            "VALUES (:connection, :user, now())",
            connection=ids["connection"],
            user=ids["user"],
        )
        for layer in ("kept", "deleted"):
            await run(
                'INSERT INTO "{s}".connection_layer (layer_id, connection_id, '
                'resource) VALUES (:layer, :connection, \'{{"layers": ["roads"]}}\')',
                layer=ids[layer],
                connection=ids["connection"],
            )

        async def links() -> dict[Any, Any]:
            rows = await run(
                'SELECT layer_id, connection_id FROM "{s}".connection_layer'
            )
            return dict(rows.all())

        await run('DELETE FROM "{s}".layer WHERE id = :id', id=ids["deleted"])
        assert await links() == {ids["kept"]: ids["connection"]}

        await run('DELETE FROM "{s}".connection WHERE id = :id', id=ids["connection"])
        assert await links() == {ids["kept"]: None}
        pins = await run('SELECT count(*) FROM "{s}".connection_user')
        assert pins.scalar_one() == 0
