"""What layer reads say about a layer's connection (connections spec 10.6).

Every layer read (`GET /layer/{id}`, `POST /layer`, `GET /project/{id}/layer`)
carries the connection summary, the layer's state and, for browser delivery
only, the legend URLs; the styles the service offers come with both
deliveries, their legend URLs only for browser delivery. What the layer shows
of the service (`resource`) is in no layer read. `PUT /layer/{id}` writes the
layer only: it cannot change the `connection_layer` row, and a layer drawn
through GOAT gets no address of its own.
"""

import json
from datetime import datetime
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud import crud_layer_project as crud_layer_project_module
from core.crud.crud_connection import (
    LayerLink,
    layer_links,
    layer_read_fields,
    layer_state,
)
from core.schemas.connection import ConnectionSummary
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz.conftest import insert_connection

API = settings.API_V2_STR
RASTER = f"{API}/layer/raster"
S = settings.SCHEMA


def _host() -> str:
    """A host of its own per test: rows of earlier tests never match."""
    return f"geo-{uuid4().hex[:8]}.example.org"


def _getmap(host: str, layers: str = "a") -> str:
    return (
        f"https://{host}/wms?bbox={{bbox-epsg-3857}}&SERVICE=WMS&REQUEST=GetMap"
        f"&LAYERS={layers}&STYLES=default&FORMAT=image/png&CRS=EPSG:3857"
    )


async def _space_of(db: AsyncSession, folder_id: Any) -> UUID:
    return (
        await db.execute(
            text(f"SELECT space_id FROM {S}.folder WHERE id = :id"),
            {"id": UUID(str(folder_id))},
        )
    ).scalar_one()


async def _connection(db: AsyncSession, folder: dict[str, Any], **cols: Any) -> UUID:
    """A connection beside the default user's home folder, at a fresh host."""
    cols.setdefault("url", f"https://{_host()}/wms")
    connection_id = await insert_connection(
        db,
        await _space_of(db, folder["id"]),
        UUID(str(folder["id"])),
        settings.DEFAULT_USER_ID,
        **cols,
    )
    await db.commit()
    return connection_id


async def _create(
    client: AsyncClient, folder: dict[str, Any], connection_id: UUID, **fields: Any
) -> dict[str, Any]:
    r = await client.post(
        RASTER,
        json={
            "folder_id": str(folder["id"]),
            "name": fields.pop("name", "Aerial"),
            "type": "raster",
            "data_type": fields.pop("data_type", "wms"),
            "connection_id": str(connection_id),
            **fields,
        },
    )
    assert r.status_code == 201, r.text
    return dict(r.json())


async def _server_wmts_layer(
    client: AsyncClient, db: AsyncSession, folder: dict[str, Any]
) -> tuple[UUID, dict[str, Any], dict[str, str]]:
    """A WMTS layer drawn through GOAT, with a resource whose values appear
    nowhere else."""
    connection_id = await _connection(
        db, folder, kind="wmts", delivery="server", url=f"https://{_host()}/wmts"
    )
    resource = {
        "layer": f"orthophoto-{uuid4().hex[:10]}",
        "tile_matrix_set": f"grid-{uuid4().hex[:10]}",
    }
    layer = await _create(
        client, folder, connection_id, data_type="wmts", resource=resource
    )
    return connection_id, layer, resource


async def _browser_wms_layer(
    client: AsyncClient,
    db: AsyncSession,
    folder: dict[str, Any],
    *,
    styles: list[dict[str, Any]] | None = None,
) -> tuple[UUID, dict[str, Any], list[str]]:
    host = _host()
    connection_id = await _connection(db, folder, url=f"https://{host}/wms")
    legends = [f"https://{host}/wms?REQUEST=GetLegendGraphic&LAYER=a"]
    layer = await _create(
        client,
        folder,
        connection_id,
        url=_getmap(host),
        resource={"layers": ["a"]},
        legend_urls=legends,
        styles=styles,
    )
    return connection_id, layer, legends


async def _project(client: AsyncClient, folder: dict[str, Any]) -> str:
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
    return str(r.json()["id"])


async def _add_to_project(
    client: AsyncClient, project_id: str, *layer_ids: Any
) -> None:
    r = await client.post(
        f"{API}/project/{project_id}/layer",
        params={"layer_ids": [str(layer_id) for layer_id in layer_ids]},
    )
    assert r.status_code == 200, r.text


async def _project_layers(
    client: AsyncClient, project_id: str
) -> tuple[str, dict[str, dict[str, Any]]]:
    """The project's layer list as text and by layer id."""
    r = await client.get(f"{API}/project/{project_id}/layer")
    assert r.status_code == 200, r.text
    return r.text, {row["layer_id"]: row for row in r.json()}


async def _get_layer(client: AsyncClient, layer_id: Any) -> tuple[str, dict[str, Any]]:
    r = await client.get(f"{API}/layer/{layer_id}")
    assert r.status_code == 200, r.text
    return r.text, dict(r.json())


async def _link_row(db: AsyncSession, layer_id: Any) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :id"),
            {"id": UUID(str(layer_id))},
        )
    ).one()


async def _wfs_copy(
    db: AsyncSession, folder: dict[str, Any], user_id: UUID, **link: Any
) -> tuple[UUID, UUID]:
    """A WFS connection and a copy of it in the default user's home folder:
    (connection, layer). `link` sets more `connection_layer` columns."""
    connection_id = await _connection(
        db, folder, kind="wfs", delivery="server", url=f"https://{_host()}/wfs"
    )
    layer_id = (
        await db.execute(
            text(
                f"INSERT INTO {S}.layer (id, name, type, feature_layer_type, "
                "feature_layer_geometry_type, user_id, folder_id, space_id, "
                "updated_at) VALUES (gen_random_uuid(), 'Roads', 'feature', "
                "'standard', 'line', :u, :f, :s, now()) RETURNING id"
            ),
            {
                "u": user_id,
                "f": UUID(str(folder["id"])),
                "s": await _space_of(db, folder["id"]),
            },
        )
    ).scalar_one()
    columns = "".join(f", {column}" for column in link)
    params = "".join(f", :{column}" for column in link)
    await db.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource, "
            f"last_success_at{columns}) VALUES (:l, :c, CAST(:r AS jsonb), "
            f"now() - interval '1 day'{params})"
        ),
        {
            "l": layer_id,
            "c": connection_id,
            "r": json.dumps({"type_name": "roads"}),
            **link,
        },
    )
    await db.commit()
    return connection_id, layer_id


def _assert_no_resource(body: str, resource: dict[str, str]) -> None:
    assert "resource" not in body
    assert "type_name" not in body and "tile_matrix_set" not in body
    for value in resource.values():
        assert value not in body


# --- layer reads -------------------------------------------------------------


@pytest.mark.asyncio
async def test_layer_read_has_summary_and_no_resource(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id, layer, resource = await _server_wmts_layer(
        client, db_session, folder
    )

    body, read = await _get_layer(client, layer["id"])
    assert read["connection_id"] == str(connection_id)
    assert read["connection"] == {
        "id": str(connection_id),
        "name": "c",
        "kind": "wmts",
        "status": "unknown",
        "delivery": "server",
        "allow_public": False,
        "trashed": False,
    }
    assert read["connection_state"] == "ok"
    assert read.get("url") is None
    assert read.get("connection_legend_urls") is None
    _assert_no_resource(body, resource)

    # The listing (`POST /layer`) says the same.
    r = await client.post(f"{API}/layer", json={"folder_id": str(folder["id"])})
    assert r.status_code == 200, r.text
    listed = {item["id"]: item for item in r.json()["items"]}[layer["id"]]
    assert listed["connection"] == read["connection"]
    assert listed["connection_state"] == "ok"
    assert listed.get("connection_legend_urls") is None
    _assert_no_resource(r.text, resource)

    # So does the answer to the create.
    assert layer["connection_id"] == str(connection_id)
    assert layer["connection_state"] == "ok"


@pytest.mark.asyncio
async def test_layer_read_fields(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A copy kept updated daily says so in every layer read, with its last
    refresh as the row has it; a live layer is tagged live with no schedule."""
    folder = fixture_get_home_folder
    _, copy_id = await _wfs_copy(
        db_session,
        folder,
        fixture_create_user,
        schedule_freq="daily",
        refresh_status="needs_review",
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET last_refresh_at = now() - "
            "interval '2 hours', review = CAST(:r AS jsonb) WHERE layer_id = :l"
        ),
        {"l": copy_id, "r": json.dumps({"reason": "zero_rows", "detail": {}})},
    )
    await db_session.commit()
    link = await _link_row(db_session, copy_id)

    body, read = await _get_layer(client, copy_id)
    assert read["delivery_tag"] == "copy"
    assert read["schedule"]["freq"] == "daily"
    assert read["refresh_status"] == "needs_review"
    assert read["review_reason"] == "zero_rows"
    assert datetime.fromisoformat(read["last_refresh_at"]) == link.last_refresh_at
    assert datetime.fromisoformat(read["last_success_at"]) == link.last_success_at
    # The review's detail and the resource stay out of layer reads.
    assert "detail" not in body and "type_name" not in body

    # So does the listing.
    r = await client.post(f"{API}/layer", json={"folder_id": str(folder["id"])})
    assert r.status_code == 200, r.text
    listed = {item["id"]: item for item in r.json()["items"]}[str(copy_id)]
    assert listed["delivery_tag"] == "copy"
    assert listed["schedule"]["freq"] == "daily"
    assert listed["last_refresh_at"] == read["last_refresh_at"]

    _, layer, _ = await _server_wmts_layer(client, db_session, folder)
    _, live = await _get_layer(client, layer["id"])
    assert live["delivery_tag"] == "live"
    for key in (
        "schedule",
        "refresh_status",
        "review_reason",
        "last_refresh_at",
        "last_success_at",
    ):
        assert live.get(key) is None, key


@pytest.mark.asyncio
async def test_layer_read_fields_of_a_fresh_import(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A copy the import made has no refresh status yet: it reads Updated."""
    _, copy_id = await _wfs_copy(
        db_session, fixture_get_home_folder, fixture_create_user
    )
    _, read = await _get_layer(client, copy_id)
    assert read["delivery_tag"] == "copy"
    assert read["refresh_status"] == "updated"
    assert read["schedule"]["freq"] == "off"
    assert read.get("last_refresh_at") is None


@pytest.mark.asyncio
async def test_project_layer_read_fields(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """The project's layer panel reads them without another request."""
    folder = fixture_get_home_folder
    _, copy_id = await _wfs_copy(
        db_session,
        folder,
        fixture_create_user,
        schedule_freq="weekly",
        schedule_weekday=3,
        refresh_status="paused",
    )
    project_id = await _project(client, folder)
    await db_session.execute(
        text(
            f'INSERT INTO {S}.layer_project (layer_id, project_id, name, "order", '
            "updated_at) VALUES (:l, :p, 'Roads', 0, now())"
        ),
        {"l": copy_id, "p": UUID(project_id)},
    )
    await db_session.commit()
    _, layers = await _project_layers(client, project_id)
    row = layers[str(copy_id)]
    assert row["delivery_tag"] == "copy"
    assert row["schedule"]["freq"] == "weekly" and row["schedule"]["weekday"] == 3
    assert row["refresh_status"] == "paused"


@pytest.mark.asyncio
async def test_write_access_flag(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    _, daily = await _wfs_copy(
        db_session, folder, fixture_create_user, schedule_freq="daily"
    )
    _, off = await _wfs_copy(db_session, folder, fixture_create_user)
    _, live, _ = await _server_wmts_layer(client, db_session, folder)
    for layer_id, kept in ((daily, True), (off, False), (live["id"], False)):
        r = await client.get(f"{API}/layer/{layer_id}/write-access")
        assert r.status_code == 200, r.text
        assert r.json() == {"can_write": True, "kept_updated": kept}, layer_id


@pytest.mark.asyncio
async def test_unlinked_layer_read_has_no_connection_fields(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A layer created without a connection (as a COG on GOAT's own storage
    is: `drawn_from_a_service` says no) reads with none of the fields."""
    folder = fixture_get_home_folder
    with patch("core.endpoints.v2.layer.drawn_from_a_service", return_value=False):
        r = await client.post(
            RASTER,
            json={
                "folder_id": str(folder["id"]),
                "name": "Hosted",
                "type": "raster",
                "data_type": "xyz",
                "url": f"https://{_host()}/{{z}}/{{x}}/{{y}}.png",
            },
        )
    assert r.status_code == 201, r.text
    _, read = await _get_layer(client, r.json()["id"])
    for key in (
        "connection_id",
        "connection",
        "connection_state",
        "connection_legend_urls",
        "connection_styles",
    ):
        assert read.get(key) is None

    # A PUT names no link into it: the keys named after one are dropped, its
    # own service keys stay where an unlinked layer keeps them.
    legend = "https://legend.example.org/unlinked.png"
    r = await client.put(
        f"{API}/layer/{read['id']}",
        json={
            "connection_id": str(uuid4()),
            "other_properties": {
                "connection_id": str(uuid4()),
                "resource": {"layers": ["x"]},
                "legend_urls": [legend],
            },
        },
    )
    assert r.status_code == 200, r.text
    assert r.json().get("connection_id") is None
    stored = (
        await db_session.execute(
            text(f"SELECT other_properties FROM {S}.layer WHERE id = :id"),
            {"id": UUID(read["id"])},
        )
    ).scalar_one()
    assert stored == {"legend_urls": [legend]}
    links = (
        await db_session.execute(
            text(f"SELECT count(*) FROM {S}.connection_layer WHERE layer_id = :id"),
            {"id": UUID(read["id"])},
        )
    ).scalar_one()
    assert links == 0


@pytest.mark.asyncio
async def test_browser_layer_read_has_legends(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    styles = [
        {
            "name": "default",
            "title": "Default",
            "legend_url": "https://legend.example.org/default.png",
        },
        {"name": "grey", "title": "Grey", "legend_url": None},
    ]
    connection_id, layer, legends = await _browser_wms_layer(
        client, db_session, folder, styles=styles
    )

    _, read = await _get_layer(client, layer["id"])
    assert read["connection"]["delivery"] == "browser"
    assert read["connection_state"] == "ok"
    assert read["connection_legend_urls"] == legends
    assert [
        (s["name"], s.get("title"), s.get("legend_url"))
        for s in read["connection_styles"]
    ] == [(s["name"], s["title"], s["legend_url"]) for s in styles]


@pytest.mark.asyncio
async def test_server_layer_styles_have_no_legend_url(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    _, layer, _ = await _server_wmts_layer(client, db_session, folder)
    upstream = f"https://legend-{uuid4().hex[:8]}.example.org/l.png"
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET styles = CAST(:styles AS jsonb), "
            "legend_urls = :legends WHERE layer_id = :id"
        ),
        {
            "id": UUID(layer["id"]),
            "styles": json.dumps(
                [
                    {"name": "default", "title": "Default", "legend_url": upstream},
                    {"name": "grey", "title": None, "legend_url": upstream},
                ]
            ),
            "legends": [upstream],
        },
    )
    await db_session.commit()

    body, read = await _get_layer(client, layer["id"])
    assert read["connection_styles"] == [
        {"name": "default", "title": "Default"},
        {"name": "grey"},
    ]
    assert all(s.get("legend_url") is None for s in read["connection_styles"])
    assert read.get("connection_legend_urls") is None
    assert upstream not in body


@pytest.mark.asyncio
async def test_project_layers_have_summary_and_no_resource(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    server_id, server_layer, resource = await _server_wmts_layer(
        client, db_session, folder
    )
    browser_id, browser_layer, legends = await _browser_wms_layer(
        client, db_session, folder
    )
    project_id = await _project(client, folder)
    await _add_to_project(client, project_id, server_layer["id"], browser_layer["id"])

    calls: list[list[UUID]] = []

    async def counting(db: AsyncSession, ids: Any) -> Any:
        ids = list(ids)
        calls.append(ids)
        return await layer_links(db, ids)

    with patch.object(crud_layer_project_module, "layer_links", counting):
        body, rows = await _project_layers(client, project_id)
    # One query for the whole page, never one per layer.
    assert len(calls) == 1 and len(calls[0]) == 2

    server = rows[server_layer["id"]]
    assert server["connection_id"] == str(server_id)
    assert server["connection"]["delivery"] == "server"
    assert server["connection_state"] == "ok"
    assert server.get("url") is None
    assert server.get("connection_legend_urls") is None
    browser = rows[browser_layer["id"]]
    assert browser["connection_id"] == str(browser_id)
    assert browser["connection"]["delivery"] == "browser"
    assert browser["connection_legend_urls"] == legends
    _assert_no_resource(body, resource)


@pytest.mark.asyncio
async def test_trashed_connection_state(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id, layer, _ = await _server_wmts_layer(client, db_session, folder)
    project_id = await _project(client, folder)
    await _add_to_project(client, project_id, layer["id"])
    # Trashed wins over a sign-in the service asks for.
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET deleted_at = now(), status = 'needs_sign_in' "
            "WHERE id = :id"
        ),
        {"id": connection_id},
    )
    await db_session.commit()

    _, read = await _get_layer(client, layer["id"])
    assert read["connection"]["trashed"] is True
    assert read["connection_state"] == "source_missing"
    _, rows = await _project_layers(client, project_id)
    assert rows[layer["id"]]["connection"]["trashed"] is True
    assert rows[layer["id"]]["connection_state"] == "source_missing"


@pytest.mark.asyncio
async def test_purged_connection_state(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    styles = [
        {
            "name": "default",
            "title": "Default",
            "legend_url": "https://legend.example.org/purged.png",
        }
    ]
    purged_id, purged, legends = await _browser_wms_layer(
        client, db_session, folder, styles=styles
    )
    # The purge: no connection, state source_missing.
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET connection_id = NULL, "
            "state = 'source_missing' WHERE layer_id = :id"
        ),
        {"id": UUID(purged["id"])},
    )
    # A space or folder hard delete: the connection row goes, the link's
    # state stays "ok".
    cascaded_id, cascaded, _ = await _browser_wms_layer(client, db_session, folder)
    await db_session.execute(
        text(f"DELETE FROM {S}.connection WHERE id = :id"), {"id": cascaded_id}
    )
    await db_session.commit()
    assert (await _link_row(db_session, cascaded["id"])).state == "ok"

    body, read = await _get_layer(client, purged["id"])
    assert read["connection_state"] == "source_missing"
    assert read.get("connection") is None
    assert read.get("connection_id") is None
    # Without a connection its delivery is unknown: no upstream URL.
    assert read.get("connection_legend_urls") is None
    assert read["connection_styles"] == [{"name": "default", "title": "Default"}]
    assert "purged.png" not in body and legends[0] not in body

    _, read = await _get_layer(client, cascaded["id"])
    assert read["connection_state"] == "source_missing"
    assert read.get("connection") is None


@pytest.mark.asyncio
async def test_no_longer_offered_state_in_project_read(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    _, layer, _ = await _browser_wms_layer(client, db_session, folder)
    project_id = await _project(client, folder)
    await _add_to_project(client, project_id, layer["id"])
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET state = 'no_longer_offered' "
            "WHERE layer_id = :id"
        ),
        {"id": UUID(layer["id"])},
    )
    await db_session.commit()

    _, rows = await _project_layers(client, project_id)
    assert rows[layer["id"]]["connection_state"] == "no_longer_offered"
    _, read = await _get_layer(client, layer["id"])
    assert read["connection_state"] == "no_longer_offered"


@pytest.mark.asyncio
async def test_locked_project_row_carries_no_connection(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A row the caller has no access to of his own is reduced to the layer
    tree's placeholder: no connection summary either."""
    folder = fixture_get_home_folder
    _, layer, _ = await _browser_wms_layer(client, db_session, folder)
    project_id = await _project(client, folder)
    await _add_to_project(client, project_id, layer["id"])

    rows = await crud_layer_project_module.layer_project.get_layers(
        db_session, project_id=UUID(project_id)
    )
    assert rows[0].connection_id is not None
    with patch.object(
        crud_layer_project_module.CRUDLayerProject,
        "locked_by_layer_id",
        return_value={UUID(layer["id"]): True},
    ):
        locked = await crud_layer_project_module.layer_project.get_layers(
            db_session, project_id=UUID(project_id), user_id=uuid4()
        )
    assert locked[0].locked is True
    assert locked[0].connection_id is None
    assert locked[0].connection is None
    assert locked[0].connection_state is None
    assert locked[0].connection_legend_urls is None
    assert locked[0].connection_styles is None


@pytest.mark.asyncio
async def test_published_snapshot_stores_the_reads_without_resource(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """Publishing stores the project's layer reads as JSON and the public
    route reads them back: linked layers survive the round trip, and the
    snapshot carries no resource."""
    folder = fixture_get_home_folder
    styles = [
        {
            "name": "default",
            "title": "Default",
            "legend_url": "https://legend.example.org/published.png",
        }
    ]
    browser_id, browser_layer, legends = await _browser_wms_layer(
        client, db_session, folder, styles=styles
    )
    _, server_layer, resource = await _server_wmts_layer(client, db_session, folder)
    project_id = await _project(client, folder)
    await _add_to_project(client, project_id, browser_layer["id"], server_layer["id"])

    r = await client.post(f"{API}/project/{project_id}/publish")
    assert r.status_code in (200, 201), r.text
    stored = (
        await db_session.execute(
            text(f"SELECT config::text FROM {S}.project_public WHERE project_id = :p"),
            {"p": UUID(project_id)},
        )
    ).scalar_one()
    _assert_no_resource(stored, resource)

    r = await client.get(f"{API}/project/{project_id}/public")
    assert r.status_code == 200, r.text
    _assert_no_resource(r.text, resource)
    layers = {row["layer_id"]: row for row in r.json()["config"]["layers"]}
    assert layers[browser_layer["id"]]["connection_id"] == str(browser_id)
    assert layers[browser_layer["id"]]["connection_legend_urls"] == legends
    assert layers[server_layer["id"]]["connection"]["delivery"] == "server"
    assert layers[server_layer["id"]].get("connection_legend_urls") is None


@pytest.mark.asyncio
async def test_published_snapshot_has_no_keep_updated_fields(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """Keep updated changes with every run: a published map never freezes a
    copy as paused, nor its schedule or last refresh."""
    folder = fixture_get_home_folder
    _, copy_id = await _wfs_copy(
        db_session,
        folder,
        fixture_create_user,
        schedule_freq="daily",
        schedule_tz="Europe/Berlin",
        refresh_status="paused",
    )
    project_id = await _project(client, folder)
    await db_session.execute(
        text(
            f'INSERT INTO {S}.layer_project (layer_id, project_id, name, "order", '
            "updated_at) VALUES (:l, :p, 'Roads', 0, now())"
        ),
        {"l": copy_id, "p": UUID(project_id)},
    )
    await db_session.commit()
    # The project read carries them; the snapshot of it does not.
    _, layers = await _project_layers(client, project_id)
    assert layers[str(copy_id)]["refresh_status"] == "paused"

    r = await client.post(f"{API}/project/{project_id}/publish")
    assert r.status_code in (200, 201), r.text
    config = (
        await db_session.execute(
            text(f"SELECT config FROM {S}.project_public WHERE project_id = :p"),
            {"p": UUID(project_id)},
        )
    ).scalar_one()
    published = {row["layer_id"]: row for row in config["layers"]}
    row = published[str(copy_id)]
    assert row["connection"]["kind"] == "wfs"
    for key in (
        "schedule",
        "refresh_status",
        "review_reason",
        "last_refresh_at",
        "last_success_at",
        "delivery_tag",
    ):
        assert key not in row, key

    r = await client.get(f"{API}/project/{project_id}/public")
    assert r.status_code == 200, r.text
    public = {row["layer_id"]: row for row in r.json()["config"]["layers"]}
    assert public[str(copy_id)].get("refresh_status") is None
    assert public[str(copy_id)].get("schedule") is None


# --- PUT /layer/{id} ---------------------------------------------------------


@pytest.mark.asyncio
async def test_put_cannot_touch_link(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id, layer, legends = await _browser_wms_layer(client, db_session, folder)
    before = await _link_row(db_session, layer["id"])
    evil = "https://evil.example.com/l.png"

    r = await client.put(
        f"{API}/layer/{layer['id']}",
        json={
            "name": "Renamed",
            "connection_id": str(uuid4()),
            "connection": {"id": str(uuid4()), "delivery": "server"},
            "resource": {"layers": ["x"]},
            "legend_urls": [evil],
            "styles": [{"name": "x", "legend_url": evil}],
            "connection_state": "ok",
            "connection_legend_urls": [evil],
            "connection_styles": [{"name": "x", "legend_url": evil}],
            "other_properties": {
                "legend_urls": [evil],
                "layers": ["x"],
                "connection_id": str(uuid4()),
                "connection": {"id": str(uuid4())},
                "resource": {"layers": ["x"]},
                "tile_size": 512,
            },
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renamed"
    # The answer is a layer read like any other.
    assert r.json()["connection_id"] == str(connection_id)
    assert r.json()["connection_legend_urls"] == legends

    after = await _link_row(db_session, layer["id"])
    assert tuple(after) == tuple(before)

    stored = (
        await db_session.execute(
            text(f"SELECT other_properties FROM {S}.layer WHERE id = :id"),
            {"id": UUID(layer["id"])},
        )
    ).scalar_one()
    # The connection holds the service keys; nothing named after it lands
    # on the layer.
    assert stored == {"tile_size": 512}

    body, read = await _get_layer(client, layer["id"])
    assert read["connection_id"] == str(connection_id)
    assert read["connection_legend_urls"] == legends
    assert evil not in body


@pytest.mark.asyncio
async def test_put_cannot_touch_keep_updated(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """The Keep updated read fields are never layer data. Sent at the top
    level of a copy's PUT they are ignored and the answer reads them from
    the link. Sent in `other_properties` (which only raster updates take)
    they are dropped; a key that is no read field, such as the stored column
    name `next_refresh_at`, stays as plain layer data: the deny-list covers
    the read names, not every column of the link."""
    folder = fixture_get_home_folder
    _, copy_id = await _wfs_copy(
        db_session,
        folder,
        fixture_create_user,
        schedule_freq="daily",
        refresh_status="updated",
    )
    r = await client.put(
        f"{API}/layer/{copy_id}",
        json={
            "name": "Renamed",
            "schedule_freq": "off",
            "refresh_status": "paused",
            "schedule": {"freq": "off"},
            "review_reason": "zero_rows",
            "last_refresh_at": "2020-01-01T00:00:00Z",
            "last_success_at": "2020-01-01T00:00:00Z",
            "delivery_tag": "live",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renamed"
    assert r.json()["schedule"]["freq"] == "daily"
    assert r.json()["refresh_status"] == "updated"
    assert r.json()["delivery_tag"] == "copy"

    _, layer, _ = await _server_wmts_layer(client, db_session, folder)
    r = await client.put(
        f"{API}/layer/{layer['id']}",
        json={
            "other_properties": {
                "next_refresh_at": "x",
                "schedule": {"freq": "off"},
                "refresh_status": "paused",
                "review_reason": "zero_rows",
                "last_refresh_at": "2020-01-01T00:00:00Z",
                "last_success_at": "2020-01-01T00:00:00Z",
                "delivery_tag": "copy",
            },
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["delivery_tag"] == "live"
    stored = (
        await db_session.execute(
            text(f"SELECT other_properties FROM {S}.layer WHERE id = :id"),
            {"id": UUID(layer["id"])},
        )
    ).scalar_one()
    assert stored == {"next_refresh_at": "x"}


@pytest.mark.asyncio
async def test_put_url_on_server_layer_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id, layer, _ = await _server_wmts_layer(client, db_session, folder)
    before = await _link_row(db_session, layer["id"])
    url = f"https://{_host()}/wmts/{{z}}/{{x}}/{{y}}.png?apikey=K3Y-s3cr3t"

    r = await client.put(f"{API}/layer/{layer['id']}", json={"url": url})
    assert r.status_code == 400, r.text
    assert "K3Y-s3cr3t" not in r.text and url not in r.text

    async def stored_url() -> Any:
        return (
            await db_session.execute(
                text(f"SELECT url FROM {S}.layer WHERE id = :id"),
                {"id": UUID(layer["id"])},
            )
        ).scalar_one()

    assert await stored_url() is None
    assert tuple(await _link_row(db_session, layer["id"])) == tuple(before)

    # A null url and other edits still go through.
    r = await client.put(
        f"{API}/layer/{layer['id']}", json={"url": None, "name": "Still here"}
    )
    assert r.status_code == 200, r.text

    # Placed for server delivery: without its connection it still gets no
    # address of its own.
    await db_session.execute(
        text(f"DELETE FROM {S}.connection WHERE id = :id"), {"id": connection_id}
    )
    await db_session.commit()
    r = await client.put(f"{API}/layer/{layer['id']}", json={"url": url})
    assert r.status_code == 400, r.text
    assert await stored_url() is None


@pytest.mark.asyncio
async def test_put_url_on_browser_layer_kept(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A browser delivered layer keeps editing its template as before, also
    once its connection is gone (a rename sends the url it read)."""
    folder = fixture_get_home_folder
    connection_id, layer, _ = await _browser_wms_layer(client, db_session, folder)
    r = await client.put(
        f"{API}/layer/{layer['id']}", json={"url": layer["url"], "name": "Same"}
    )
    assert r.status_code == 200, r.text

    await db_session.execute(
        text(f"DELETE FROM {S}.connection WHERE id = :id"), {"id": connection_id}
    )
    await db_session.commit()
    r = await client.put(
        f"{API}/layer/{layer['id']}", json={"url": layer["url"], "name": "Again"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["connection_state"] == "source_missing"


# --- the content feed --------------------------------------------------------


@pytest.mark.asyncio
async def test_content_feed_source_host_of_linked_wfs_copy(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    space_id = await _space_of(db_session, folder["id"])
    wfs_host = _host()
    wfs_connection = await _connection(
        db_session, folder, kind="wfs", url=f"https://{wfs_host}/wfs"
    )
    # A WFS copy whose service keys left other_properties for its link.
    copy_id = (
        await db_session.execute(
            text(
                f"INSERT INTO {S}.layer (id, name, type, feature_layer_type, "
                "feature_layer_geometry_type, user_id, folder_id, space_id, "
                "updated_at, data_type, other_properties) VALUES "
                "(gen_random_uuid(), 'Parcels', 'feature', 'standard', 'polygon', "
                ":u, :f, :s, now(), 'wfs', CAST(:op AS jsonb)) RETURNING id"
            ),
            {
                "u": fixture_create_user,
                "f": UUID(str(folder["id"])),
                "s": space_id,
                "op": json.dumps({"tile_size": 512}),
            },
        )
    ).scalar_one()
    await db_session.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, resource) "
            "VALUES (:l, :c, CAST(:r AS jsonb))"
        ),
        {"l": copy_id, "c": wfs_connection, "r": json.dumps({"type_name": "x"})},
    )
    await db_session.commit()
    server_id, server_layer, _ = await _server_wmts_layer(client, db_session, folder)
    server_host = (
        await db_session.execute(
            text(f"SELECT url FROM {S}.connection WHERE id = :id"), {"id": server_id}
        )
    ).scalar_one()

    r = await client.get(
        f"{API}/content",
        params={"space_id": str(space_id), "folder_id": str(folder["id"])},
    )
    assert r.status_code == 200, r.text
    rows = {item["id"]: item for item in r.json()["items"]}
    assert rows[str(copy_id)]["source_host"] == wfs_host
    # A copy GOAT holds is not linked.
    assert rows[str(copy_id)]["is_linked"] is False
    # A layer drawn through GOAT stores no url, yet is drawn live from the
    # connection's service.
    assert rows[server_layer["id"]]["is_linked"] is True
    assert rows[server_layer["id"]]["source_host"] == server_host.split("/")[2]


# --- the state and read fields, without a database ---------------------------


def _summary(**fields: Any) -> ConnectionSummary:
    values: dict[str, Any] = {
        "id": uuid4(),
        "name": "c",
        "kind": "wms",
        "status": "ok",
        "delivery": "browser",
        "allow_public": False,
        "trashed": False,
        **fields,
    }
    return ConnectionSummary(**values)


def _link(
    summary: ConnectionSummary | None = None,
    *,
    state: str = "ok",
    linked: bool = True,
    legend_urls: list[str] | None = None,
    styles: Any = None,
) -> LayerLink:
    summary = summary if summary is not None or not linked else _summary()
    return LayerLink(
        connection_id=summary.id if summary is not None else None,
        summary=summary,
        state=state,
        legend_urls=legend_urls,
        styles=styles,
    )


def test_layer_state_branches() -> None:
    assert layer_state(None) is None
    assert layer_state(_link()) == "ok"
    assert layer_state(_link(state="source_missing")) == "source_missing"
    # No connection is source_missing whatever the row says.
    assert layer_state(_link(linked=False)) == "source_missing"
    assert layer_state(_link(_summary(trashed=True))) == "source_missing"
    assert layer_state(_link(_summary(status="needs_sign_in"))) == "needs_sign_in"
    assert layer_state(_link(state="no_longer_offered")) == "no_longer_offered"
    assert layer_state(_link(_summary(status="failed"))) == "ok"


def test_layer_state_precedence() -> None:
    trashed_and_sign_in = _summary(trashed=True, status="needs_sign_in")
    assert layer_state(_link(trashed_and_sign_in)) == "source_missing"
    assert layer_state(_link(state="source_missing", linked=True)) == "source_missing"
    assert (
        layer_state(_link(linked=False, state="no_longer_offered")) == "source_missing"
    )
    assert (
        layer_state(_link(_summary(trashed=True), state="no_longer_offered"))
        == "source_missing"
    )
    assert (
        layer_state(_link(_summary(status="needs_sign_in"), state="no_longer_offered"))
        == "needs_sign_in"
    )


def test_layer_read_fields_unlinked() -> None:
    assert layer_read_fields(None) == {
        "connection_id": None,
        "connection": None,
        "connection_state": None,
        "connection_legend_urls": None,
        "connection_styles": None,
        "connection_source_layer": None,
        "schedule": None,
        "refresh_status": None,
        "review_reason": None,
        "last_refresh_at": None,
        "last_success_at": None,
        "delivery_tag": None,
    }


def test_layer_read_fields_of_a_purged_copy() -> None:
    """Without its connection the kind is unknown: no tag, but the stored
    schedule still shows, since geoapi keeps refusing edits by it."""
    fields = layer_read_fields(
        LayerLink(
            connection_id=None,
            summary=None,
            state="ok",
            legend_urls=None,
            styles=None,
            schedule_freq="daily",
            refresh_status=None,
        )
    )
    assert fields["delivery_tag"] is None
    assert fields["schedule"].freq == "daily"
    assert fields["refresh_status"] == "updated"


def test_layer_read_fields_keep_only_what_validates() -> None:
    """The styles column is free JSONB that a backfill also writes: an entry
    that does not validate never fails the read, and a legend URL that is not
    a web address is never shown."""
    styles = [
        {"name": "ok", "title": "OK", "legend_url": "https://legend.example.org/a.png"},
        {"name": "script", "legend_url": "javascript:alert(1)"},
        {"name": "x" * 300},
        {"title": "no name"},
        "not an object",
    ]
    legends = ["https://legend.example.org/b.png", "javascript:alert(1)", 7]
    fields = layer_read_fields(_link(legend_urls=legends, styles=styles))
    assert fields["connection_legend_urls"] == ["https://legend.example.org/b.png"]
    assert [style.model_dump() for style in fields["connection_styles"]] == [
        {"name": "ok", "title": "OK", "legend_url": "https://legend.example.org/a.png"},
        {"name": "script", "title": None, "legend_url": None},
    ]
    assert (
        layer_read_fields(_link(styles={"not": "a list"}))["connection_styles"] is None
    )

    server = layer_read_fields(
        _link(_summary(delivery="server"), legend_urls=legends, styles=styles[:1])
    )
    assert server["connection_legend_urls"] is None
    assert [style.model_dump() for style in server["connection_styles"]] == [
        {"name": "ok", "title": "OK", "legend_url": None}
    ]
