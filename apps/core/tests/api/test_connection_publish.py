"""Connection layers in published snapshots, project exports and project
imports (connections spec section 12).

A published snapshot stores the project's layer reads: the connection
summary, its state and, for browser delivery, the legend URLs; never a
resource, and a server delivered layer has no url. Fixing a connection's
address (`POST /connection/{id}/apply`) patches the affected entries of every
published snapshot in the same transaction, and nothing else in them.

The export and import halves run goatlib's tool code against this schema
(as `tests/authz/test_template_copy.py` does), so their SQL meets the real
tables and the real `can` function: an archive lists the connections its
layers draw from without any sign-in or stored description, and an import
reuses a readable connection or creates one that waits for its sign-in.
"""

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud.crud_project import patch_public_snapshots
from core.db.models.organization import Organization
from core.db.models.space import Space, SpaceDefaultRole, SpaceKind
from core.db.models.team import Team
from core.db.models.user import User
from core.db.session import session_manager
from cryptography.fernet import Fernet
from goatlib.tools.project_export import ProjectExportRunner, archive_files
from goatlib.tools.project_import import ProjectImportRunner
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import _personal_space, insert_connection

# The authorization fixtures (seeded roles, users), made visible to pytest in
# this module.
authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org
make_team = authz_fixtures.make_team
make_space = authz_fixtures.make_space

API = settings.API_V2_STR
URL = f"{API}/connection"
RASTER = f"{API}/layer/raster"
S = settings.SCHEMA
API_KEY = "k-publish-s3cr3t-7731"


@pytest.fixture(autouse=True)
def secrets_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """A fresh Fernet key for every test, and no private hosts."""
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(key))
    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "")
    return key


def _host() -> str:
    """A host of its own per test: rows of earlier tests never match."""
    return f"geo-{uuid4().hex[:8]}.example.org"


def _getmap(host: str, layer: str) -> str:
    return (
        f"https://{host}/wms?bbox={{bbox-epsg-3857}}&SERVICE=WMS&REQUEST=GetMap"
        f"&LAYERS={layer}&STYLES=&FORMAT=image/png&CRS=EPSG:3857"
    )


def _legend(host: str, layer: str) -> str:
    return f"https://{host}/wms?REQUEST=GetLegendGraphic&LAYER={layer}"


def _style(host: str, layer: str) -> list[dict[str, Any]]:
    return [{"name": "default", "title": "Default", "legend_url": _legend(host, layer)}]


async def _space_of(db: AsyncSession, folder_id: Any) -> UUID:
    return (
        await db.execute(
            text(f"SELECT space_id FROM {S}.folder WHERE id = :id"),
            {"id": UUID(str(folder_id))},
        )
    ).scalar_one()


async def _create_connection(
    client: AsyncClient, db: AsyncSession, folder: dict[str, Any], **body: Any
) -> dict[str, Any]:
    r = await client.post(
        URL,
        json={
            "name": "Geodata",
            "kind": "wms",
            "url": f"https://{_host()}/wms",
            "space_id": str(await _space_of(db, folder["id"])),
            "delivery": "browser",
            **body,
        },
    )
    assert r.status_code == 201, r.text
    return dict(r.json())


async def _add_layer(
    client: AsyncClient,
    folder: dict[str, Any],
    connection_id: str,
    *,
    name: str,
    host: str | None = None,
) -> str:
    """A WMS layer of the connection showing service layer `name`; with
    `host`, drawn by the browser from that host, with a legend and a style."""
    body: dict[str, Any] = {
        "folder_id": str(folder["id"]),
        "name": "Aerial",
        "type": "raster",
        "data_type": "wms",
        "connection_id": connection_id,
        "resource": {"layers": [name]},
    }
    if host is not None:
        body["url"] = _getmap(host, name)
        body["legend_urls"] = [_legend(host, name)]
        body["styles"] = _style(host, name)
    r = await client.post(RASTER, json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def _project(client: AsyncClient, folder: dict[str, Any], *layers: str) -> str:
    r = await client.post(
        f"{API}/project",
        json={
            "name": "Connections",
            "folder_id": str(folder["id"]),
            "initial_view_state": {
                "latitude": 48.15,
                "longitude": 11.57,
                "zoom": 12,
                "min_zoom": 0,
                "max_zoom": 20,
                "bearing": 0,
                "pitch": 0,
            },
        },
    )
    assert r.status_code in (200, 201), r.text
    project_id = str(r.json()["id"])
    if layers:
        r = await client.post(
            f"{API}/project/{project_id}/layer", params={"layer_ids": list(layers)}
        )
        assert r.status_code == 200, r.text
    return project_id


async def _publish(client: AsyncClient, project_id: str) -> None:
    r = await client.post(f"{API}/project/{project_id}/publish")
    assert r.status_code in (200, 201), r.text


async def _stored_config(db: AsyncSession, project_id: str) -> str:
    return str(
        (
            await db.execute(
                text(
                    f"SELECT config::text FROM {S}.project_public WHERE project_id = :p"
                ),
                {"p": UUID(project_id)},
            )
        ).scalar_one()
    )


async def _public(client: AsyncClient, project_id: str) -> tuple[str, dict[str, Any]]:
    """The public project as text and its layer entries by layer id."""
    r = await client.get(f"{API}/project/{project_id}/public")
    assert r.status_code == 200, r.text
    return r.text, {row["layer_id"]: row for row in r.json()["config"]["layers"]}


async def _token(db: AsyncSession, connection_id: str) -> str:
    return str(
        (
            await db.execute(
                text(f"SELECT secret_encrypted FROM {S}.connection WHERE id = :id"),
                {"id": UUID(connection_id)},
            )
        ).scalar_one()
    )


SNAPSHOT_FIELDS = (
    "url",
    "connection",
    "connection_state",
    "connection_legend_urls",
    "connection_styles",
)


# --- published snapshots -----------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_has_no_resource_and_null_url(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection = await _create_connection(
        client,
        db_session,
        folder,
        auth_kind="api_key",
        secret={"key": API_KEY},
        config={"api_key_in": "header", "api_key_name": "X-Key"},
    )
    service_layer = f"orthophoto-{uuid4().hex[:10]}"
    layer = await _add_layer(client, folder, connection["id"], name=service_layer)
    project_id = await _project(client, folder, layer)
    await _publish(client, project_id)

    stored = await _stored_config(db_session, project_id)
    text_, entries = await _public(client, project_id)
    token = await _token(db_session, connection["id"])
    for body in (stored, text_):
        assert "resource" not in body
        assert "type_name" not in body
        assert service_layer not in body
        assert API_KEY not in body and token not in body
        assert connection["url"] not in body
    # The public route leaves out what is None; the stored entry has it.
    (stored_entry,) = [
        row for row in json.loads(stored)["layers"] if row["layer_id"] == layer
    ]
    assert "url" in stored_entry and stored_entry["url"] is None
    assert stored_entry["connection_legend_urls"] is None
    entry = entries[layer]
    assert entry.get("url") is None
    assert entry["connection"]["delivery"] == "server"
    assert entry["connection_state"] == "ok"
    assert entry.get("connection_legend_urls") is None


@pytest.mark.asyncio
async def test_snapshot_browser_layer_has_legends(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    host = _host()
    connection = await _create_connection(
        client, db_session, folder, url=f"https://{host}/wms"
    )
    layer = await _add_layer(client, folder, connection["id"], name="a", host=host)
    project_id = await _project(client, folder, layer)
    await _publish(client, project_id)

    _, entries = await _public(client, project_id)
    entry = entries[layer]
    assert entry["url"] == _getmap(host, "a")
    assert entry["connection"]["delivery"] == "browser"
    assert entry["connection_legend_urls"] == [_legend(host, "a")]
    assert entry["connection_styles"] == _style(host, "a")


@pytest.mark.asyncio
async def test_apply_patches_snapshot(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """The affected entries take the new address, legends and styles; an
    edit made after publishing stays unpublished, and an entry of another
    connection is left byte for byte."""
    folder = fixture_get_home_folder
    old_host, new_host, other_host = _host(), _host(), _host()
    connection = await _create_connection(
        client, db_session, folder, url=f"https://{old_host}/wms"
    )
    a = await _add_layer(client, folder, connection["id"], name="a", host=old_host)
    b = await _add_layer(client, folder, connection["id"], name="b", host=old_host)
    other = await _create_connection(
        client, db_session, folder, url=f"https://{other_host}/wms"
    )
    c = await _add_layer(client, folder, other["id"], name="c", host=other_host)
    project_id = await _project(client, folder, a, b, c)
    await _publish(client, project_id)
    _, before = await _public(client, project_id)

    # Unpublished edits: a new name for `a` in the project, a new address for
    # `c`'s layer. Neither may reach the snapshot through the patch.
    await db_session.execute(
        text(
            f"UPDATE {S}.layer_project SET name = 'Renamed after publishing' "
            "WHERE layer_id = :id"
        ),
        {"id": UUID(a)},
    )
    await db_session.execute(
        text(f"UPDATE {S}.layer SET url = :url WHERE id = :id"),
        {"url": _getmap(_host(), "c"), "id": UUID(c)},
    )
    await db_session.commit()

    r = await client.post(
        f"{URL}/{connection['id']}/apply",
        json={
            "url": f"https://{new_host}/wms",
            "layers": [
                {
                    "layer_id": layer_id,
                    "offered": True,
                    "url": _getmap(new_host, name),
                    "legend_urls": [_legend(new_host, name)],
                    "styles": _style(new_host, name),
                }
                for layer_id, name in ((a, "a"), (b, "b"))
            ],
        },
    )
    assert r.status_code == 200, r.text

    text_, after = await _public(client, project_id)
    assert old_host not in text_
    r = await client.get(f"{API}/project/{project_id}/layer")
    assert r.status_code == 200, r.text
    reads = {row["layer_id"]: row for row in r.json()}
    for layer_id, name in ((a, "a"), (b, "b")):
        entry = after[layer_id]
        assert entry["url"] == _getmap(new_host, name)
        assert entry["connection_legend_urls"] == [_legend(new_host, name)]
        assert entry["connection_styles"] == _style(new_host, name)
        assert entry["connection"]["status"] == "unknown"
        # A patched entry says what a fresh read says (both routes leave out
        # what is None).
        for key in SNAPSHOT_FIELDS:
            assert entry.get(key) == reads[layer_id].get(key), key
        # Everything else is as published.
        rest = {k: v for k, v in entry.items() if k not in SNAPSHOT_FIELDS}
        assert rest == {
            k: v for k, v in before[layer_id].items() if k not in SNAPSHOT_FIELDS
        }
    assert after[a]["name"] == before[a]["name"] != "Renamed after publishing"
    assert after[c] == before[c]


@pytest.mark.asyncio
async def test_server_apply_patches_snapshot(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A switch to server delivery leaves no address or legend of the layer
    in the snapshot; the style names stay."""
    folder = fixture_get_home_folder
    host = _host()
    connection = await _create_connection(
        client, db_session, folder, url=f"https://{host}/wms"
    )
    layer = await _add_layer(client, folder, connection["id"], name="a", host=host)
    project_id = await _project(client, folder, layer)
    await _publish(client, project_id)

    r = await client.post(
        f"{URL}/{connection['id']}/apply", json={"delivery": "server"}
    )
    assert r.status_code == 200, r.text

    text_, entries = await _public(client, project_id)
    entry = entries[layer]
    assert entry.get("url") is None
    assert entry["connection"]["delivery"] == "server"
    assert entry.get("connection_legend_urls") is None
    # The public route leaves out what is None; the stored entry has it.
    assert entry["connection_styles"] == [{"name": "default", "title": "Default"}]
    (stored_entry,) = [
        row
        for row in json.loads(await _stored_config(db_session, project_id))["layers"]
        if row["layer_id"] == layer
    ]
    assert stored_entry["url"] is None
    assert stored_entry["connection_legend_urls"] is None
    assert stored_entry["connection_styles"] == [
        {"name": "default", "title": "Default", "legend_url": None}
    ]
    assert _getmap(host, "a") not in text_ and _legend(host, "a") not in text_


@pytest.mark.asyncio
async def test_patch_runs_in_the_callers_transaction(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """Every published project with the layer is patched, from rows the
    transaction wrote, and a rollback takes the patch with it."""
    folder = fixture_get_home_folder
    host = _host()
    connection = await _create_connection(
        client, db_session, folder, url=f"https://{host}/wms"
    )
    layer = await _add_layer(client, folder, connection["id"], name="a", host=host)
    first = await _project(client, folder, layer)
    second = await _project(client, folder, layer)
    unrelated = await _project(client, folder)
    for project_id in (first, second, unrelated):
        await _publish(client, project_id)
    published = {p: await _stored_config(db_session, p) for p in (first, second)}
    moved = _getmap(_host(), "a")

    class RollbackError(Exception):
        pass

    with pytest.raises(RollbackError):
        async with session_manager.transaction() as conn:
            await conn.execute(
                text(f"UPDATE {S}.layer SET url = :url WHERE id = :id"),
                {"url": moved, "id": UUID(layer)},
            )
            assert await patch_public_snapshots(conn, [UUID(layer)]) == 2
            raise RollbackError
    for project_id, config in published.items():
        assert await _stored_config(db_session, project_id) == config

    async with session_manager.transaction() as conn:
        await conn.execute(
            text(f"UPDATE {S}.layer SET url = :url WHERE id = :id"),
            {"url": moved, "id": UUID(layer)},
        )
        assert await patch_public_snapshots(conn, [UUID(layer)]) == 2
        assert await patch_public_snapshots(conn, [uuid4()]) == 0
        assert await patch_public_snapshots(conn, []) == 0
    for project_id in (first, second):
        _, entries = await _public(client, project_id)
        assert entries[layer]["url"] == moved


@pytest.mark.asyncio
async def test_patch_handles_every_shape_of_snapshot(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A layer shown twice in one snapshot is patched in both entries; a
    locked entry is left as it is; and a published row whose `layers` is not
    an array is never read as one, so it cannot fail the apply."""
    folder = fixture_get_home_folder
    old_host, new_host = _host(), _host()
    connection = await _create_connection(
        client, db_session, folder, url=f"https://{old_host}/wms"
    )
    layer = await _add_layer(client, folder, connection["id"], name="a", host=old_host)
    project_id = await _project(client, folder, layer)
    odd_project = await _project(client, folder, layer)
    for published in (project_id, odd_project):
        await _publish(client, published)
    # The entry twice, and a third copy marked locked.
    await db_session.execute(
        text(
            f"UPDATE {S}.project_public SET config = jsonb_set(config, '{{layers}}', "
            "jsonb_build_array(config -> 'layers' -> 0, config -> 'layers' -> 0, "
            "(config -> 'layers' -> 0) || jsonb_build_object('locked', true))) "
            "WHERE project_id = :p"
        ),
        {"p": UUID(project_id)},
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.project_public SET config = jsonb_set(config, '{{layers}}', "
            "CAST(:odd AS jsonb)) WHERE project_id = :p"
        ),
        {"odd": json.dumps({"not": "an array"}), "p": UUID(odd_project)},
    )
    await db_session.commit()
    odd_before = await _stored_config(db_session, odd_project)

    r = await client.post(
        f"{URL}/{connection['id']}/apply",
        json={
            "url": f"https://{new_host}/wms",
            "layers": [
                {
                    "layer_id": layer,
                    "offered": True,
                    "url": _getmap(new_host, "a"),
                    "legend_urls": [_legend(new_host, "a")],
                    "styles": _style(new_host, "a"),
                }
            ],
        },
    )
    assert r.status_code == 200, r.text

    first, second, locked = json.loads(await _stored_config(db_session, project_id))[
        "layers"
    ]
    for entry in (first, second):
        assert entry["url"] == _getmap(new_host, "a")
        assert entry["connection_legend_urls"] == [_legend(new_host, "a")]
    assert locked["locked"] is True
    assert locked["url"] == _getmap(old_host, "a")
    assert await _stored_config(db_session, odd_project) == odd_before


# --- export and import, against this schema -----------------------------------


def _connect_args() -> dict[str, Any]:
    assert settings.ASYNC_SQLALCHEMY_DATABASE_URI is not None
    url = make_url(settings.ASYNC_SQLALCHEMY_DATABASE_URI)
    return {
        "host": url.host,
        "port": url.port,
        "user": url.username,
        "password": url.password,
        "database": url.database,
    }


def _tool_settings(**extra: Any) -> MagicMock:
    """What a tools worker has: this schema, this database, GOAT's storage."""
    values: dict[str, Any] = {
        "customer_schema": S,
        "s3_public_endpoint_url": None,
        "s3_endpoint_url": None,
        **extra,
    }
    return MagicMock(
        postgres_connect_args=MagicMock(return_value=_connect_args()), **values
    )


async def _export(project_id: str, user_id: UUID) -> dict[str, str]:
    """The archive's JSON files as the export writes them, path -> text."""
    runner = ProjectExportRunner()
    runner.settings = _tool_settings()
    metadata = await runner._gather_metadata(project_id, str(user_id))
    return {
        name: json.dumps(content, indent=2, default=str)
        for name, content in archive_files(metadata).items()
    }


async def _import(
    archive_dir: Path,
    files: dict[str, Any],
    folder_id: Any,
    user_id: UUID,
    *,
    project_id: str | None = None,
    **tool_settings: Any,
) -> dict[str, str]:
    """Import the archive into the folder as the user (as project
    `project_id` when given); old id -> new id."""
    for name, content in files.items():
        path = archive_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
    runner = ProjectImportRunner()
    runner.settings = _tool_settings(**tool_settings)
    id_map = runner._generate_id_mapping(archive_dir)
    await runner._insert_pg_records(
        archive_dir=archive_dir,
        id_map=id_map,
        new_project_id=project_id or str(uuid4()),
        new_user_id=str(user_id),
        target_folder_id=str(folder_id),
    )
    return id_map


def _raster(
    layer_id: str, data_type: str, url: str | None, **extra: Any
) -> dict[str, Any]:
    return {
        "id": layer_id,
        "name": f"Layer {layer_id[:8]}",
        "type": "raster",
        "data_type": data_type,
        "url": url,
        **extra,
    }


def _archive(
    layers: list[dict[str, Any]],
    *,
    connections: list[dict[str, Any]] | None = None,
    connection_layers: list[dict[str, Any]] | None = None,
    link_properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """An archive's JSON files: one project link per layer; `connections.json`
    only when `connections` is given (an archive before connections has
    none)."""
    files: dict[str, Any] = {
        "project.json": {"name": "Imported"},
        "layers/index.json": {"layers": layers},
        "layer_project_links.json": {
            "links": [
                {
                    "id": index + 1,
                    "layer_id": layer["id"],
                    "name": layer["name"],
                    "order": index,
                    "other_properties": link_properties,
                }
                for index, layer in enumerate(layers)
            ]
        },
        "layer_groups.json": {"groups": []},
    }
    if connections is not None:
        files["connections.json"] = {
            "connections": connections,
            "connection_layers": connection_layers or [],
        }
    return files


def _exported_connection(connection_id: str, host: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": connection_id,
        "kind": "wms",
        "name": "Geodata",
        "url": f"https://{host}/wms",
        "config": {},
        "delivery": "browser",
        "auth_kind": "none",
        **extra,
    }


def _exported_link(
    layer_id: str, connection_id: str | None, **extra: Any
) -> dict[str, Any]:
    return {
        "layer_id": layer_id,
        "connection_id": connection_id,
        "resource": {"layers": ["a"]},
        "legend_urls": None,
        "styles": None,
        "state": "ok",
        **extra,
    }


async def _imported_layer(db: AsyncSession, layer_id: str) -> Any:
    """The imported layer with its link, its project link's properties and
    its connection."""
    return (
        await db.execute(
            text(
                "SELECT l.url, l.other_properties, lp.other_properties AS link_properties, "
                "cl.connection_id, cl.resource, cl.legend_urls, cl.styles, cl.state, "
                "c.name, c.kind, c.url AS connection_url, c.delivery, c.auth_kind, "
                "c.status, c.user_id, c.space_id, c.folder_id, c.secret_encrypted, "
                "c.secret_hint, c.service_description, c.described_at, c.config, "
                "c.updated_at "
                f"FROM {S}.layer l "
                f"JOIN {S}.layer_project lp ON lp.layer_id = l.id "
                f"LEFT JOIN {S}.connection_layer cl ON cl.layer_id = l.id "
                f"LEFT JOIN {S}.connection c ON c.id = cl.connection_id "
                "WHERE l.id = :id"
            ),
            {"id": UUID(layer_id)},
        )
    ).one()


async def _connections_at(db: AsyncSession, host: str) -> list[UUID]:
    return list(
        (
            await db.execute(
                text(
                    f"SELECT id FROM {S}.connection WHERE url ILIKE :pattern "
                    "ORDER BY created_at"
                ),
                {"pattern": f"%{host}%"},
            )
        ).scalars()
    )


async def _home(db: AsyncSession, folder: dict[str, Any]) -> UUID:
    return (
        await db.execute(
            text(
                f"SELECT id FROM {S}.folder WHERE space_id = :s AND parent_id IS NULL "
                "AND name = 'home' AND deleted_at IS NULL"
            ),
            {"s": await _space_of(db, folder["id"])},
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_export_has_connections_without_secret(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection = await _create_connection(
        client,
        db_session,
        folder,
        name="Orthophotos",
        auth_kind="api_key",
        secret={"key": API_KEY},
        config={"api_key_in": "header", "api_key_name": "X-Key"},
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET service_description = CAST(:d AS jsonb), "
            "described_at = now() WHERE id = :id"
        ),
        {"d": json.dumps({"title": "stored-marker"}), "id": UUID(connection["id"])},
    )
    await db_session.commit()
    layer = await _add_layer(client, folder, connection["id"], name="ortho")
    project_id = await _project(client, folder, layer)

    files = await _export(project_id, fixture_create_user)

    index = json.loads(files["connections.json"])
    (exported,) = index["connections"]
    # Format 1.3: a single kind connection holds no services.
    assert exported == {
        "id": connection["id"],
        "kind": "wms",
        "name": "Orthophotos",
        "url": connection["url"],
        "config": {"api_key_in": "header", "api_key_name": "X-Key"},
        "delivery": "server",
        "auth_kind": "api_key",
        "children": [],
    }
    (link,) = index["connection_layers"]
    assert link == {
        "layer_id": layer,
        "connection_id": connection["id"],
        "resource": {"layers": ["ortho"], "styles": []},
        "legend_urls": None,
        "styles": None,
        "state": "ok",
    }
    token = await _token(db_session, connection["id"])
    for name, body in files.items():
        for forbidden in (
            "secret",
            API_KEY,
            token,
            "stored-marker",
            "service_description",
            "described_at",
        ):
            assert forbidden not in body, (name, forbidden)


@pytest.mark.asyncio
async def test_export_leaves_out_connections_it_cannot_carry(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    make_user: Any,
) -> None:
    """A connection in the trash, or one the exporter cannot read, is not in
    the archive, and neither are its layers' links (their resources): those
    layers are exported unlinked."""
    folder = fixture_get_home_folder
    host = _host()
    trashed = await _create_connection(
        client, db_session, folder, url=f"https://{host}/wms"
    )
    trashed_layer = await _add_layer(client, folder, trashed["id"], name="t", host=host)
    foreign_layer = await _add_layer(client, folder, trashed["id"], name="f", host=host)
    await db_session.execute(
        text(f"UPDATE {S}.connection SET deleted_at = now() WHERE id = :id"),
        {"id": UUID(trashed["id"])},
    )
    stranger: User = await make_user()
    space = await _personal_space(db_session, stranger)
    foreign_host = _host()
    foreign = await insert_connection(
        db_session, space, None, stranger.id, url=f"https://{foreign_host}/wms"
    )
    await db_session.execute(
        text(f"UPDATE {S}.connection_layer SET connection_id = :c WHERE layer_id = :l"),
        {"c": foreign, "l": UUID(foreign_layer)},
    )
    await db_session.commit()
    project_id = await _project(client, folder, trashed_layer, foreign_layer)

    files = await _export(project_id, fixture_create_user)

    index = json.loads(files["connections.json"])
    assert index == {"connections": [], "connection_layers": []}
    assert {
        layer["id"] for layer in json.loads(files["layers/index.json"])["layers"]
    } == {
        trashed_layer,
        foreign_layer,
    }
    assert all(foreign_host not in body for body in files.values())


@pytest.mark.asyncio
async def test_import_round_trip_reuses_readable_connections(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    roles: dict[str, UUID],
    make_user: Any,
    tmp_path: Path,
) -> None:
    """Same normalised address, kind, sign-in kind and delivery: a connection
    in the target space or shared with the importer is reused; one the
    importer cannot read is not, nor one with another delivery, and a new
    one is made instead."""
    folder = fixture_get_home_folder
    own_host, shared_host, foreign_host = _host(), _host(), _host()
    browser_host = _host()
    space_id = await _space_of(db_session, folder["id"])
    own = await insert_connection(
        db_session,
        space_id,
        UUID(str(folder["id"])),
        fixture_create_user,
        url=f"https://{own_host.upper()}/wms?map=a",
    )
    browser = await insert_connection(
        db_session,
        space_id,
        UUID(str(folder["id"])),
        fixture_create_user,
        url=f"https://{browser_host}/wms",
    )
    stranger: User = await make_user()
    space = await _personal_space(db_session, stranger)
    shared = await insert_connection(
        db_session, space, None, stranger.id, url=f"https://{shared_host}/wms"
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, "
            "grantee_type, grantee_id, role_id) "
            "VALUES ('connection', :r, 'user', :u, :role)"
        ),
        {"r": shared, "u": fixture_create_user, "role": roles["connection-viewer"]},
    )
    foreign = await insert_connection(
        db_session, space, None, stranger.id, url=f"https://{foreign_host}/wms"
    )
    await db_session.commit()

    ids = [str(uuid4()) for _ in range(4)]
    old = [str(uuid4()) for _ in range(4)]
    layers = [
        _raster(ids[0], "wms", _getmap(own_host, "a")),
        _raster(ids[1], "wms", _getmap(shared_host, "a")),
        _raster(ids[2], "wms", _getmap(foreign_host, "a")),
        _raster(ids[3], "wms", None),
    ]
    files = _archive(
        layers,
        connections=[
            _exported_connection(
                old[0], own_host, url=f"https://{own_host}:443/wms?SERVICE=WMS&map=a"
            ),
            _exported_connection(old[1], shared_host),
            _exported_connection(old[2], foreign_host),
            _exported_connection(old[3], browser_host, delivery="server"),
        ],
        connection_layers=[_exported_link(i, o) for i, o in zip(ids, old)],
    )
    id_map = await _import(tmp_path, files, folder["id"], fixture_create_user)

    rows = [await _imported_layer(db_session, id_map[i]) for i in ids]
    assert rows[0].connection_id == own
    assert rows[1].connection_id == shared
    assert rows[2].connection_id not in (None, foreign)
    assert rows[2].user_id == fixture_create_user
    assert rows[3].connection_id not in (None, browser)
    assert (rows[3].delivery, rows[3].url) == ("server", None)
    assert await _connections_at(db_session, own_host) == [own]
    assert await _connections_at(db_session, shared_host) == [shared]
    assert len(await _connections_at(db_session, foreign_host)) == 2
    assert len(await _connections_at(db_session, browser_host)) == 2


@pytest.mark.asyncio
async def test_import_round_trip_creates_needs_sign_in(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    tmp_path: Path,
) -> None:
    """Exported from one project and imported into the same space: the
    browser connection is reused; the signed-in one, moved to the trash in
    the meantime, arrives anew without its sign-in or stored description,
    and every link and its layer are written."""
    folder = fixture_get_home_folder
    host = _host()
    browser = await _create_connection(
        client, db_session, folder, url=f"https://{host}/wms"
    )
    browser_layer = await _add_layer(client, folder, browser["id"], name="a", host=host)
    server = await _create_connection(
        client,
        db_session,
        folder,
        auth_kind="api_key",
        secret={"key": API_KEY},
    )
    server_layer = await _add_layer(client, folder, server["id"], name="s")
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET service_description = CAST(:d AS jsonb), "
            "described_at = now() WHERE id = :id"
        ),
        {"d": json.dumps({"title": "stored-marker"}), "id": UUID(server["id"])},
    )
    await db_session.commit()
    project_id = await _project(client, folder, browser_layer, server_layer)
    files = await _export(project_id, fixture_create_user)
    await db_session.execute(
        text(f"UPDATE {S}.connection SET deleted_at = now() WHERE id = :id"),
        {"id": UUID(server["id"])},
    )
    await db_session.commit()

    imported_project = str(uuid4())
    id_map = await _import(
        tmp_path,
        files,
        folder["id"],
        fixture_create_user,
        project_id=imported_project,
    )

    imported_browser = await _imported_layer(db_session, id_map[browser_layer])
    assert imported_browser.connection_id == UUID(browser["id"])
    assert imported_browser.url == _getmap(host, "a")
    assert imported_browser.legend_urls == [_legend(host, "a")]
    assert imported_browser.styles == _style(host, "a")
    assert imported_browser.state == "ok"

    imported_server = await _imported_layer(db_session, id_map[server_layer])
    assert imported_server.connection_id not in (None, UUID(server["id"]))
    assert imported_server.url is None
    assert imported_server.state == "ok"
    assert imported_server.resource == {"layers": ["s"], "styles": []}
    assert imported_server.status == "needs_sign_in"
    assert imported_server.delivery == "server"
    assert imported_server.auth_kind == "api_key"
    assert imported_server.connection_url == server["url"]
    assert imported_server.user_id == fixture_create_user
    assert imported_server.space_id == await _space_of(db_session, folder["id"])
    assert imported_server.folder_id == await _home(db_session, folder)
    assert imported_server.secret_encrypted is None
    assert imported_server.secret_hint is None
    assert imported_server.service_description is None
    assert imported_server.described_at is None
    assert imported_server.updated_at is not None

    # The imported project reads like any other: the server layer waits for
    # its sign-in, the browser layer is drawn.
    r = await client.get(f"{API}/project/{imported_project}/layer")
    assert r.status_code == 200, r.text
    reads = {row["layer_id"]: row for row in r.json()}
    assert reads[id_map[server_layer]]["connection_state"] == "needs_sign_in"
    assert reads[id_map[server_layer]].get("url") is None
    assert reads[id_map[browser_layer]]["connection_state"] == "ok"
    assert reads[id_map[browser_layer]]["connection_legend_urls"] == [
        _legend(host, "a")
    ]
    assert "resource" not in r.text and API_KEY not in r.text


@pytest.mark.asyncio
async def test_import_links_and_strips_service_keys(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    tmp_path: Path,
) -> None:
    """A linked layer keeps no service keys in its layer row or project link;
    a server delivered one draws through GOAT whatever the archive says."""
    folder = fixture_get_home_folder
    host, server_host = _host(), _host()
    keys = {
        "layers": ["a"],
        "legend_urls": [_legend(host, "a")],
        "service_styles": [{"name": "x"}],
        "srs": "EPSG:3857",
        "tile_size": 512,
    }
    browser_id, server_id = str(uuid4()), str(uuid4())
    browser_conn, server_conn = str(uuid4()), str(uuid4())
    files = _archive(
        [
            _raster(browser_id, "wms", _getmap(host, "a"), other_properties=keys),
            _raster(server_id, "wms", _getmap(server_host, "a"), other_properties=keys),
        ],
        connections=[
            _exported_connection(browser_conn, host),
            _exported_connection(
                server_conn,
                server_host,
                delivery="server",
                auth_kind="basic",
                secret_encrypted="gAAAAA-not-for-import",
                secret_hint={"username": "ann"},
                service_description={"title": "stored-marker"},
            ),
        ],
        connection_layers=[
            _exported_link(
                browser_id,
                browser_conn,
                legend_urls=[_legend(host, "a")],
                styles=_style(host, "a"),
            ),
            _exported_link(
                server_id,
                server_conn,
                legend_urls=[_legend(server_host, "a")],
                styles=_style(server_host, "a"),
            ),
        ],
        link_properties=keys,
    )
    id_map = await _import(tmp_path, files, folder["id"], fixture_create_user)

    browser = await _imported_layer(db_session, id_map[browser_id])
    server = await _imported_layer(db_session, id_map[server_id])
    for row in (browser, server):
        assert row.connection_id is not None
        assert row.other_properties == {"tile_size": 512}
        assert row.link_properties == {"tile_size": 512}
    assert browser.url == _getmap(host, "a")
    assert browser.legend_urls == [_legend(host, "a")]
    assert browser.styles == _style(host, "a")
    assert browser.status == "unknown"
    assert server.url is None
    assert server.legend_urls is None
    assert server.styles == [
        {"name": "default", "title": "Default", "legend_url": None}
    ]
    assert server.status == "needs_sign_in"
    assert server.secret_encrypted is None and server.secret_hint is None
    assert server.service_description is None


@pytest.mark.asyncio
async def test_import_old_archive_places_service_keys(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    tmp_path: Path,
) -> None:
    """An archive before connections: its WMS, WMTS and XYZ rasters and its
    COGs outside GOAT's storage are drawn from browser connections, one per
    address; a layer no resource can be read from, and a COG on GOAT's
    storage, stay as they were."""
    folder = fixture_get_home_folder
    wms_host, xyz_host, cog_host = _host(), _host(), _host()
    storage = "files-" + uuid4().hex[:6] + ".example.com"
    keys = {
        "layers": ["a"],
        "legend_urls": [_legend(wms_host, "a")],
        "service_styles": [
            {"name": "default", "title": "Default", "legendUrl": _legend(wms_host, "a")}
        ],
        "tile_size": 512,
    }
    first, second, tiles, cog, own_cog, no_layer = (str(uuid4()) for _ in range(6))
    xyz_url = f"https://{xyz_host}/tiles/{{z}}/{{x}}/{{y}}.png"
    files = _archive(
        [
            _raster(first, "wms", _getmap(wms_host, "a"), other_properties=keys),
            _raster(second, "wms", _getmap(wms_host, "a"), other_properties=keys),
            _raster(tiles, "xyz", xyz_url, other_properties={"tile_size": 256}),
            _raster(cog, "cog", f"https://{cog_host}/dem.tif"),
            _raster(own_cog, "cog", f"https://{storage}/goat/dem.tif"),
            _raster(
                no_layer,
                "wms",
                f"https://{wms_host}/wms?SERVICE=WMS&REQUEST=GetMap",
                other_properties={"legend_urls": [_legend(wms_host, "a")]},
            ),
        ],
        link_properties=keys,
    )
    id_map = await _import(
        tmp_path,
        files,
        folder["id"],
        fixture_create_user,
        s3_public_endpoint_url=f"https://{storage}",
    )

    rows = {
        layer_id: await _imported_layer(db_session, id_map[layer_id])
        for layer_id in (first, second, tiles, cog, own_cog, no_layer)
    }
    (wms_connection,) = await _connections_at(db_session, wms_host)
    for layer_id in (first, second):
        row = rows[layer_id]
        assert row.connection_id == wms_connection
        assert row.name == f"{wms_host} (WMS)"
        assert row.connection_url == f"https://{wms_host}/wms"
        assert (row.delivery, row.auth_kind, row.status) == (
            "browser",
            "none",
            "unknown",
        )
        assert row.folder_id == await _home(db_session, folder)
        assert row.url == _getmap(wms_host, "a")
        assert row.resource == {
            "layers": ["a"],
            "styles": [""],
            "format": "image/png",
            "crs": "EPSG:3857",
        }
        assert row.legend_urls == [_legend(wms_host, "a")]
        assert row.styles == _style(wms_host, "a")
        assert row.other_properties == {"tile_size": 512}
        assert row.link_properties == {"tile_size": 512}
    assert rows[tiles].kind == "xyz" and rows[tiles].resource == {}
    assert rows[tiles].url == xyz_url
    assert (
        rows[cog].kind == "cog"
        and rows[cog].connection_url == f"https://{cog_host}/dem.tif"
    )
    for layer_id in (own_cog, no_layer):
        assert rows[layer_id].connection_id is None
    assert rows[no_layer].other_properties == {"legend_urls": [_legend(wms_host, "a")]}
    assert rows[no_layer].link_properties == keys


@pytest.mark.asyncio
async def test_import_survives_what_cannot_be_stored(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    tmp_path: Path,
) -> None:
    """A connection or link that does not validate (a NUL character, an
    address urllib rejects, a user name in the address, a resource of another
    kind) leaves its layer unlinked; the import itself goes through."""
    folder = fixture_get_home_folder
    host = _host()
    cases: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
        "nul in the address": (
            {"url": f"https://{host}/wms?map=a\u0000b"},
            {},
        ),
        "nul in the resource": ({}, {"resource": {"layers": ["a\u0000b"]}}),
        "unknown resource field": ({}, {"resource": {"layers": ["a"], "url": "x"}}),
        "address urllib rejects": ({"url": "https://[::1/wms"}, {}),
        "user name in the address": ({"url": f"https://ann:pw@{host}/wms"}, {}),
        "unknown kind": ({"kind": "gopher"}, {}),
        "nul in the name": ({"name": "Geo\u0000data"}, {}),
        "nul in the settings": ({"config": {"title": "a\u0000b"}}, {}),
        "unknown state": ({}, {"state": "maybe"}),
        "no connection": ({}, {"connection_id": None}),
        "a connection the archive does not list": ({}, {"connection_id": "x"}),
        "another kind's layer": ({"kind": "wmts"}, {}),
    }
    layers: list[dict[str, Any]] = []
    connections: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    by_case: dict[str, str] = {}
    for case, (connection_fields, link_fields) in cases.items():
        layer_id, connection_id = str(uuid4()), str(uuid4())
        by_case[case] = layer_id
        layers.append(_raster(layer_id, "wms", _getmap(host, "a")))
        connections.append(
            _exported_connection(connection_id, host, **connection_fields)
        )
        links.append({**_exported_link(layer_id, connection_id), **link_fields})
    files = _archive(layers, connections=connections, connection_layers=links)

    id_map = await _import(tmp_path, files, folder["id"], fixture_create_user)

    for case, layer_id in by_case.items():
        row = await _imported_layer(db_session, id_map[layer_id])
        assert row.connection_id is None, case
        assert row.resource is None, case
        assert row.url == _getmap(host, "a"), case


async def _folder(
    db: AsyncSession, space_id: UUID, name: str, parent_id: UUID | None = None
) -> UUID:
    return (
        await db.execute(
            text(
                f"INSERT INTO {S}.folder (name, space_id, parent_id, updated_at) "
                "VALUES (:n, :s, :p, now()) RETURNING id"
            ),
            {"n": name, "s": space_id, "p": parent_id},
        )
    ).scalar_one()


async def _home_of(db: AsyncSession, space_id: UUID) -> UUID | None:
    return (
        await db.execute(
            text(
                f"SELECT id FROM {S}.folder WHERE space_id = :s AND parent_id IS NULL "
                "AND name = 'home' AND deleted_at IS NULL"
            ),
            {"s": space_id},
        )
    ).scalar_one_or_none()


@pytest.mark.asyncio
async def test_import_files_new_connections_in_home_or_the_target_folder(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    roles: dict[str, UUID],
    make_user: Any,
    tmp_path: Path,
) -> None:
    """A new connection goes into the space's `home` folder, which is made
    for a member when the space has none; when the importer cannot read
    `home` (their only access is a grant on the target folder), it goes into
    the target folder, so they can read what the import made."""
    owner: User = await make_user()
    space = await _personal_space(db_session, owner)
    imports = await _folder(db_session, space, "Imports")
    await db_session.commit()
    assert await _home_of(db_session, space) is None
    host = _host()
    layer_id = str(uuid4())
    files = _archive([_raster(layer_id, "wms", _getmap(host, "a"))])

    id_map = await _import(tmp_path / "member", files, imports, owner.id)

    home = await _home_of(db_session, space)
    assert home is not None and home != imports
    row = await _imported_layer(db_session, id_map[layer_id])
    assert (row.folder_id, row.space_id, row.user_id) == (home, space, owner.id)

    # Someone else's space, reached through a grant on one folder only.
    shared = await _folder(db_session, space, "Shared", parent_id=home)
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, "
            "grantee_type, grantee_id, role_id) "
            "VALUES ('folder', :r, 'user', :u, :role)"
        ),
        {"r": shared, "u": fixture_create_user, "role": roles["folder-editor"]},
    )
    await db_session.commit()
    other_host = _host()
    layer_id = str(uuid4())
    files = _archive([_raster(layer_id, "wms", _getmap(other_host, "a"))])

    id_map = await _import(tmp_path / "grantee", files, shared, fixture_create_user)

    row = await _imported_layer(db_session, id_map[layer_id])
    assert row.connection_id is not None
    assert (row.folder_id, row.space_id, row.user_id) == (
        shared,
        space,
        fixture_create_user,
    )


@pytest.mark.asyncio
async def test_import_by_a_space_viewer_with_a_folder_grant(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Any,
    make_user: Any,
    make_team: Any,
    make_space: Any,
    tmp_path: Path,
) -> None:
    """A space viewer reads `home` but may not write it; with an editor grant
    on the target folder, the import files its new connection there (core's
    `find_or_create_browser` rule), so the importer can edit it. A Restricted
    connection in that space, which the importer cannot read, is not reused
    even with the same address."""
    org: Organization = await make_org()
    viewer: User = await make_user(org.id)
    team: Team = await make_team(viewer, org=org)
    space: Space = await make_space(
        SpaceKind.team, team=team, default_role=SpaceDefaultRole.viewer
    )
    assert space.id is not None
    home = await _folder(db_session, space.id, "home")
    shared = await _folder(db_session, space.id, "Shared", parent_id=home)
    host = _host()
    restricted = await insert_connection(
        db_session, space.id, home, None, url=f"https://{host}/wms", restricted=True
    )
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, "
            "grantee_type, grantee_id, role_id) "
            "VALUES ('folder', :r, 'user', :u, :role)"
        ),
        {"r": shared, "u": viewer.id, "role": roles["folder-editor"]},
    )
    await db_session.commit()

    layer_id, connection_id = str(uuid4()), str(uuid4())
    files = _archive(
        [_raster(layer_id, "wms", _getmap(host, "a"))],
        connections=[_exported_connection(connection_id, host)],
        connection_layers=[_exported_link(layer_id, connection_id)],
    )
    id_map = await _import(tmp_path, files, shared, viewer.id)

    row = await _imported_layer(db_session, id_map[layer_id])
    assert row.connection_id not in (None, restricted)
    assert (row.folder_id, row.space_id, row.user_id) == (shared, space.id, viewer.id)
    for action, expected in (("read", True), ("write", True)):
        allowed = (
            await db_session.execute(
                text(f"SELECT {S}.can('connection', :c, :u, :a)"),
                {"c": row.connection_id, "u": viewer.id, "a": action},
            )
        ).scalar_one()
        assert allowed is expected, action
    can_read_restricted = (
        await db_session.execute(
            text(f"SELECT {S}.can('connection', :c, :u, 'read')"),
            {"c": restricted, "u": viewer.id},
        )
    ).scalar_one()
    assert not can_read_restricted
