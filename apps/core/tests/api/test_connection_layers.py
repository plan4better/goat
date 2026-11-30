"""Raster layers drawn from a saved connection (connections spec D21, 11.3).

A layer created with `connection_id` keeps what it shows of the service in
its `connection_layer` row: the resource, and for browser delivery the legend
URLs, while `layer.url` keeps the template the browser draws. A server
delivered layer has no address of its own: the gateway builds every request.

An old client that sends only a `url` gets a browser delivered connection,
found or created in the layer's space, and the service keys it sent leave
`other_properties`. What cannot be read as a service layer is created
unlinked, as today, and never refused.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud.crud_space import space as crud_space
from core.db.models.folder import Folder
from core.db.models.organization import Organization
from core.db.models.user import User
from core.endpoints.v2 import layer as layer_endpoints
from core.services import geoapi
from core.services.connection_layers import (
    SERVICE_KEYS,
    PlacedSource,
    place_legacy_source,
    styles_from_legacy,
    write_connection_layer,
)
from httpx import AsyncClient
from jose import jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import _personal_space, insert_connection

# The authorization fixtures (seeded roles, users, organisations), made
# visible to pytest in this module.
authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org

API = settings.API_V2_STR
RASTER = f"{API}/layer/raster"
S = settings.SCHEMA
BOUNDS = (13.53, 51.36, 15.17, 52.37)
LOGGER = "core.endpoints.v2.layer"


def _host() -> str:
    """A host of its own per test: rows of earlier tests never match."""
    return f"geo-{uuid4().hex[:8]}.example.org"


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _layer(folder_id: Any, **fields: Any) -> dict[str, Any]:
    return {
        "folder_id": str(folder_id),
        "name": "Aerial",
        "type": "raster",
        **fields,
    }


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


async def _home_of(db: AsyncSession, user: User) -> UUID:
    """A user's own home folder, made for a test user."""
    folder_id = await crud_space.ensure_root_folder(db, await _personal_space(db, user))
    await db.commit()
    return folder_id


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


async def _link(db: AsyncSession, layer_id: Any) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :id"),
            {"id": UUID(str(layer_id))},
        )
    ).one_or_none()


async def _layer_row(db: AsyncSession, layer_id: Any) -> Any:
    return (
        await db.execute(
            text(f"SELECT url, other_properties FROM {S}.layer WHERE id = :id"),
            {"id": UUID(str(layer_id))},
        )
    ).one()


async def _connections_at(db: AsyncSession, host: str) -> list[Any]:
    return list(
        (
            await db.execute(
                text(
                    f"SELECT id, name, kind, url, delivery, auth_kind, status, space_id "
                    f"FROM {S}.connection WHERE url ILIKE :pattern"
                ),
                {"pattern": f"%{host}%"},
            )
        ).all()
    )


async def _layers_named(db: AsyncSession, name: str) -> int:
    return (
        await db.execute(
            text(f"SELECT count(*) FROM {S}.layer WHERE name = :n"), {"n": name}
        )
    ).scalar_one()


# --- with connection_id ------------------------------------------------------


@pytest.mark.asyncio
async def test_browser_layer_keeps_url_and_link(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    host = _host()
    connection_id = await _connection(db_session, folder, url=f"https://{host}/wms")
    # The template the resolve route built, kept as sent.
    template = _getmap(host)
    legends = [f"https://{host}/wms?REQUEST=GetLegendGraphic&LAYER=a"]

    r = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            url=template,
            data_type="wms",
            connection_id=str(connection_id),
            resource={"layers": ["a"], "styles": ["default"], "format": "image/png"},
            legend_urls=legends,
            other_properties={
                "layers": ["a"],
                "legend_urls": legends,
                "width": 256,
                "tile_size": 512,
            },
        ),
    )
    assert r.status_code == 201, r.text
    assert r.json()["url"] == template

    link = await _link(db_session, r.json()["id"])
    assert link.connection_id == connection_id
    assert link.resource == {
        "layers": ["a"],
        "styles": ["default"],
        "format": "image/png",
    }
    assert link.legend_urls == legends
    assert link.styles is None
    assert link.state == "ok"
    assert link.updated_at is not None

    stored = await _layer_row(db_session, r.json()["id"])
    assert stored.url == template
    # The service keys left; a rendering hint stays.
    assert stored.other_properties == {"tile_size": 512}
    assert not set(SERVICE_KEYS) & set(stored.other_properties)

    # Adding a layer from it counts as using it (Recent).
    used = (
        await db_session.execute(
            text(
                f"SELECT last_used_at FROM {S}.connection_user "
                "WHERE connection_id = :c AND user_id = :u"
            ),
            {"c": connection_id, "u": fixture_create_user},
        )
    ).scalar_one()
    assert used is not None


@pytest.mark.asyncio
async def test_server_layer_stores_resource_only(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id = await _connection(db_session, folder, delivery="server")
    r = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            data_type="wms",
            connection_id=str(connection_id),
            resource={"layers": ["a"]},
            legend_urls=["https://legend.example.org/a.png"],
        ),
    )
    assert r.status_code == 201, r.text
    assert r.json()["url"] is None
    assert "resource" not in r.text

    link = await _link(db_session, r.json()["id"])
    assert link.connection_id == connection_id
    assert link.resource == {"layers": ["a"], "styles": []}
    # The gateway builds server delivered legends.
    assert link.legend_urls is None
    assert (await _layer_row(db_session, r.json()["id"])).url is None


@pytest.mark.asyncio
async def test_server_layer_with_url_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id = await _connection(db_session, folder, delivery="server")
    name = f"refused-{uuid4().hex[:8]}"
    url = f"https://{_host()}/wms?LAYERS=a&apikey=K3Y-s3cr3t"
    r = await client.post(
        RASTER,
        json={
            **_layer(
                folder["id"],
                url=url,
                data_type="wms",
                connection_id=str(connection_id),
                resource={"layers": ["a"]},
            ),
            "name": name,
        },
    )
    assert r.status_code == 400, r.text
    assert url not in r.text and "K3Y-s3cr3t" not in r.text
    assert await _layers_named(db_session, name) == 0


@pytest.mark.asyncio
async def test_browser_layer_without_url_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id = await _connection(db_session, folder)
    r = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            data_type="wms",
            connection_id=str(connection_id),
            resource={"layers": ["a"]},
        ),
    )
    assert r.status_code == 400, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resource",
    [
        {"layers": []},
        {"layers": ["a"], "url": "https://evil.example.org/wms?apikey=K3Y-s3cr3t"},
        {"layers": ["a", "b"], "styles": ["one"]},
        {"type_name": "a"},
    ],
)
async def test_invalid_resource_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    resource: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection_id = await _connection(db_session, folder)
    name = f"invalid-{uuid4().hex[:8]}"
    r = await client.post(
        RASTER,
        json={
            **_layer(
                folder["id"],
                url=_getmap(_host()),
                data_type="wms",
                connection_id=str(connection_id),
                resource=resource,
            ),
            "name": name,
        },
    )
    assert r.status_code == 400, r.text
    # The message names no value that was sent.
    assert "evil.example.org" not in r.text and "K3Y-s3cr3t" not in r.text
    assert await _layers_named(db_session, name) == 0


@pytest.mark.asyncio
async def test_kind_mismatch_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    wfs = await _connection(db_session, folder, kind="wfs")
    wms_on_wfs = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            url=_getmap(_host()),
            data_type="wms",
            connection_id=str(wfs),
            resource={"layers": ["a"]},
        ),
    )
    assert wms_on_wfs.status_code == 400, wms_on_wfs.text
    # A raster layer is drawn from a raster service only.
    wfs_on_wfs = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            url=f"https://{_host()}/wfs",
            data_type="wfs",
            connection_id=str(wfs),
            resource={"type_name": "a"},
        ),
    )
    assert wfs_on_wfs.status_code == 400, wfs_on_wfs.text
    xyz = await _connection(
        db_session, folder, kind="xyz", url=f"https://{_host()}/{{z}}/{{x}}/{{y}}.png"
    )
    missing_type = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            url=f"https://{_host()}/{{z}}/{{x}}/{{y}}.png",
            connection_id=str(xyz),
        ),
    )
    assert missing_type.status_code == 400, missing_type.text


@pytest.mark.asyncio
async def test_viewer_of_connection_can_add(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Read on the connection (the organisation space's viewers) and write on
    the folder are enough."""
    org = await make_org()
    member = await make_user(org.id)
    org_space = (
        await db_session.execute(
            text(
                f"SELECT id FROM {S}.space WHERE kind = 'organization' "
                "AND organization_id = :o"
            ),
            {"o": org.id},
        )
    ).scalar_one()
    host = _host()
    connection_id = await insert_connection(
        db_session,
        org_space,
        None,
        None,
        kind="xyz",
        url=f"https://{host}/{{z}}/{{x}}/{{y}}.png",
    )
    home = await _home_of(db_session, member)

    r = await client.post(
        RASTER,
        json=_layer(
            home,
            url=f"https://{host}/{{z}}/{{x}}/{{y}}.png",
            data_type="xyz",
            connection_id=str(connection_id),
        ),
        headers=_as(member.id),
    )
    assert r.status_code == 201, r.text
    link = await _link(db_session, r.json()["id"])
    assert link.connection_id == connection_id and link.resource == {}


@pytest.mark.asyncio
async def test_no_read_on_connection_404(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    folder = fixture_get_home_folder
    connection_id = await _connection(
        db_session, folder, kind="xyz", url=f"https://{_host()}/{{z}}/{{x}}/{{y}}.png"
    )
    stranger = await make_user()
    home = await _home_of(db_session, stranger)
    name = f"stranger-{uuid4().hex[:8]}"
    body = {
        **_layer(
            home,
            url=f"https://{_host()}/{{z}}/{{x}}/{{y}}.png",
            data_type="xyz",
            connection_id=str(connection_id),
        ),
        "name": name,
    }
    r = await client.post(RASTER, json=body, headers=_as(stranger.id))
    assert r.status_code == 404, r.text
    unknown = await client.post(
        RASTER,
        json={**body, "connection_id": str(uuid4())},
        headers=_as(stranger.id),
    )
    assert unknown.status_code == 404, unknown.text

    # A trashed connection is gone, for its owner too.
    await db_session.execute(
        text(f"UPDATE {S}.connection SET deleted_at = now() WHERE id = :id"),
        {"id": connection_id},
    )
    await db_session.commit()
    trashed = await client.post(RASTER, json={**body, "folder_id": str(folder["id"])})
    assert trashed.status_code == 404, trashed.text
    assert await _layers_named(db_session, name) == 0


@pytest.mark.asyncio
async def test_styles_stored_for_one_layer_only(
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
        {"name": "grey", "title": None, "legend_url": None},
    ]

    async def create(
        connection_id: UUID, resource: dict[str, Any], **extra: Any
    ) -> Any:
        r = await client.post(
            RASTER,
            json=_layer(
                folder["id"],
                data_type=extra.pop("data_type", "wms"),
                connection_id=str(connection_id),
                resource=resource,
                styles=[{"name": "grey"}, *styles[:1]]
                if extra.pop("short", False)
                else styles,
                **extra,
            ),
        )
        assert r.status_code == 201, r.text
        return await _link(db_session, r.json()["id"])

    browser = await _connection(db_session, folder)
    one = await create(browser, {"layers": ["a"]}, url=_getmap(_host()))
    assert one.styles == styles
    two = await create(browser, {"layers": ["a", "b"]}, url=_getmap(_host(), "a,b"))
    assert two.styles is None
    # Missing title and legend URL are stored as None.
    short = await create(browser, {"layers": ["a"]}, url=_getmap(_host()), short=True)
    assert short.styles == [
        {"name": "grey", "title": None, "legend_url": None},
        styles[0],
    ]

    server = await _connection(db_session, folder, delivery="server")
    hidden = await create(server, {"layers": ["a"]})
    assert hidden.styles == [
        {"name": "default", "title": "Default", "legend_url": None},
        {"name": "grey", "title": None, "legend_url": None},
    ]

    wmts = await _connection(db_session, folder, kind="wmts")
    tiles = f"https://{_host()}/wmts/a/default/g/{{z}}/{{y}}/{{x}}.png"
    one_wmts = await create(wmts, {"layer": "a"}, url=tiles, data_type="wmts")
    assert one_wmts.styles == styles
    # A direct template names no service layer.
    direct = await create(wmts, {}, url=tiles, data_type="wmts")
    assert direct.styles is None and direct.resource == {}


@pytest.mark.asyncio
async def test_create_body_rules(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """422 without a url and without a connection; the connection fields
    need a connection; the offered styles are bounded."""
    folder = fixture_get_home_folder
    nothing = await client.post(RASTER, json=_layer(folder["id"], data_type="wms"))
    assert nothing.status_code == 422, nothing.text
    for field, value in (
        ("resource", {"layers": ["a"]}),
        ("legend_urls", ["https://legend.example.org/a.png"]),
        ("styles", [{"name": "default"}]),
    ):
        r = await client.post(
            RASTER,
            json=_layer(
                folder["id"], url=_getmap(_host()), data_type="wms", **{field: value}
            ),
        )
        assert r.status_code == 422, (field, r.text)

    connection_id = await _connection(db_session, folder)
    base = _layer(
        folder["id"],
        url=_getmap(_host()),
        data_type="wms",
        connection_id=str(connection_id),
        resource={"layers": ["a"]},
    )
    for styles in (
        [{"name": "x" * 256}],
        [{"name": "a", "title": "x" * 256}],
        [{"name": "a", "legend_url": "https://l.example.org/" + "x" * 4096}],
        [{"name": f"s{index}"} for index in range(51)],
        [{"title": "no name"}],
    ):
        r = await client.post(RASTER, json={**base, "styles": styles})
        assert r.status_code == 422, r.text
    at_the_limits = [
        {
            "name": "x" * 255,
            "title": "y" * 255,
            "legend_url": "https://l.example.org/a.png",
        }
    ] + [{"name": f"s{index}"} for index in range(49)]
    r = await client.post(RASTER, json={**base, "styles": at_the_limits})
    assert r.status_code == 201, r.text


# --- the compatibility path for old clients ----------------------------------


@pytest.mark.asyncio
async def test_compat_path_reuses_connection_and_moves_keys(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    host = _host()
    first_url = _getmap(host)
    second_url = (
        f"HTTPS://{host.upper()}:443/wms?service=wms&request=GetMap&layers=b"
        "&bbox={bbox-epsg-3857}&width=256&height=256"
    )
    legends = [f"https://{host}/wms?REQUEST=GetLegendGraphic&LAYER=a"]

    first = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            url=first_url,
            data_type="wms",
            other_properties={
                "layers": ["a"],
                "legend_urls": legends,
                "width": 256,
                "height": 256,
                "srs": "EPSG:3857",
                "tile_size": 256,
            },
        ),
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            url=second_url,
            data_type="wms",
            other_properties={"layers": ["b"]},
        ),
    )
    assert second.status_code == 201, second.text

    [connection] = await _connections_at(db_session, host)
    assert connection.url == f"https://{host}/wms"
    assert connection.name == f"{host} (WMS)"
    assert (connection.kind, connection.delivery, connection.auth_kind) == (
        "wms",
        "browser",
        "none",
    )
    assert connection.status == "unknown"
    assert connection.space_id == await _space_of(db_session, folder["id"])

    first_link = await _link(db_session, first.json()["id"])
    second_link = await _link(db_session, second.json()["id"])
    assert first_link.connection_id == second_link.connection_id == connection.id
    assert first_link.resource == {
        "layers": ["a"],
        "styles": ["default"],
        "format": "image/png",
        "crs": "EPSG:3857",
    }
    assert first_link.legend_urls == legends
    assert second_link.resource == {"layers": ["b"], "styles": []}
    assert second_link.legend_urls is None

    # The layer keeps the address it was sent; the keys moved.
    first_row = await _layer_row(db_session, first.json()["id"])
    assert first_row.url == first_url
    assert first_row.other_properties == {"tile_size": 256}
    second_row = await _layer_row(db_session, second.json()["id"])
    assert second_row.url == second_url
    assert second_row.other_properties == {}


@pytest.mark.asyncio
async def test_compat_path_skips_goat_storage_cog(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _host()
    monkeypatch.setattr(settings, "S3_PUBLIC_ENDPOINT_URL", f"https://{host}")
    assert host in settings.goat_storage_hosts()
    with patch.object(geoapi, "raster_bounds", AsyncMock(return_value=BOUNDS)):
        r = await client.post(
            RASTER,
            json=_layer(
                fixture_get_home_folder["id"],
                url=f"https://{host}/bucket/a.tif",
                data_type="cog",
            ),
        )
    assert r.status_code == 201, r.text
    assert await _link(db_session, r.json()["id"]) is None
    assert await _connections_at(db_session, host) == []


@pytest.mark.asyncio
async def test_compat_path_without_resource_stays_unlinked(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    folder = fixture_get_home_folder
    host = _host()
    url = f"https://{host}/wms?bbox={{bbox-epsg-3857}}&FORMAT=image/png&key=K3Y-s3cr3t"
    legends = [f"https://{host}/wms?REQUEST=GetLegendGraphic&LAYER=a"]
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        r = await client.post(
            RASTER,
            json=_layer(
                folder["id"],
                url=url,
                data_type="wms",
                other_properties={"legend_urls": legends, "width": 256},
            ),
        )
    assert r.status_code == 201, r.text
    layer_id = r.json()["id"]
    assert await _link(db_session, layer_id) is None
    assert await _connections_at(db_session, host) == []
    # Nothing to move the keys to: they stay, as today.
    stored = await _layer_row(db_session, layer_id)
    assert stored.url == url
    assert stored.other_properties["legend_urls"] == legends
    assert stored.other_properties["width"] == 256

    warnings = [record for record in caplog.records if record.name == LOGGER]
    assert any(layer_id in record.getMessage() for record in warnings)
    for record in warnings:
        assert host not in record.getMessage() and "K3Y" not in record.getMessage()
        assert record.exc_info is None


@pytest.mark.asyncio
async def test_compat_path_address_a_connection_refuses_stays_unlinked(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A user name and password in the address: the schema takes it, a
    connection does not. The layer is created unlinked, never refused."""
    host = _host()
    url = f"https://ann:pw-s3cr3t@{host}/wms?LAYERS=a&bbox={{bbox-epsg-3857}}"
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        r = await client.post(
            RASTER,
            json=_layer(
                fixture_get_home_folder["id"],
                url=url,
                data_type="wms",
                other_properties={"layers": ["a"], "width": 256},
            ),
        )
    assert r.status_code == 201, r.text
    layer_id = r.json()["id"]
    assert await _link(db_session, layer_id) is None
    assert await _connections_at(db_session, host) == []
    stored = await _layer_row(db_session, layer_id)
    assert stored.other_properties["layers"] == ["a"]
    warnings = [record for record in caplog.records if record.name == LOGGER]
    assert any(layer_id in record.getMessage() for record in warnings)
    for record in warnings:
        assert "pw-s3cr3t" not in record.getMessage()
        assert host not in record.getMessage()


@pytest.mark.asyncio
async def test_compat_path_urllib_rejected_address(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """An address urllib cannot read (a port that is no number, an unclosed
    IPv6 bracket). The route's url validator answers 422 for these, as it did
    before connections, so the placement itself is called directly here: it
    names no connection and creates none."""
    host = _host()
    folder = fixture_get_home_folder
    bad_port = f"https://{host}:abc/wms?LAYERS=a"
    r = await client.post(
        RASTER, json=_layer(folder["id"], url=bad_port, data_type="wms")
    )
    assert r.status_code == 422, r.text

    space_id = await _space_of(db_session, folder["id"])
    for url in (bad_port, f"https://[{host}/wms?LAYERS=a"):
        for data_type in ("wms", "xyz", "cog"):
            placed = await place_legacy_source(
                db_session,
                user_id=fixture_create_user,
                space_id=space_id,
                folder_id=UUID(str(folder["id"])),
                data_type=data_type,
                url=url,
                other_properties={"layers": ["a"]},
            )
            assert placed is None, (url, data_type)
    assert await _connections_at(db_session, host) == []


@pytest.mark.asyncio
async def test_compat_path_moves_service_styles(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    host = _host()
    r = await client.post(
        RASTER,
        json=_layer(
            fixture_get_home_folder["id"],
            url=_getmap(host),
            data_type="wms",
            other_properties={
                "layers": ["a"],
                "service_styles": [
                    {
                        "name": "default",
                        "title": "Default",
                        "legendUrl": f"https://{host}/legend/default.png",
                    },
                    {"name": "grey", "title": "Grey"},
                ],
            },
        ),
    )
    assert r.status_code == 201, r.text
    link = await _link(db_session, r.json()["id"])
    assert link.styles == [
        {
            "name": "default",
            "title": "Default",
            "legend_url": f"https://{host}/legend/default.png",
        },
        {"name": "grey", "title": "Grey", "legend_url": None},
    ]
    stored = await _layer_row(db_session, r.json()["id"])
    assert "service_styles" not in stored.other_properties
    assert "layers" not in stored.other_properties


@pytest.mark.asyncio
async def test_cog_extent_and_default_style_kept(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _host()
    seen_at_style: list[Any] = []
    original = layer_endpoints.insert_dataset_default

    async def insert_default(session: AsyncSession, layer_id: UUID) -> None:
        # The connection_layer row is there before the style row is written.
        seen_at_style.append(await _link(session, layer_id))
        await original(session, layer_id)

    monkeypatch.setattr(layer_endpoints, "insert_dataset_default", insert_default)
    bounds = AsyncMock(return_value=BOUNDS)
    with patch.object(geoapi, "raster_bounds", bounds):
        r = await client.post(
            RASTER,
            json=_layer(
                fixture_get_home_folder["id"],
                url=f"https://{host}/data/a.tif",
                data_type="cog",
            ),
        )
    assert r.status_code == 201, r.text
    layer_id = UUID(r.json()["id"])

    bounds.assert_awaited_once()
    assert bounds.await_args is not None
    assert bounds.await_args.args[0] == layer_id
    assert r.json()["extent"] is not None

    default_style = (
        await db_session.execute(
            text(f"SELECT document FROM {S}.layer_style WHERE layer_id = :l"),
            {"l": layer_id},
        )
    ).first()
    assert default_style is not None

    [connection] = await _connections_at(db_session, host)
    assert connection.kind == "cog" and connection.name == f"{host} (COG)"
    link = await _link(db_session, layer_id)
    assert link.connection_id == connection.id and link.resource == {}
    assert len(seen_at_style) == 1 and seen_at_style[0] is not None
    assert (await _layer_row(db_session, layer_id)).url == f"https://{host}/data/a.tif"


# --- nothing half written ----------------------------------------------------


@pytest.mark.asyncio
async def test_control_characters_refused_before_any_write(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """Postgres refuses NUL in jsonb and text[]: a control character in the
    resource, a style or a legend URL is refused before the layer is
    written, never after it (the engine commits the layer at once)."""
    folder = fixture_get_home_folder
    name = f"control-{uuid4().hex[:8]}"
    server = await _connection(db_session, folder, delivery="server")
    browser = await _connection(db_session, folder)

    async def post(connection_id: UUID, **fields: Any) -> Any:
        body = {
            **_layer(
                folder["id"],
                data_type="wms",
                connection_id=str(connection_id),
                **fields,
            ),
            "name": name,
        }
        return await client.post(RASTER, json=body)

    for resource in (
        {"layers": ["a\u0000"]},
        {"layers": ["a"], "styles": ["s\u0007"]},
        {"layers": ["a"], "format": "image/png\u007f"},
    ):
        r = await post(server, resource=resource)
        assert r.status_code == 400, r.text
        r = await post(browser, resource=resource, url=_getmap(_host()))
        assert r.status_code == 400, r.text
    # The template a browser draws is checked too: the layer's address check
    # (`check_layer_url`) already refuses it as the body is read.
    r = await post(
        browser, resource={"layers": ["a"]}, url=f"https://{_host()}/wms?x=\u0000"
    )
    assert r.status_code == 422, r.text

    for styles in (
        [{"name": "a\u0000"}],
        [{"name": "a", "title": "t\u001f"}],
        [{"name": "a", "legend_url": "https://legend.example.org/a\u0000.png"}],
    ):
        for connection_id in (server, browser):
            r = await post(
                connection_id,
                resource={"layers": ["a"]},
                styles=styles,
                **({"url": _getmap(_host())} if connection_id == browser else {}),
            )
            assert r.status_code == 422, r.text
    r = await post(
        browser,
        resource={"layers": ["a"]},
        url=_getmap(_host()),
        legend_urls=["https://legend.example.org/a\u0000.png"],
    )
    assert r.status_code == 422, r.text
    assert await _layers_named(db_session, name) == 0


@pytest.mark.asyncio
async def test_compat_path_control_character_stays_unlinked(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """`LAYERS=a%00` decodes to a layer name with NUL: treated like no
    resource, before any connection is found or created."""
    host = _host()
    r = await client.post(
        RASTER,
        json=_layer(
            fixture_get_home_folder["id"],
            url=f"https://{host}/wms?bbox={{bbox-epsg-3857}}&LAYERS=a%00",
            data_type="wms",
            other_properties={"layers": ["a"], "width": 256},
        ),
    )
    assert r.status_code == 201, r.text
    assert await _link(db_session, r.json()["id"]) is None
    assert await _connections_at(db_session, host) == []
    stored = await _layer_row(db_session, r.json()["id"])
    assert stored.other_properties["layers"] == ["a"]
    assert stored.other_properties["width"] == 256


@pytest.mark.asyncio
async def test_link_write_failure_removes_the_layer(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any other failure of the link write: the layer just created is
    deleted again, and the answer names nothing that was sent."""
    folder = fixture_get_home_folder
    connection_id = await _connection(db_session, folder)

    async def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("[parameters: ('K3Y-s3cr3t',)]")

    monkeypatch.setattr(layer_endpoints, "write_connection_layer", fail)
    name = f"unlinked-{uuid4().hex[:8]}"
    r = await client.post(
        RASTER,
        json={
            **_layer(
                folder["id"],
                url=_getmap(_host()),
                data_type="wms",
                connection_id=str(connection_id),
                resource={"layers": ["a"]},
            ),
            "name": name,
        },
    )
    assert r.status_code == 500, r.text
    assert "K3Y" not in r.text and "parameters" not in r.text
    assert await _layers_named(db_session, name) == 0


@pytest.mark.asyncio
async def test_compat_path_files_the_connection_in_a_granted_sub_folder(
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """A caller whose only access is a write grant on a sub-folder: the new
    connection goes into that folder, where they can read it, so their next
    layer reuses it."""
    owner, caller = await make_user(), await make_user()
    space_id = await _personal_space(db_session, owner)
    home = await _home_of(db_session, owner)
    sub = Folder(
        id=uuid4(), user_id=owner.id, space_id=space_id, parent_id=home, name="shared"
    )
    db_session.add(sub)
    await db_session.flush()
    await db_session.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, "
            "grantee_type, grantee_id, role_id, granted_by) "
            "VALUES ('folder', :f, 'user', :u, :r, :by)"
        ),
        {"f": sub.id, "u": caller.id, "r": roles["folder-editor"], "by": owner.id},
    )
    await db_session.commit()

    host = _host()
    layer_ids = []
    for _ in range(2):
        r = await client.post(
            RASTER,
            json=_layer(sub.id, url=_getmap(host), data_type="wms"),
            headers=_as(caller.id),
        )
        assert r.status_code == 201, r.text
        layer_ids.append(r.json()["id"])

    [connection] = await _connections_at(db_session, host)
    filed_in = (
        await db_session.execute(
            text(f"SELECT folder_id FROM {S}.connection WHERE id = :id"),
            {"id": connection.id},
        )
    ).scalar_one()
    assert filed_in == sub.id and connection.space_id == space_id
    for layer_id in layer_ids:
        assert (await _link(db_session, layer_id)).connection_id == connection.id


@pytest.mark.asyncio
async def test_legend_urls_must_be_web_addresses(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """Legend URLs, top level and per style: http or https, at most 4096
    characters, at most 50; kept as typed."""
    folder = fixture_get_home_folder
    connection_id = await _connection(db_session, folder)
    base = _layer(
        folder["id"],
        url=_getmap(_host()),
        data_type="wms",
        connection_id=str(connection_id),
        resource={"layers": ["a"]},
    )
    refused = (
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "ftp://legend.example.org/a.png",
        "https:///a.png",
        "https://legend.example.org:port/a.png",
        "https://legend.example.org/" + "x" * 4096,
    )
    for url in refused:
        r = await client.post(RASTER, json={**base, "legend_urls": [url]})
        assert r.status_code == 422, (url, r.text)
        r = await client.post(
            RASTER, json={**base, "styles": [{"name": "a", "legend_url": url}]}
        )
        assert r.status_code == 422, (url, r.text)
    too_many = [f"https://legend.example.org/{index}.png" for index in range(51)]
    r = await client.post(RASTER, json={**base, "legend_urls": too_many})
    assert r.status_code == 422, r.text

    as_typed = "https://Legend.example.org/wms?REQUEST=GetLegendGraphic&LAYER=a b&x={y}"
    longest = "https://legend.example.org/" + "x" * (4096 - 27)
    assert len(longest) == 4096
    kept = [as_typed, longest] + [
        f"https://legend.example.org/{index}.png" for index in range(48)
    ]
    r = await client.post(
        RASTER,
        json={
            **base,
            "legend_urls": kept,
            "styles": [{"name": "a", "legend_url": as_typed}],
        },
    )
    assert r.status_code == 201, r.text
    link = await _link(db_session, r.json()["id"])
    assert link.legend_urls == kept
    assert link.styles == [{"name": "a", "title": None, "legend_url": as_typed}]


# --- the service functions ---------------------------------------------------


@pytest.mark.asyncio
async def test_write_connection_layer_upserts(
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    client: AsyncClient,
) -> None:
    folder = fixture_get_home_folder
    connection_id = await _connection(db_session, folder)
    r = await client.post(
        RASTER,
        json=_layer(
            folder["id"],
            url=_getmap(_host()),
            data_type="wms",
            connection_id=str(connection_id),
            resource={"layers": ["a"]},
            styles=[{"name": "default"}],
        ),
    )
    assert r.status_code == 201, r.text
    layer_id = UUID(r.json()["id"])
    # Back in time first, so a write that left updated_at alone shows.
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET updated_at = now() - interval '1 day' "
            "WHERE layer_id = :l"
        ),
        {"l": layer_id},
    )
    await db_session.commit()
    before = await _link(db_session, layer_id)

    await write_connection_layer(
        db_session,
        layer_id=layer_id,
        connection_id=None,
        placed=PlacedSource(
            url=None, resource={"layers": ["b"]}, legend_urls=None, styles=None
        ),
        state="no_longer_offered",
    )
    await db_session.commit()
    after = await _link(db_session, layer_id)
    assert after.connection_id is None
    assert after.resource == {"layers": ["b"]}
    assert after.legend_urls is None
    assert after.styles is None
    assert after.state == "no_longer_offered"
    assert after.updated_at > before.updated_at
    # SQL NULL, not a JSON null.
    is_null = (
        await db_session.execute(
            text(
                f"SELECT styles IS NULL FROM {S}.connection_layer WHERE layer_id = :l"
            ),
            {"l": layer_id},
        )
    ).scalar_one()
    assert is_null is True


@pytest.mark.unit
def test_core_reexports_the_goatlib_helpers() -> None:
    from goatlib.connections import resources

    assert SERVICE_KEYS is resources.SERVICE_KEYS
    assert styles_from_legacy is resources.styles_from_legacy
    # One rule set with the project import: core keeps no copies.
    from core.services import connection_layers

    assert connection_layers.without_service_keys is resources.without_service_keys
    assert connection_layers.is_plain is resources.is_plain
    assert connection_layers.legacy_legend_urls is resources.legacy_legend_urls
    assert (
        connection_layers.names_one_service_layer is resources.names_one_service_layer
    )
    for copy in ("_plain", "_strings", "_legend_urls_of"):
        assert not hasattr(connection_layers, copy), copy


@pytest.mark.asyncio
async def test_compat_path_keeps_only_web_legend_urls(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """An old client's legend URLs go through goatlib's
    `legacy_legend_urls`, the project import's rule too: web addresses only
    (the route already refuses other schemes there), at most 50."""
    host = _host()
    good = [f"https://{host}/legend/{index}.png" for index in range(55)]
    r = await client.post(
        RASTER,
        json=_layer(
            fixture_get_home_folder["id"],
            url=_getmap(host),
            data_type="wms",
            other_properties={"layers": ["a"], "legend_urls": good},
        ),
    )
    assert r.status_code == 201, r.text
    link = await _link(db_session, r.json()["id"])
    assert link is not None
    assert link.legend_urls == good[:50]


@pytest.mark.asyncio
async def test_compat_path_wmts_tile_template_has_an_empty_resource(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """Ruling T14-1: a z/x/y template stored as WMTS is a direct address,
    even when `other_properties.layers` names a layer."""
    host = _host()
    r = await client.post(
        RASTER,
        json=_layer(
            fixture_get_home_folder["id"],
            url=f"https://{host}/tiles/{{z}}/{{x}}/{{y}}.png",
            data_type="wmts",
            other_properties={"layers": ["a"]},
        ),
    )
    assert r.status_code == 201, r.text
    link = await _link(db_session, r.json()["id"])
    assert link is not None and link.resource == {}
