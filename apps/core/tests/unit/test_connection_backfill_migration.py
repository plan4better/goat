"""Migration 0027 links every external-service layer to a saved connection
(connections spec 11.2): one connection per space, owner, kind and normalised
address, one `connection_layer` row per layer, and the service keys leave the
`other_properties` of the layer and of its project layers. The keys it moves
are kept in a backup table, so the downgrade gives every `other_properties`
back byte for byte.

Each test runs the revision on a small world in a scratch schema: the tables
it reads, as small as its statements allow, and the connection tables as
revision 0026 creates them."""

import ast
import contextlib
import importlib.util
import json
import logging
import os
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from core.core.config import settings
from core.db.session import session_manager
from sqlalchemy.ext.asyncio import AsyncConnection

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
MIGRATION = VERSIONS / "0027_connection_backfill.py"
TABLES = VERSIONS / "0026_connections.py"

#: GOAT's own file host in these tests (`settings.goat_storage_hosts()`).
STORAGE = "https://storage.example.com"
T0 = datetime(2025, 3, 1, 9, 0, tzinfo=UTC)
LOGGER = "alembic.runtime.migration"
SUMMARY = "Connection backfill:"

WORLD = (
    'CREATE TABLE "{s}"."user" (id uuid PRIMARY KEY)',
    'CREATE TABLE "{s}".space (id uuid PRIMARY KEY)',
    'CREATE TABLE "{s}".folder (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), '
    'name text NOT NULL, space_id uuid REFERENCES "{s}".space (id), '
    "parent_id uuid, user_id uuid, restricted boolean NOT NULL DEFAULT false, "
    "deleted_at timestamptz, updated_at timestamptz NOT NULL, "
    "created_at timestamptz NOT NULL DEFAULT now())",
    'CREATE UNIQUE INDEX uq_folder_root_name ON "{s}".folder (space_id, name) '
    "WHERE parent_id IS NULL AND deleted_at IS NULL",
    'CREATE TABLE "{s}".layer (id uuid PRIMARY KEY, user_id uuid, space_id uuid, '
    "folder_id uuid, name text NOT NULL DEFAULT 'layer', type text NOT NULL, "
    "data_type text, url text, other_properties jsonb, "
    "catalog_external_uid text, deleted_at timestamptz, "
    "restricted boolean NOT NULL DEFAULT false, "
    "created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL DEFAULT now())",
    'CREATE TABLE "{s}".bundle (id uuid PRIMARY KEY, folder_id uuid, '
    "restricted boolean NOT NULL DEFAULT false)",
    'CREATE TABLE "{s}".bundle_layer (id serial PRIMARY KEY, '
    'bundle_id uuid NOT NULL REFERENCES "{s}".bundle (id), '
    'layer_id uuid NOT NULL REFERENCES "{s}".layer (id))',
    'CREATE TABLE "{s}".layer_style (id uuid PRIMARY KEY, '
    'layer_id uuid NOT NULL REFERENCES "{s}".layer (id) ON DELETE CASCADE, '
    "name text NOT NULL, style jsonb NOT NULL, revision integer NOT NULL, "
    "updated_at timestamptz NOT NULL DEFAULT now())",
    'CREATE TABLE "{s}".layer_project (id serial PRIMARY KEY, '
    'layer_id uuid NOT NULL REFERENCES "{s}".layer (id) ON DELETE CASCADE, '
    "project_id uuid NOT NULL, name text NOT NULL, properties jsonb, "
    "other_properties jsonb, query jsonb, "
    'active_style_id uuid REFERENCES "{s}".layer_style (id) ON DELETE SET NULL, '
    "visible boolean NOT NULL DEFAULT true, "
    "position text NOT NULL DEFAULT 'top', time_value jsonb, "
    "legend_expanded boolean NOT NULL DEFAULT true, "
    "updated_at timestamptz NOT NULL DEFAULT now())",
)


def getmap(host: str, layers: str, styles: str = "") -> str:
    """A WMS layer's url as today's web stores it: a GetMap tile template."""
    return (
        f"https://{host}/geoserver/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap"
        f"&FORMAT=image/png&TRANSPARENT=true&LAYERS={layers}&STYLES={styles}"
        "&CRS=EPSG:3857&WIDTH=256&HEIGHT=256&BBOX={bbox-epsg-3857}"
    )


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _step(module: ModuleType, step: str) -> Callable[[sa.Connection], None]:
    def run(connection: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(module, step)()

    return run


def _json(value: Any) -> str | None:
    """A jsonb parameter: raw JSON text as given, anything else dumped."""
    return value if value is None or isinstance(value, str) else json.dumps(value)


class World:
    """The scratch schema, with the rows a test adds and the revision's steps."""

    def __init__(
        self,
        connection: AsyncConnection,
        module: ModuleType,
        scratch: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        self.connection = connection
        self.module = module
        self.scratch = scratch
        self.caplog = caplog
        self.homes: dict[UUID, UUID] = {}

    async def run(self, sql: str, **params: Any) -> Any:
        return await self.connection.execute(
            sa.text(sql.format(s=self.scratch)), params
        )

    async def user(self) -> UUID:
        user_id = uuid4()
        await self.run('INSERT INTO "{s}"."user" VALUES (:id)', id=user_id)
        return user_id

    async def space(self, *, home: bool = False) -> UUID:
        space_id = uuid4()
        await self.run('INSERT INTO "{s}".space VALUES (:id)', id=space_id)
        if home:
            self.homes[space_id] = (
                await self.run(
                    'INSERT INTO "{s}".folder (name, space_id, updated_at) '
                    "VALUES ('home', :space, now()) RETURNING id",
                    space=space_id,
                )
            ).scalar_one()
        return space_id

    async def folder(
        self, space: UUID, name: str, *, parent: UUID | None = None, restricted=False
    ) -> UUID:
        return (
            await self.run(
                'INSERT INTO "{s}".folder (name, space_id, parent_id, restricted, '
                "updated_at) VALUES (:name, :space, :parent, :restricted, now()) "
                "RETURNING id",
                name=name,
                space=space,
                parent=parent,
                restricted=restricted,
            )
        ).scalar_one()

    async def layer(
        self,
        *,
        user: UUID | None,
        space: UUID | None,
        url: str | None = None,
        other_properties: Any = None,
        type: str = "raster",
        data_type: str | None = "wms",
        catalog: str | None = None,
        deleted: bool = False,
        created: datetime = T0,
        folder: UUID | None = None,
        restricted: bool = False,
    ) -> UUID:
        layer_id = uuid4()
        await self.run(
            'INSERT INTO "{s}".layer (id, user_id, space_id, folder_id, type, '
            "data_type, url, other_properties, catalog_external_uid, deleted_at, "
            "restricted, created_at) VALUES (:id, :user, :space, :folder, :type, "
            ":data_type, :url, CAST(:props AS jsonb), :catalog, :deleted, "
            ":restricted, :created)",
            id=layer_id,
            user=user,
            space=space,
            folder=folder,
            type=type,
            data_type=data_type,
            url=url,
            props=_json(other_properties),
            catalog=catalog,
            deleted=T0 if deleted else None,
            restricted=restricted,
            created=created,
        )
        return layer_id

    async def link(
        self,
        layer: UUID,
        other_properties: Any = None,
        **columns: Any,
    ) -> int:
        """A project layer of `layer`; `columns` sets its style columns."""
        values = {
            "properties": None,
            "active_style_id": None,
            "visible": True,
            "position": "top",
            "time_value": None,
            "legend_expanded": True,
            **columns,
        }
        return (
            await self.run(
                'INSERT INTO "{s}".layer_project (layer_id, project_id, name, '
                "properties, other_properties, active_style_id, visible, position, "
                "time_value, legend_expanded) VALUES (:layer, :project, 'Layer', "
                "CAST(:properties AS jsonb), CAST(:props AS jsonb), :active_style_id, "
                ":visible, :position, CAST(:time_value AS jsonb), :legend_expanded) "
                "RETURNING id",
                layer=layer,
                project=uuid4(),
                props=_json(other_properties),
                properties=_json(values["properties"]),
                active_style_id=values["active_style_id"],
                visible=values["visible"],
                position=values["position"],
                time_value=_json(values["time_value"]),
                legend_expanded=values["legend_expanded"],
            )
        ).scalar_one()

    async def upgrade(self) -> dict[str, int]:
        """Runs the upgrade and returns the counts of its one summary line."""
        self.caplog.clear()
        with self.caplog.at_level(logging.INFO, logger=LOGGER):
            await self.connection.run_sync(_step(self.module, "upgrade"))
        lines = [
            record.getMessage()
            for record in self.caplog.records
            if record.name == LOGGER and record.getMessage().startswith(SUMMARY)
        ]
        assert len(lines) == 1, lines
        pairs = lines[0].removeprefix(SUMMARY).split()
        return {key: int(value) for key, value in (p.split("=") for p in pairs)}

    async def downgrade(self) -> None:
        await self.connection.run_sync(_step(self.module, "downgrade"))

    async def links(self) -> dict[UUID, Any]:
        rows = await self.run(
            "SELECT layer_id, connection_id, resource, legend_urls, styles, state "
            'FROM "{s}".connection_layer'
        )
        return {row.layer_id: row for row in rows}

    async def connections(self) -> dict[UUID, Any]:
        rows = await self.run('SELECT * FROM "{s}".connection')
        return {row.id: row for row in rows}

    async def snapshot(self) -> dict[tuple[str, str], str | None]:
        """Every `other_properties` as Postgres prints it, by table and row."""
        rows = await self.run(
            "SELECT 'layer' AS tbl, id::text AS id, other_properties::text AS p "
            'FROM "{s}".layer UNION ALL '
            "SELECT 'layer_project', id::text, other_properties::text "
            'FROM "{s}".layer_project'
        )
        return {(row.tbl, row.id): row.p for row in rows}

    async def urls(self) -> dict[UUID, str | None]:
        rows = await self.run('SELECT id, url FROM "{s}".layer')
        return {row.id: row.url for row in rows}

    async def props(self, table: str, row_id: Any) -> Any:
        return (
            await self.run(
                f'SELECT other_properties FROM "{{s}}".{table} WHERE id = :id',
                id=row_id,
            )
        ).scalar_one()

    async def backups(self) -> dict[tuple[str, str], Any]:
        rows = await self.run(
            'SELECT table_name, row_id, moved FROM "{s}".connection_backfill_moved'
        )
        return {(row.table_name, row.row_id): row.moved for row in rows}

    async def has_backup_table(self) -> bool:
        return (
            await self.run(
                "SELECT to_regclass(:name) IS NOT NULL",
                name=f'"{self.scratch}".connection_backfill_moved',
            )
        ).scalar_one()


@contextlib.asynccontextmanager
async def _world(label: str, caplog: pytest.LogCaptureFixture) -> AsyncIterator[World]:
    module = _load(MIGRATION, "m0027")
    tables = _load(TABLES, "m0026")
    scratch = f"migration_0027_{label}_{os.getpid()}"
    module.S = tables.S = scratch
    async with session_manager.connect() as connection:
        await connection.execute(sa.text(f'DROP SCHEMA IF EXISTS "{scratch}" CASCADE'))
        await connection.execute(sa.text(f'CREATE SCHEMA "{scratch}"'))
        try:
            for statement in WORLD:
                await connection.execute(sa.text(statement.format(s=scratch)))
            await connection.run_sync(_step(tables, "upgrade"))
            yield World(connection, module, scratch, caplog)
        finally:
            await connection.execute(
                sa.text(f'DROP SCHEMA IF EXISTS "{scratch}" CASCADE')
            )


@pytest.fixture(autouse=True)
def _storage_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ASSETS_URL", STORAGE)


@pytest.mark.unit
def test_revision() -> None:
    module = _load(MIGRATION, "m0027")
    assert (module.revision, module.down_revision) == (
        "0027_connection_backfill",
        "0026_connections",
    )


@pytest.mark.unit
def test_imports_only_settings_and_the_goatlib_address_and_resource_readers() -> None:
    """A migration keeps doing what it did when it was written: it keeps its
    own copy of the service keys and the styles mapping and imports no core
    module beyond the settings."""
    tree = ast.parse(MIGRATION.read_text())
    imported = {
        (node.module or "", alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    # `import core.crud...` or `import goatlib...` would get past the check below.
    modules = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert modules == {
        "collections",
        "json",
        "logging",
        "re",
        "sys",
        "sqlalchemy",
        "helpers",
    }
    assert {name for name in imported if name[0].startswith("core")} == {
        ("core.core.config", "settings")
    }
    assert {name for name in imported if name[0].startswith("goatlib")} == {
        ("goatlib.connections.address", "host_of"),
        ("goatlib.connections.address", "normalize_address"),
        ("goatlib.connections.address", "one_subdomain"),
        ("goatlib.connections.resources", "parse_resource"),
        ("goatlib.connections.resources", "resource_from_legacy"),
    }
    module = _load(MIGRATION, "m0027")
    assert module.SERVICE_KEYS == (
        "url",
        "layers",
        "srs",
        "width",
        "height",
        "legend_urls",
        "service_styles",
    )


@pytest.mark.unit
def test_a_control_character_is_caught_anywhere_in_a_value() -> None:
    """Postgres refuses NUL in text and jsonb, so no row can be seeded with
    one; a resource decoded from `LAYERS=a%00b` would carry it."""
    module = _load(MIGRATION, "m0027")
    assert module._plain({"layers": ["roads"]}, ["https://example.org/a.png"], None)
    assert not module._plain({"layers": ["a\x00b"]})
    assert not module._plain(None, [{"name": "a\x7fb"}])
    assert not module._plain({"a\nb": 1})


@pytest.mark.asyncio
async def test_groups_by_space_owner_kind_address(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Three WMS layers of one owner in one space, two at the same normalised
    address: two connections. The same address in another space, by another
    owner in the same space, or as another kind: one more connection each."""
    async with _world("groups", caplog) as w:
        anna, bo = await w.user(), await w.user()
        a, b = await w.space(home=True), await w.space()
        roads_url = getmap("maps.example.org", "roads")
        roads = await w.layer(
            user=anna, space=a, url=roads_url, created=T0 + timedelta(days=2)
        )
        rivers = await w.layer(
            user=anna,
            space=a,
            url="https://MAPS.example.org:443/geoserver/wms?service=WMS"
            "&request=GetMap&layers=rivers&bbox={bbox-epsg-3857}",
            created=T0 + timedelta(days=1),
        )
        parcels = await w.layer(
            user=anna, space=a, url=getmap("other.example.org", "parcels")
        )
        in_b = await w.layer(user=anna, space=b, url=roads_url)
        bos = await w.layer(user=bo, space=a, url=roads_url)
        tiles = await w.layer(
            user=anna,
            space=a,
            data_type="wmts",
            url="https://maps.example.org/geoserver/wms?SERVICE=WMTS&REQUEST=GetTile"
            "&LAYER=roads&TILEMATRIXSET=g&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
            "&FORMAT=image/png",
            other_properties={"layers": ["roads"]},
        )

        counts = await w.upgrade()
        links = await w.links()
        connections = await w.connections()

        assert (counts["layers_linked"], counts["connections_created"]) == (6, 5)
        assert links[roads].connection_id == links[rivers].connection_id
        others = (roads, parcels, in_b, bos, tiles)
        assert len({links[layer].connection_id for layer in others}) == 5
        assert set(connections) == {links[layer].connection_id for layer in others}

        shared = connections[links[roads].connection_id]
        assert (shared.name, shared.kind, shared.url) == (
            "maps.example.org (WMS)",
            "wms",
            "https://maps.example.org/geoserver/wms",
        )
        assert (shared.delivery, shared.auth_kind, shared.status, shared.config) == (
            "browser",
            "none",
            "unknown",
            {"backfilled": True},
        )
        assert (shared.space_id, shared.user_id, shared.folder_id) == (
            a,
            anna,
            w.homes[a],
        )
        # The oldest of its layers; updated_at the same.
        assert shared.created_at == shared.updated_at == T0 + timedelta(days=1)
        assert shared.deleted_at is None and shared.secret_encrypted is None

        assert connections[links[parcels].connection_id].name == (
            "other.example.org (WMS)"
        )
        assert connections[links[bos].connection_id].user_id == bo

        # Space b had no home folder: the backfill made it, as
        # crud_space.ensure_root_folder does.
        folders = (
            await w.run(
                'SELECT id, name, parent_id, user_id FROM "{s}".folder '
                "WHERE space_id = :b",
                b=b,
            )
        ).all()
        assert [(f.name, f.parent_id, f.user_id) for f in folders] == [
            ("home", None, None)
        ]
        in_b_connection = connections[links[in_b].connection_id]
        assert (in_b_connection.space_id, in_b_connection.folder_id) == (
            b,
            folders[0].id,
        )

        wmts = connections[links[tiles].connection_id]
        assert (wmts.name, wmts.kind, wmts.url) == (
            "maps.example.org (WMTS)",
            "wmts",
            "https://maps.example.org/geoserver/wms",
        )
        assert links[tiles].resource == {
            "layer": "roads",
            "tile_matrix_set": "g",
            "format": "image/png",
        }
        assert {link.state for link in links.values()} == {"ok"}


@pytest.mark.asyncio
async def test_skips_catalog_deleted_goat_cog(caplog: pytest.LogCaptureFixture) -> None:
    """Catalog layers, trashed and unowned layers, GOAT's own data (a COG on
    GOAT's storage, a raster file without a url, feature data) and a WFS copy
    that names no service get no connection and keep their keys; a COG on
    another host is linked with an empty resource."""
    async with _world("skips", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        keys = {"layers": ["roads"], "legend_urls": ["https://maps.example.org/l.png"]}
        url = getmap("maps.example.org", "roads")
        for layer in (
            {"user": anna, "space": a, "url": url, "catalog": "catalog-item-1"},
            {"user": None, "space": None, "url": url, "catalog": "catalog-item-2"},
            {"user": anna, "space": a, "url": url, "deleted": True},
            {"user": None, "space": a, "url": url},
            {"user": anna, "space": a, "data_type": "cog", "url": f"{STORAGE}/a.tif"},
            {"user": anna, "space": a, "data_type": "cog", "url": None},
            {"user": anna, "space": a, "type": "feature", "data_type": None},
            {"user": anna, "space": a, "type": "feature", "data_type": "mvt"},
            {"user": anna, "space": a, "type": "feature", "data_type": "wfs"},
            {"user": anna, "space": a, "type": "table", "data_type": None},
        ):
            await w.layer(other_properties=keys, **layer)
        external = await w.layer(
            user=anna,
            space=a,
            data_type="cog",
            url="https://cog.example.org/dem.tif",
            other_properties={},
        )
        before = await w.snapshot()

        counts = await w.upgrade()
        links = await w.links()

        assert set(links) == {external}
        assert links[external].resource == {}
        connection = (await w.connections())[links[external].connection_id]
        assert (connection.name, connection.kind, connection.url) == (
            "cog.example.org (COG)",
            "cog",
            "https://cog.example.org/dem.tif",
        )
        assert counts["skipped_storage_cogs"] == 2
        assert counts["layers_linked"] == 1
        assert await w.snapshot() == before
        assert await w.backups() == {}


@pytest.mark.asyncio
async def test_wfs_copy_linked(caplog: pytest.LogCaptureFixture) -> None:
    """A feature layer copied from a WFS: kind wfs, the address from
    `other_properties.url` without its request parameters, the resource from
    its feature type and srs; `layer.url` stays as it was."""
    async with _world("wfs", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        copy = await w.layer(
            user=anna,
            space=a,
            type="feature",
            data_type="wfs",
            url=None,
            other_properties={
                "url": "https://wfs.example.org/ows?SERVICE=WFS&REQUEST=GetCapabilities",
                "layers": ["ns:roads"],
                "srs": "EPSG:25832",
                "table_config": {"columns": ["name"]},
            },
        )

        await w.upgrade()
        links = await w.links()

        assert links[copy].resource == {"type_name": "ns:roads", "srs": "EPSG:25832"}
        connection = (await w.connections())[links[copy].connection_id]
        assert (connection.name, connection.kind, connection.url) == (
            "wfs.example.org (WFS)",
            "wfs",
            "https://wfs.example.org/ows",
        )
        assert await w.props("layer", copy) == {"table_config": {"columns": ["name"]}}
        url = (
            await w.run('SELECT url FROM "{s}".layer WHERE id = :id', id=copy)
        ).scalar_one()
        assert url is None


@pytest.mark.asyncio
async def test_urls_kept_but_the_wms_size_and_resource_from_getmap(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`layer.url` stays as it was, but for a WMS template's image size."""
    async with _world("urls", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        wms = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "roads,rivers", ",blue"),
            other_properties={"layers": ["roads", "rivers"]},
        )
        xyz = await w.layer(
            user=anna,
            space=a,
            data_type="xyz",
            url="https://tiles.example.org/{z}/{x}/{y}.png?style=dark",
        )

        before = await w.urls()
        await w.upgrade()
        links = await w.links()

        assert await w.urls() == before | {
            wms: getmap("maps.example.org", "roads,rivers", ",blue").replace(
                "WIDTH=256&HEIGHT=256", "WIDTH=512&HEIGHT=512"
            )
        }
        assert links[wms].resource == {
            "layers": ["roads", "rivers"],
            "styles": ["", "blue"],
            "format": "image/png",
            "version": "1.3.0",
            "crs": "EPSG:3857",
        }
        assert links[xyz].resource == {}
        connection = (await w.connections())[links[xyz].connection_id]
        assert (connection.name, connection.url) == (
            "tiles.example.org (XYZ)",
            "https://tiles.example.org/{z}/{x}/{y}.png?style=dark",
        )


@pytest.mark.asyncio
async def test_wmts_tile_templates_are_linked_as_direct(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A WMTS layer whose url path is a z/x/y tile template is a direct
    address: it is linked as kind wmts at that address with an empty
    resource, also when `other_properties` names a service layer (which then
    leaves with the other service keys)."""
    async with _world("wmts", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        down = await w.layer(
            user=anna,
            space=a,
            data_type="wmts",
            url="https://tiles.example.org/wmts/roads/{z}/{x}/{y}.png",
            other_properties={},
        )
        up = await w.layer(
            user=anna,
            space=a,
            data_type="wmts",
            url="https://tiles.example.org/wmts/roads/{z}/{x}/{-y}.png",
        )
        named = await w.layer(
            user=anna,
            space=a,
            data_type="wmts",
            url="https://tiles.example.org/wmts/rivers/{z}/{x}/{y}.png",
            other_properties={"layers": ["rivers"], "tile_size": 256},
        )

        await w.upgrade()
        links = await w.links()
        connections = await w.connections()

        assert await w.props("layer", named) == {"tile_size": 256}
        for layer, url in (
            (down, "https://tiles.example.org/wmts/roads/{z}/{x}/{y}.png"),
            (up, "https://tiles.example.org/wmts/roads/{z}/{x}/{-y}.png"),
            (named, "https://tiles.example.org/wmts/rivers/{z}/{x}/{y}.png"),
        ):
            assert links[layer].resource == {}
            connection = connections[links[layer].connection_id]
            assert (connection.name, connection.kind, connection.url) == (
                "tiles.example.org (WMTS)",
                "wmts",
                url,
            )


@pytest.mark.unit
async def test_a_subdomain_list_template_is_linked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An XYZ layer with `{switch:...}` in its host is linked as core links it
    now (`one_subdomain` reads the host, the list is no port): the connection
    keeps the list, and is named after the host its tiles are requested from."""
    async with _world("switch", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        layer = await w.layer(
            user=anna,
            space=a,
            data_type="xyz",
            url="https://{switch:T0,t1}.tiles.example.org/{z}/{x}/{-y}.png",
            other_properties={},
        )

        await w.upgrade()
        links = await w.links()
        connections = await w.connections()

        connection = connections[links[layer].connection_id]
        assert (connection.name, connection.kind, connection.url) == (
            "t0.tiles.example.org (XYZ)",
            "xyz",
            "https://{switch:t0,t1}.tiles.example.org/{z}/{x}/{-y}.png",
        )


@pytest.mark.asyncio
async def test_keys_moved_out_of_layer_and_links(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The layer and both of its project layers lose url, layers, srs, width,
    height, legend_urls and service_styles; table_config, catalog_item and
    tile_size stay. The connection layer keeps the legend URLs and the
    offered styles as {name, title, legend_url}. The removed pairs are in the
    backup table."""
    async with _world("keys", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        legend_urls = ["https://maps.example.org/legend/roads.png"]
        service_styles = [
            {
                "name": "day",
                "title": "Day",
                "legendUrl": "https://maps.example.org/legend/day.png",
            },
            {"name": "night", "title": "Night"},
        ]
        kept = {
            "table_config": {"columns": ["name"]},
            "catalog_item": {"id": "item-1"},
            "tile_size": 512,
        }
        service = {
            "url": "https://maps.example.org/geoserver/wms",
            "layers": ["roads"],
            "srs": "EPSG:3857",
            "width": 256,
            "height": 256,
            "legend_urls": legend_urls,
            "service_styles": service_styles,
        }
        layer = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "roads"),
            other_properties={**service, **kept},
        )
        first = await w.link(
            layer,
            {
                "url": service["url"],
                "layers": ["roads"],
                "legend_urls": legend_urls,
                "tile_size": 256,
            },
        )
        second = await w.link(
            layer,
            {"service_styles": service_styles, "catalog_item": {"id": "item-1"}},
        )
        empty = await w.link(layer, None)

        counts = await w.upgrade()
        link = (await w.links())[layer]

        assert await w.props("layer", layer) == kept
        assert await w.props("layer_project", first) == {"tile_size": 256}
        assert await w.props("layer_project", second) == {
            "catalog_item": {"id": "item-1"}
        }
        assert await w.props("layer_project", empty) is None
        assert link.legend_urls == legend_urls
        assert link.styles == [
            {
                "name": "day",
                "title": "Day",
                "legend_url": "https://maps.example.org/legend/day.png",
            },
            {"name": "night", "title": "Night", "legend_url": None},
        ]
        assert (counts["layers_cleaned"], counts["links_cleaned"]) == (1, 2)
        assert await w.backups() == {
            ("layer", str(layer)): service,
            ("layer_project", str(first)): {
                "url": service["url"],
                "layers": ["roads"],
                "legend_urls": legend_urls,
            },
            ("layer_project", str(second)): {"service_styles": service_styles},
        }


@pytest.mark.asyncio
async def test_style_tables_untouched(caplog: pytest.LogCaptureFixture) -> None:
    """The rows of layer_style and every column of layer_project but
    other_properties (the active style, visible, position, ...) are the same
    before, after the upgrade and after the downgrade."""
    async with _world("styles", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        layer = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "roads"),
            other_properties={"layers": ["roads"]},
        )
        style = uuid4()
        await w.run(
            'INSERT INTO "{s}".layer_style (id, layer_id, name, style, revision) '
            "VALUES (:id, :layer, 'Default', CAST(:style AS jsonb), 3)",
            id=style,
            layer=layer,
            style=json.dumps({"paint": {"raster-opacity": 0.75}}),
        )
        await w.link(
            layer,
            {"layers": ["roads"], "tile_size": 256},
            properties={"opacity": 0.5},
            active_style_id=style,
            visible=False,
            position="below_labels",
            time_value={"start": "2025-01-01"},
            legend_expanded=False,
        )

        async def styles() -> list[Any]:
            rows = await w.run(
                'SELECT md5(t::text) FROM "{s}".layer_style t UNION ALL '
                "SELECT md5(row(id, layer_id, project_id, name, properties, query, "
                "active_style_id, visible, position, time_value, legend_expanded, "
                'updated_at)::text) FROM "{s}".layer_project'
            )
            return sorted(rows.scalars())

        before = await styles()
        await w.upgrade()
        assert len(await w.links()) == 1
        assert await styles() == before
        await w.downgrade()
        assert await styles() == before


@pytest.mark.asyncio
async def test_idempotent_and_downgrade_restores_keys(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A second upgrade changes nothing; a layer added later joins its group's
    connection. The downgrade gives every other_properties back exactly as
    Postgres stored it (numbers like 256.50 included), removes the backfilled
    connections and their layers' rows, keeps a connection a user made, and
    drops the backup table; upgrading again links the same layers."""
    async with _world("idempotent", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        roads = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "roads"),
            other_properties='{"layers": ["roads"], "height": 256.50, "width": 256, '
            '"legend_urls": ["https://maps.example.org/l.png"], "tile_size": 512}',
        )
        rivers = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "rivers"),
            other_properties={"layers": ["rivers"]},
        )
        copy = await w.layer(
            user=anna,
            space=a,
            type="feature",
            data_type="wfs",
            other_properties='{"url": "https://wfs.example.org/ows", '
            '"layers": ["ns:a"], "srs": "EPSG:25832", "table_config": {"x": 1.0}}',
        )
        await w.layer(
            user=anna,
            space=a,
            data_type="xyz",
            url="https://tiles.example.org/{z}/{x}/{y}.png",
            other_properties={"url": "https://tiles.example.org/{z}/{x}/{y}.png"},
        )
        unreadable = await w.layer(
            user=anna,
            space=a,
            url="https://maps.example.org/geoserver/wms?SERVICE=WMS&REQUEST=GetMap",
            other_properties={"legend_urls": ["https://maps.example.org/l.png"]},
        )
        await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "parcels"),
            other_properties="null",
        )
        await w.link(roads, '{"layers": ["roads"], "height": 1.50, "tile_size": 256}')
        await w.link(roads, {"tile_size": 256})
        await w.link(copy, {"url": "https://wfs.example.org/ows", "layers": ["ns:a"]})
        await w.link(unreadable, {"layers": ["x"]})

        # A connection a user made, with a layer already drawn from it.
        mine = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "lakes"),
            other_properties={"layers": ["lakes"]},
        )
        own = (
            await w.run(
                'INSERT INTO "{s}".connection (name, kind, url, delivery, user_id, '
                "space_id, folder_id, updated_at) VALUES ('Mine', 'wms', "
                "'https://maps.example.org/geoserver/wms', 'browser', :user, :space, "
                ":folder, now()) RETURNING id",
                user=anna,
                space=a,
                folder=w.homes[a],
            )
        ).scalar_one()
        await w.run(
            'INSERT INTO "{s}".connection_layer (layer_id, connection_id, resource) '
            "VALUES (:layer, :own, CAST(:resource AS jsonb))",
            layer=mine,
            own=own,
            resource=json.dumps({"layers": ["lakes"]}),
        )
        before = await w.snapshot()
        urls = await w.urls()

        first = await w.upgrade()
        assert (first["layers_linked"], first["connections_created"]) == (5, 3)
        assert (first["skipped_resources"], first["wms_tiles_512"]) == (1, 3)
        linked = await w.links()
        connections = await w.connections()
        moved = await w.backups()
        cleaned = await w.snapshot()
        assert cleaned != before

        second = await w.upgrade()
        assert (second["layers_linked"], second["connections_created"]) == (0, 0)
        assert (
            second["layers_cleaned"],
            second["links_cleaned"],
            second["wms_tiles_512"],
        ) == (0, 0, 0)
        assert second["skipped_resources"] == 1
        assert await w.links() == linked
        assert await w.connections() == connections
        assert await w.backups() == moved
        assert await w.snapshot() == cleaned

        late = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "forests"),
            other_properties={"layers": ["forests"]},
        )
        before |= {("layer", str(late)): (await w.snapshot())[("layer", str(late))]}
        urls |= {late: (await w.urls())[late]}
        third = await w.upgrade()
        assert (third["layers_linked"], third["connections_created"]) == (1, 0)
        assert third["connections_reused"] == 1
        assert (await w.links())[late].connection_id == linked[roads].connection_id
        assert linked[rivers].connection_id == linked[roads].connection_id

        await w.downgrade()
        assert await w.snapshot() == before
        assert await w.urls() == urls
        assert set(await w.links()) == {mine}
        assert set(await w.connections()) == {own}
        assert not await w.has_backup_table()

        again = await w.upgrade()
        assert (again["layers_linked"], again["connections_created"]) == (6, 3)
        assert set(await w.links()) == set(linked) | {late}
        assert await w.backups() == moved | {
            ("layer", str(late)): {"layers": ["forests"]}
        }


@pytest.mark.asyncio
async def test_unreadable_rows_are_skipped_and_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Among readable layers, a layer whose resource cannot be read (no
    LAYERS, an empty one, a control character decoded or stored in a value
    the backfill writes), whose address a connection cannot hold (urllib
    refuses it, not http or https, a user name and password, a control
    character, none at all) or whose owner or space is missing is left as it
    was and counted; nothing about it is written. The one log line holds
    counts only."""
    async with _world("unreadable", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        keys = {"layers": ["roads"]}

        good = await w.layer(
            user=anna, space=a, url=getmap("maps.example.org", "roads")
        )
        array = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "rivers"),
            other_properties='["url"]',
        )
        null = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "parcels"),
            other_properties="null",
        )

        for url, other_properties in (
            # No LAYERS, none in other_properties.
            (
                "https://maps.example.org/wms?SERVICE=WMS&REQUEST=GetMap",
                {"legend_urls": ["https://maps.example.org/l.png"]},
            ),
            # An empty LAYERS and an empty `layers`.
            (getmap("maps.example.org", ""), {"layers": ""}),
            # NUL once LAYERS is decoded.
            ("https://maps.example.org/wms?LAYERS=a%00b", None),
            # A newline in a legend URL.
            (
                getmap("maps.example.org", "roads"),
                {"legend_urls": ["https://maps.example.org/a\nb.png"]},
            ),
        ):
            await w.layer(
                user=anna, space=a, url=url, other_properties=other_properties
            )
        # DEL in a project layer's key, which would go to the backup table.
        in_link = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "roads"),
            other_properties=keys,
        )
        await w.link(in_link, {"layers": ["a\x7fb"]})

        for url in (
            "https://[::1/wms?LAYERS=a",
            "https://maps.example.org:abc/wms?LAYERS=a",
            "ftp://maps.example.org/wms?LAYERS=a",
            "https://user:secret@maps.example.org/wms?LAYERS=a",
            "https://maps.example.org/w\tms?LAYERS=a",
            None,
        ):
            await w.layer(
                user=anna,
                space=a,
                url=url,
                other_properties=keys,
                data_type="xyz" if url is None else "wms",
            )
        # A user who no longer exists, no space.
        for user, space in ((uuid4(), a), (anna, None)):
            await w.layer(
                user=user,
                space=space,
                url=getmap("maps.example.org", "roads"),
                other_properties=keys,
            )
        # `?` finds "url" in an array too; a WFS copy needs an object.
        await w.layer(
            user=anna,
            space=a,
            type="feature",
            data_type="wfs",
            other_properties='["url"]',
        )
        before = await w.snapshot()

        counts = await w.upgrade()
        links = await w.links()

        assert set(links) == {good, array, null}
        assert len({link.connection_id for link in links.values()}) == 1
        assert counts == {
            "layers_linked": 3,
            "connections_created": 1,
            "connections_reused": 0,
            "connections_restricted": 0,
            "layers_cleaned": 0,
            "links_cleaned": 0,
            "wms_tiles_512": 3,
            "skipped_storage_cogs": 0,
            "skipped_orphans": 2,
            "skipped_addresses": 6,
            "skipped_resources": 5,
        }
        assert await w.snapshot() == before
        assert await w.props("layer", array) == ["url"]
        assert await w.backups() == {}

        messages = [
            record.getMessage() for record in caplog.records if record.name == LOGGER
        ]
        assert not [m for m in messages if "example" in m or "secret" in m]


@pytest.mark.asyncio
async def test_empty_world(caplog: pytest.LogCaptureFixture) -> None:
    """A fresh database: the upgrade passes, logs its one line, and leaves the
    backup table; the downgrade drops it and may run again."""
    async with _world("empty", caplog) as w:
        counts = await w.upgrade()
        assert set(counts.values()) == {0}
        assert await w.has_backup_table()
        await w.downgrade()
        assert not await w.has_backup_table()
        await w.downgrade()


@pytest.mark.asyncio
async def test_a_restricted_layer_makes_its_connection_restricted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A connection in `home` would show its address (query keys included) to
    every member of the space, so it is Restricted when any of its layers is:
    marked itself, in a folder below a restricted one, or held by a bundle
    that is restricted or sits in a restricted folder. A group mixing open
    and restricted layers is Restricted; an open group is not."""
    async with _world("restricted", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        work = await w.folder(a, "work")
        secret = await w.folder(a, "secret", restricted=True)
        sub = await w.folder(a, "sub", parent=secret)
        deeper = await w.folder(a, "deeper", parent=sub)

        async def layer(host: str, folder: UUID, **kw: Any) -> UUID:
            return await w.layer(
                user=anna,
                space=a,
                folder=folder,
                url=getmap(f"{host}.example.org", str(uuid4())),
                **kw,
            )

        async def bundle(layer_id: UUID, folder: UUID, restricted: bool) -> None:
            bundle_id = uuid4()
            await w.run(
                'INSERT INTO "{s}".bundle (id, folder_id, restricted) '
                "VALUES (:id, :folder, :restricted)",
                id=bundle_id,
                folder=folder,
                restricted=restricted,
            )
            await w.run(
                'INSERT INTO "{s}".bundle_layer (bundle_id, layer_id) '
                "VALUES (:bundle, :layer)",
                bundle=bundle_id,
                layer=layer_id,
            )

        itself = await layer("itself", work, restricted=True)
        below = await layer("below", deeper)
        mixed_open = await layer("mixed", work)
        mixed_hidden = await layer("mixed", sub)
        in_bundle = await layer("bundle", work)
        await bundle(in_bundle, work, restricted=True)
        in_hidden_bundle = await layer("hiddenbundle", work)
        await bundle(in_hidden_bundle, secret, restricted=False)
        plain = await layer("plain", work)
        in_open_bundle = await layer("openbundle", work)
        await bundle(in_open_bundle, work, restricted=False)

        counts = await w.upgrade()
        links = await w.links()
        connections = await w.connections()

        def restricted(layer_id: UUID) -> bool:
            return connections[links[layer_id].connection_id].restricted

        assert links[mixed_open].connection_id == links[mixed_hidden].connection_id
        for layer_id in (itself, below, mixed_open, in_bundle, in_hidden_bundle):
            assert restricted(layer_id)
        assert not restricted(plain)
        assert not restricted(in_open_bundle)
        assert (counts["connections_created"], counts["connections_restricted"]) == (
            7,
            5,
        )


@pytest.mark.asyncio
async def test_a_reused_connection_becomes_restricted_and_stays_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with _world("restricted_reuse", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        first = await w.layer(user=anna, space=a, url=getmap("maps.example.org", "a"))

        counts = await w.upgrade()
        connection_id = (await w.links())[first].connection_id
        assert counts["connections_restricted"] == 0
        assert not (await w.connections())[connection_id].restricted

        hidden = await w.layer(
            user=anna, space=a, restricted=True, url=getmap("maps.example.org", "b")
        )
        counts = await w.upgrade()
        assert (counts["connections_reused"], counts["connections_restricted"]) == (
            1,
            1,
        )
        assert (await w.links())[hidden].connection_id == connection_id
        assert (await w.connections())[connection_id].restricted

        later = await w.layer(user=anna, space=a, url=getmap("maps.example.org", "c"))
        counts = await w.upgrade()
        assert (counts["connections_reused"], counts["connections_restricted"]) == (
            1,
            0,
        )
        assert (await w.links())[later].connection_id == connection_id
        assert (await w.connections())[connection_id].restricted


@pytest.mark.asyncio
async def test_a_jsonb_string_other_properties_is_no_object(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`other_properties` holding a jsonb string (here double-encoded JSON) is
    read as {} like any other scalar, as the key move in SQL sees it: the
    layer is linked from its url alone or skipped, and the string stays as
    it was on the layer and on its project layer."""
    async with _world("jsonb_string", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        encoded = json.dumps(
            json.dumps({"layers": ["rivers"], "url": "https://maps.example.org/wms"})
        )
        from_url = await w.layer(
            user=anna,
            space=a,
            url=getmap("maps.example.org", "roads"),
            other_properties=encoded,
        )
        await w.link(from_url, encoded)
        # The layer would only be named inside the string.
        await w.layer(
            user=anna,
            space=a,
            url="https://maps.example.org/wms?SERVICE=WMS&REQUEST=GetMap",
            other_properties=encoded,
        )
        # Not a WFS copy: its `url` is inside a string.
        await w.layer(
            user=anna,
            space=a,
            type="feature",
            data_type="wfs",
            other_properties=encoded,
        )
        before = await w.snapshot()

        counts = await w.upgrade()
        links = await w.links()

        assert set(links) == {from_url}
        assert links[from_url].resource["layers"] == ["roads"]
        assert links[from_url].legend_urls is None
        assert (
            counts["layers_cleaned"],
            counts["links_cleaned"],
            counts["skipped_resources"],
        ) == (0, 0, 1)
        assert await w.snapshot() == before
        assert await w.props("layer", from_url) == json.loads(encoded)
        assert await w.backups() == {}


@pytest.mark.asyncio
async def test_downgrade_keeps_a_backfilled_connection_given_a_sign_in(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Apply merges `config`, so the backfilled flag survives an edit. A
    backfilled connection a user has since given a sign-in (an auth kind or
    a stored secret) stays on rollback with its edits; only its layers' rows
    go, and every layer gets its keys back. A plain one is removed. The next
    upgrade links the layers to the kept connections again."""
    async with _world("signed_in", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        layers = {
            host: await w.layer(
                user=anna,
                space=a,
                url=getmap(f"{host}.example.org", "roads"),
                other_properties={"layers": ["roads"], "tile_size": 256},
            )
            for host in ("plain", "basic", "stored")
        }
        before = await w.snapshot()

        await w.upgrade()
        links = await w.links()
        ids = {host: links[layer].connection_id for host, layer in layers.items()}
        await w.run(
            "UPDATE \"{s}\".connection SET auth_kind = 'basic', "
            "secret_encrypted = 'token', config = config || CAST(:extra AS jsonb) "
            "WHERE id = :id",
            extra=json.dumps({"title": "Basic"}),
            id=ids["basic"],
        )
        await w.run(
            "UPDATE \"{s}\".connection SET secret_encrypted = 'token' WHERE id = :id",
            id=ids["stored"],
        )

        await w.downgrade()
        connections = await w.connections()

        assert set(connections) == {ids["basic"], ids["stored"]}
        assert connections[ids["basic"]].config == {
            "backfilled": True,
            "title": "Basic",
        }
        assert connections[ids["basic"]].auth_kind == "basic"
        assert await w.links() == {}
        assert await w.snapshot() == before
        assert not await w.has_backup_table()

        counts = await w.upgrade()
        assert (
            counts["connections_reused"],
            counts["connections_created"],
            counts["layers_linked"],
        ) == (2, 1, 3)
        relinked = await w.links()
        assert relinked[layers["basic"]].connection_id == ids["basic"]
        assert relinked[layers["stored"]].connection_id == ids["stored"]


@pytest.mark.asyncio
async def test_wmts_rest_templates_keep_their_layer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A WMTS layer picked from capabilities: a REST template in WMTS order
    ({z}/{y}/{x}) with `other_properties.layers` keeps its layer, with the
    template as its connection's address, one connection per template."""
    async with _world("wmts_rest", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        templates = {
            name: f"https://tiles.example.org/wmts/1.0.0/{name}/default/"
            "GoogleMapsCompatible/{z}/{y}/{x}.png"
            for name in ("roads", "rivers")
        }
        layers = {
            name: await w.layer(
                user=anna,
                space=a,
                data_type="wmts",
                url=url,
                other_properties={"layers": [name]},
            )
            for name, url in templates.items()
        }

        counts = await w.upgrade()
        links = await w.links()
        connections = await w.connections()

        assert counts["connections_created"] == 2
        for name, layer_id in layers.items():
            assert links[layer_id].resource == {"layer": name}
            connection = connections[links[layer_id].connection_id]
            assert (connection.kind, connection.url) == ("wmts", templates[name])


@pytest.mark.asyncio
async def test_wms_templates_ask_for_512_px_images(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A linked WMS layer whose template asks for 256 px images (one WIDTH and
    one HEIGHT, in any case, both exactly 256) asks for 512 px instead, its
    names and every other parameter kept as they are, in order. Another size,
    only one of the two at 256, a repeated one, and a WMTS or XYZ url stay as
    they are. A second run changes nothing. The downgrade gives every url
    back; it cannot tell a template it resized from one at 512 px already, so
    those of the backfilled connections' layers (one linked later included)
    become 256 too, harmless since the web reads the size from WIDTH. The
    layers of a connection a user made are left alone."""
    async with _world("tiles", caplog) as w:
        anna = await w.user()
        a = await w.space(home=True)
        get_map = "https://maps.example.org/wms?SERVICE=WMS&REQUEST=GetMap&LAYERS="
        resized = {
            getmap("maps.example.org", "roads"): getmap(
                "maps.example.org", "roads"
            ).replace("WIDTH=256&HEIGHT=256", "WIDTH=512&HEIGHT=512"),
            "https://maps.example.org/wms?service=WMS&request=GetMap&layers=rivers"
            "&height=256&styles=&Width=256&bbox={bbox-epsg-3857}": (
                "https://maps.example.org/wms?service=WMS&request=GetMap"
                "&layers=rivers&height=512&styles=&Width=512&bbox={bbox-epsg-3857}"
            ),
        }
        large = f"{get_map}a&WIDTH=512&HEIGHT=512"
        kept = (
            large,
            f"{get_map}b&WIDTH=256&HEIGHT=512",
            f"{get_map}c&WIDTH=256",
            f"{get_map}d&MAX_WIDTH=256&HEIGHT=256",
            f"{get_map}e&WIDTH=256&HEIGHT=256.0",
            f"{get_map}f&WIDTH=256&width=256&HEIGHT=256",
        )
        wms = {
            await w.layer(user=anna, space=a, url=url): url for url in (*resized, *kept)
        }
        wmts = await w.layer(
            user=anna,
            space=a,
            data_type="wmts",
            url="https://maps.example.org/wmts?SERVICE=WMTS&REQUEST=GetTile"
            "&LAYER=roads&TILEMATRIXSET=g&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
            "&FORMAT=image/png&WIDTH=256&HEIGHT=256",
        )
        xyz = await w.layer(
            user=anna,
            space=a,
            data_type="xyz",
            url="https://tiles.example.org/{z}/{x}/{y}.png?width=256&height=256",
        )
        # A connection a user made, its layer at 512 px.
        own_layer = await w.layer(
            user=anna, space=a, url=f"{get_map}lakes&WIDTH=512&HEIGHT=512"
        )
        own = (
            await w.run(
                'INSERT INTO "{s}".connection (name, kind, url, delivery, user_id, '
                "space_id, folder_id, updated_at) VALUES ('Mine', 'wms', "
                "'https://maps.example.org/wms', 'browser', :user, :space, "
                ":folder, now()) RETURNING id",
                user=anna,
                space=a,
                folder=w.homes[a],
            )
        ).scalar_one()

        async def link(layer: UUID, connection: UUID, name: str) -> None:
            await w.run(
                'INSERT INTO "{s}".connection_layer (layer_id, connection_id, '
                "resource) VALUES (:layer, :connection, CAST(:resource AS jsonb))",
                layer=layer,
                connection=connection,
                resource=json.dumps({"layers": [name]}),
            )

        await link(own_layer, own, "lakes")
        before = await w.urls()

        counts = await w.upgrade()
        links = await w.links()
        upgraded = await w.urls()

        assert set(links) == {*wms, wmts, xyz, own_layer}
        assert counts["wms_tiles_512"] == 2
        assert upgraded == before | {
            layer: resized[url] for layer, url in wms.items() if url in resized
        }

        second = await w.upgrade()
        assert (second["layers_linked"], second["wms_tiles_512"]) == (0, 0)
        assert await w.urls() == upgraded

        # Added later through a backfilled connection, at 512 px.
        later_url = f"{get_map}forests&WIDTH=512&HEIGHT=512"
        later = await w.layer(user=anna, space=a, url=later_url)
        backfilled = links[next(iter(wms))].connection_id
        await link(later, backfilled, "forests")

        def small(url: str) -> str:
            return url.replace("WIDTH=512&HEIGHT=512", "WIDTH=256&HEIGHT=256")

        await w.downgrade()
        assert await w.urls() == before | {
            layer: small(url) for layer, url in wms.items() if url == large
        } | {later: small(later_url)}
        assert set(await w.links()) == {own_layer}

        again = await w.upgrade()
        assert again["wms_tiles_512"] == 4
        assert await w.urls() == upgraded | {later: later_url}
