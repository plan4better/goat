"""Vector tile layers (connectors phase 2 spec 7.5, P10).

`POST /layer/vector-tiles` makes a feature layer with `data_type` mvt drawn
live from a vector tiles connection (TileJSON, PMTiles or a tile template)
or from the OGC API Tiles service of an OGC services entry, made on first
use. The layer has no table in DuckLake: like a raster layer it is metadata
and a `connection_layer` row naming the source layer (`resource`), which
layer reads show as `connection_source_layer`.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud.crud_space import space as crud_space
from core.db.models.user import User
from core.services import geoapi
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.api import test_ogc_entries as ogc_entries
from tests.api.test_ogc_entries import _create, _row
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import _personal_space, insert_connection
from tests.authz.route_world import give_org_role

authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org
auth_on = authz_fixtures.auth_on

# The fixtures of the OGC entries tests, made visible to pytest here.
home = ogc_entries.home
secrets_key = ogc_entries.secrets_key

API = settings.API_V2_STR
VT = f"{API}/layer/vector-tiles"
URL = f"{API}/connection"
S = settings.SCHEMA


def _host() -> str:
    return f"tiles-{uuid4().hex[:8]}.example.org"


def _template(host: str) -> str:
    return f"https://{host}/basiskarte/{{z}}/{{x}}/{{y}}.pbf"


async def _vt_connection(db: AsyncSession, home: dict[str, UUID], **cols: Any) -> UUID:
    host = _host()
    cols.setdefault("url", f"https://{host}/basiskarte/tiles.json")
    connection_id = await insert_connection(
        db, home["space"], home["folder"], home["user"], kind="vector_tiles", **cols
    )
    await db.commit()
    return connection_id


def _body(home: dict[str, UUID], connection_id: UUID, **more: Any) -> dict[str, Any]:
    return {
        "name": "Gebäude",
        "folder_id": str(home["folder"]),
        "connection_id": str(connection_id),
        "resource": {"source_layer": "buildings"},
        "geometry_type": "polygon",
        **more,
    }


async def _link(db: AsyncSession, layer_id: Any) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :l"),
            {"l": UUID(str(layer_id))},
        )
    ).one_or_none()


async def _layers_named(db: AsyncSession, name: str) -> int:
    return (
        await db.execute(
            text(f"SELECT count(*) FROM {S}.layer WHERE name = :n"), {"n": name}
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_vector_tile_layer(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A feature layer drawn live: type feature, data type mvt, its source
    layer in every read, no DuckLake table (nothing is asked of geoapi or
    processes), and a default style."""
    connection_id = await _vt_connection(db_session, home)
    row = await _row(db_session, connection_id)
    template = _template(row.url.split("/")[2])
    extent = "MULTIPOLYGON(((11.5 48.1, 11.6 48.1, 11.6 48.2, 11.5 48.2, 11.5 48.1)))"
    with (
        patch.object(geoapi, "raster_bounds", AsyncMock()) as bounds,
        patch("core.endpoints.v2.layer.execute_process", AsyncMock()) as process,
    ):
        response = await client.post(
            VT, json=_body(home, connection_id, url=template, extent=extent)
        )
    assert response.status_code == 201, response.text
    bounds.assert_not_called()
    process.assert_not_called()
    read = response.json()
    assert (read["type"], read["feature_layer_type"], read["data_type"]) == (
        "feature",
        "standard",
        "mvt",
    )
    assert read["feature_layer_geometry_type"] == "polygon"
    assert read["connection_source_layer"] == "buildings"
    assert read["connection_id"] == str(connection_id)
    assert read["connection"]["kind"] == "vector_tiles"
    assert read["connection_state"] == "ok"
    assert read["delivery_tag"] == "live"
    assert read["url"] == template
    assert read["extent"] is not None

    layer_id = read["id"]
    link = await _link(db_session, layer_id)
    assert (link.connection_id, link.resource, link.state) == (
        connection_id,
        {"source_layer": "buildings"},
        "ok",
    )
    stored = (
        await db_session.execute(
            text(f"SELECT size, data_type, url FROM {S}.layer WHERE id = :l"),
            {"l": UUID(layer_id)},
        )
    ).one()
    assert (stored.size, stored.data_type, stored.url) == (None, "mvt", template)
    style = (
        await db_session.execute(
            text(f"SELECT count(*) FROM {S}.layer_style WHERE layer_id = :l"),
            {"l": UUID(layer_id)},
        )
    ).scalar_one()
    assert style == 1

    again = (await client.get(f"{API}/layer/{layer_id}")).json()
    assert again["connection_source_layer"] == "buildings"
    assert again["data_type"] == "mvt"


@pytest.mark.asyncio
async def test_source_layer_is_no_layer_data(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """`connection_source_layer` is a read field of the link: a layer update
    naming it changes nothing, and a raster layer shows none."""
    connection_id = await _vt_connection(db_session, home)
    template = _template((await _row(db_session, connection_id)).url.split("/")[2])
    created = await client.post(VT, json=_body(home, connection_id, url=template))
    assert created.status_code == 201, created.text
    layer_id = created.json()["id"]
    updated = await client.put(
        f"{API}/layer/{layer_id}",
        json={"name": "Renamed", "connection_source_layer": "roads"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Renamed"
    assert updated.json()["connection_source_layer"] == "buildings"
    assert (await _link(db_session, layer_id)).resource == {"source_layer": "buildings"}


@pytest.mark.asyncio
async def test_ogc_api_tiles_offer_makes_child(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """From an OGC services entry, `offer` ogcapi_tiles makes its OGC API
    Tiles service on first use; a second layer reuses it."""
    host = _host()
    address = f"https://{host}/ogc"
    offers = [
        {"kind": "ogcapi_tiles", "url": address, "version": None, "count": 2},
        {"kind": "wms", "url": f"{address}/wms", "version": "1.3.0", "count": 2},
    ]
    parent = await _create(client, home["space"], address, config={"offers": offers})
    resource = {
        "collection": "buildings",
        "tileset": "WebMercatorQuad",
        "source_layer": "buildings",
    }
    template = (
        f"{address}/collections/buildings/tiles/WebMercatorQuad/{{z}}/{{y}}/{{x}}"
    )
    body = _body(home, parent, offer="ogcapi_tiles", url=template, resource=resource)
    first = await client.post(VT, json=body)
    assert first.status_code == 201, first.text
    children = (
        await db_session.execute(
            text(f"SELECT id, kind, url FROM {S}.connection WHERE parent_id = :p"),
            {"p": parent},
        )
    ).all()
    assert [(c.kind, c.url) for c in children] == [("ogcapi_tiles", address)]
    assert first.json()["connection_id"] == str(children[0].id)
    assert first.json()["connection_source_layer"] == "buildings"
    second = await client.post(VT, json={**body, "name": "Zweite"})
    assert second.status_code == 201, second.text
    assert second.json()["connection_id"] == str(children[0].id)

    without_offer = await client.post(VT, json={**body, "offer": None})
    assert without_offer.status_code == 400, without_offer.text


@pytest.mark.asyncio
async def test_pmtiles_layer_has_no_browser_address(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A PMTiles file is read by byte ranges through GOAT: a layer of it
    keeps no browser template, and one sent is refused."""
    host = _host()
    connection_id = await _vt_connection(
        db_session, home, url=f"https://{host}/data/basiskarte.pmtiles"
    )
    name = f"pm-{uuid4().hex[:8]}"
    refused = await client.post(
        VT,
        json=_body(
            home, connection_id, name=name, url=f"https://{host}/{{z}}/{{x}}/{{y}}.pbf"
        ),
    )
    assert refused.status_code == 422, refused.text
    assert await _layers_named(db_session, name) == 0

    created = await client.post(VT, json=_body(home, connection_id))
    assert created.status_code == 201, created.text
    assert created.json().get("url") is None
    assert created.json()["connection_source_layer"] == "buildings"


@pytest.mark.asyncio
async def test_a_pmtiles_connection_is_server_delivered(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A PMTiles file is read by byte ranges only GOAT asks for: browser
    delivery is refused on create and on apply, and left out it is server."""
    address = f"https://{_host()}/data/basiskarte.pmtiles"
    body = {
        "name": "Basiskarte",
        "kind": "vector_tiles",
        "url": address,
        "space_id": str(home["space"]),
    }
    browser = await client.post(URL, json={**body, "delivery": "browser"})
    assert browser.status_code == 422, browser.text
    assert "A PMTiles file is delivered through GOAT only" in browser.text

    created = await client.post(URL, json=body)
    assert created.status_code == 201, created.text
    connection_id = UUID(created.json()["id"])
    assert created.json()["delivery"] == "server"
    assert (await _row(db_session, connection_id)).delivery == "server"

    switched = await client.post(
        f"{URL}/{connection_id}/apply", json={"delivery": "browser"}
    )
    assert switched.status_code == 422, switched.text
    assert switched.json()["detail"] == "A PMTiles file is delivered through GOAT only"
    assert (await _row(db_session, connection_id)).delivery == "server"

    # A browser delivered address moved to a PMTiles file is server after it.
    template = await _vt_connection(db_session, home)
    moved = await client.post(f"{URL}/{template}/apply", json={"url": address})
    assert moved.status_code == 200, moved.text
    assert (await _row(db_session, template)).delivery == "server"

    # Other addresses still name their delivery.
    unnamed = await client.post(
        URL, json={**body, "url": f"https://{_host()}/basiskarte/tiles.json"}
    )
    assert unnamed.status_code == 422, unnamed.text


@pytest.mark.parametrize(
    ("kind", "delivery", "change"),
    [
        pytest.param("wms", "browser", {}, id="not a vector tiles connection"),
        pytest.param("vector_tiles", "browser", {"url": None}, id="browser no url"),
        pytest.param("vector_tiles", "server", {}, id="server with url"),
        pytest.param(
            "vector_tiles",
            "browser",
            {"resource": {"layers": ["a"]}},
            id="resource of another kind",
        ),
        pytest.param(
            "vector_tiles", "browser", {"offer": "ogcapi_tiles"}, id="offer, no entry"
        ),
    ],
)
@pytest.mark.asyncio
async def test_vector_tile_refusals(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    kind: str,
    delivery: str,
    change: dict[str, Any],
) -> None:
    host = _host()
    connection_id = await insert_connection(
        db_session,
        home["space"],
        home["folder"],
        home["user"],
        kind=kind,
        delivery=delivery,
        url=f"https://{host}/tiles.json",
    )
    await db_session.commit()
    name = f"refused-{uuid4().hex[:8]}"
    body = {**_body(home, connection_id, name=name, url=_template(host)), **change}
    response = await client.post(VT, json=body)
    assert response.status_code == 400, response.text
    assert await _layers_named(db_session, name) == 0


@pytest.mark.asyncio
async def test_template_with_a_fragment_refused(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A tile template never carries a fragment (`#range=` is GOAT's own
    name for a PMTiles byte range)."""
    connection_id = await _vt_connection(db_session, home)
    host = (await _row(db_session, connection_id)).url.split("/")[2]
    response = await client.post(
        VT,
        json=_body(home, connection_id, url=_template(host) + "#range=0-99"),
    )
    assert response.status_code == 400, response.text


@pytest.mark.asyncio
async def test_apply_replaces_a_vector_tile_template(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Fixing the address of a browser delivered vector tiles connection
    places its layers again (D18), the source layer kept."""
    connection_id = await _vt_connection(db_session, home)
    host = (await _row(db_session, connection_id)).url.split("/")[2]
    created = await client.post(
        VT, json=_body(home, connection_id, url=_template(host))
    )
    assert created.status_code == 201, created.text
    layer_id = created.json()["id"]
    moved = _host()
    applied = await client.post(
        f"{URL}/{connection_id}/apply",
        json={
            "url": f"https://{moved}/basiskarte/tiles.json",
            "layers": [
                {"layer_id": layer_id, "offered": True, "url": _template(moved)}
            ],
        },
    )
    assert applied.status_code == 200, applied.text
    read = (await client.get(f"{API}/layer/{layer_id}")).json()
    assert read["url"] == _template(moved)
    assert read["connection_source_layer"] == "buildings"


# --- who may add one ----------------------------------------------------------------


async def stranger_home(
    db: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Any]],
    make_user: Callable[..., Awaitable[User]],
) -> dict[str, UUID]:
    """An editor of another organization and their own home folder: they
    may write the folder, and read nothing of the default user's."""
    org = await make_org()
    user = await make_user(org.id)
    await give_org_role(db, user.id, roles["organization-editor"])
    await db.commit()
    space = await _personal_space(db, user)
    folder = await crud_space.ensure_root_folder(db, space)
    await db.commit()
    return {"user": user.id, "space": space, "folder": folder}


async def _services_of(db: AsyncSession, parent: UUID) -> int:
    return (
        await db.execute(
            text(f"SELECT count(*) FROM {S}.connection WHERE parent_id = :p"),
            {"p": parent},
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_no_service_made_for_a_stranger(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    roles: dict[str, UUID],
    auth_on: Callable[..., dict[str, str]],
    make_org: Callable[[], Awaitable[Any]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Into their own folder, from another organization's OGC services
    entry: 404, and neither a layer nor a service is made. (The entry is
    inserted directly: real authorization is on.)"""
    host = _host()
    address = f"https://{host}/ogc"
    offers = [{"kind": "ogcapi_tiles", "url": address, "version": None, "count": 1}]
    parent = await insert_connection(
        db_session,
        home["space"],
        home["folder"],
        home["user"],
        kind="ogc",
        url=address,
        config={"offers": offers},
    )
    await db_session.commit()
    stranger = await stranger_home(db_session, roles, make_org, make_user)
    name = f"stranger-{uuid4().hex[:8]}"
    body = _body(
        stranger,
        parent,
        name=name,
        offer="ogcapi_tiles",
        url=f"{address}/collections/b/tiles/WebMercatorQuad/{{z}}/{{y}}/{{x}}",
        resource={"collection": "b", "tileset": "WebMercatorQuad", "source_layer": "b"},
    )
    refused = await client.post(VT, json=body, headers=auth_on(stranger["user"]))
    assert refused.status_code == 404, refused.text
    assert await _layers_named(db_session, name) == 0
    assert await _services_of(db_session, parent) == 0


@pytest.mark.asyncio
async def test_who_may_add_a_vector_tile_layer(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    auth_on: Callable[..., dict[str, str]],
    make_org: Callable[[], Awaitable[Any]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Write on the folder and read on the connection, through the real
    authorization: no token 401; someone else's folder or connection 404,
    also from the caller's own folder; the owner 201."""
    org = await make_org()
    owner, stranger = await make_user(org.id), await make_user(org.id)
    for user in (owner, stranger):
        await give_org_role(db_session, user.id, roles["organization-editor"])
    await db_session.commit()
    homes = {}
    for user in (owner, stranger):
        space = await _personal_space(db_session, user)
        homes[user.id] = {
            "user": user.id,
            "space": space,
            "folder": await crud_space.ensure_root_folder(db_session, space),
        }
    await db_session.commit()
    mine = homes[owner.id]
    connection_id = await _vt_connection(db_session, mine)
    template = _template((await _row(db_session, connection_id)).url.split("/")[2])
    name = f"authz-{uuid4().hex[:8]}"
    body = _body(mine, connection_id, name=name, url=template)

    assert (await client.post(VT, json=body)).status_code == 401
    as_stranger = await client.post(VT, json=body, headers=auth_on(stranger.id))
    assert as_stranger.status_code == 404, as_stranger.text
    into_own_folder = await client.post(
        VT,
        json={**body, "folder_id": str(homes[stranger.id]["folder"])},
        headers=auth_on(stranger.id),
    )
    assert into_own_folder.status_code == 404, into_own_folder.text
    assert await _layers_named(db_session, name) == 0

    created = await client.post(VT, json=body, headers=auth_on(owner.id))
    assert created.status_code == 201, created.text
