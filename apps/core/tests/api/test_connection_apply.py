"""Fixing a connection's address (connections spec D18) and the editors' list
of what its layers show of the service.

`POST /connection/{id}/apply` changes the address, sign-in or delivery in one
transaction. Server delivery: nothing is rebuilt, the layers lose any address
and legend of their own. Browser delivery: every live layer comes with its new
template, or is marked "no longer offered"; a body that leaves one out is
refused, so no layer stays on the old address. A sign-in left out is kept, but
never for a new host. Every apply clears the stored service description.

`GET /connection/{id}/layers` gives editors each live layer's resource, the
input of the browser rebuild.
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.db.models.organization import Organization
from core.db.models.user import User
from core.schemas.connection import ConnectionApply
from core.services import connection_layers
from cryptography.fernet import Fernet
from goatlib.secrets import SecretBox
from httpx import AsyncClient
from jose import jwt
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import _personal_space, insert_connection

# The authorization fixtures (seeded roles, users, organisations, real
# tokens), made visible to pytest in this module.
authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org
auth_on = authz_fixtures.auth_on

API = settings.API_V2_STR
URL = f"{API}/connection"
RASTER = f"{API}/layer/raster"
S = settings.SCHEMA
PASSWORD = "pw-apply-s3cr3t"
NEW_HOST_NEEDS_SIGN_IN = "Enter the sign-in again for a new host"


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


def _as(user_id: UUID) -> dict[str, str]:
    """With AUTH off, `get_user_id` takes `sub` from an unverified token."""
    token = jwt.encode({"sub": str(user_id)}, "k", algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _getmap(host: str, layer: str) -> str:
    return (
        f"https://{host}/wms?bbox={{bbox-epsg-3857}}&SERVICE=WMS&REQUEST=GetMap"
        f"&LAYERS={layer}&STYLES=&FORMAT=image/png&CRS=EPSG:3857"
    )


def _legend(host: str, layer: str) -> str:
    return f"https://{host}/wms?REQUEST=GetLegendGraphic&LAYER={layer}"


def _moved(layer_id: str, host: str, name: str, **extra: Any) -> dict[str, Any]:
    """An offered layer of a browser delivered connection at its new host."""
    return {
        "layer_id": layer_id,
        "offered": True,
        "url": _getmap(host, name),
        "legend_urls": [_legend(host, name)],
        **extra,
    }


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
    """A connection made through the create route, in the folder's space."""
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
    styles: list[dict[str, Any]] | None = None,
) -> str:
    """A WMS layer of the connection showing service layer `name`; with
    `host`, drawn by the browser from that host."""
    body: dict[str, Any] = {
        "folder_id": str(folder["id"]),
        "name": f"Layer {name}",
        "type": "raster",
        "data_type": "wms",
        "connection_id": connection_id,
        "resource": {"layers": [name]},
    }
    if host is not None:
        body["url"] = _getmap(host, name)
        body["legend_urls"] = [_legend(host, name)]
    if styles is not None:
        body["styles"] = styles
    r = await client.post(RASTER, json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def _browser_world(
    client: AsyncClient, db: AsyncSession, folder: dict[str, Any]
) -> tuple[str, str, list[str]]:
    """A browser delivered WMS connection with two layers, "a" and "b", each
    with a legend and one offered style."""
    host = _host()
    connection = await _create_connection(client, db, folder, url=f"https://{host}/wms")
    layers = [
        await _add_layer(
            client,
            folder,
            connection["id"],
            name=name,
            host=host,
            styles=[
                {
                    "name": "default",
                    "title": "Default",
                    "legend_url": _legend(host, name),
                }
            ],
        )
        for name in ("a", "b")
    ]
    return connection["id"], host, layers


async def _connection_row(db: AsyncSession, connection_id: str) -> Any:
    return (
        await db.execute(
            text(
                "SELECT *, service_description::text AS description_text "
                f"FROM {S}.connection WHERE id = :id"
            ),
            {"id": UUID(connection_id)},
        )
    ).one()


async def _layer_row(db: AsyncSession, layer_id: str) -> Any:
    return (
        await db.execute(
            text(f"SELECT url, deleted_at, updated_at FROM {S}.layer WHERE id = :id"),
            {"id": UUID(layer_id)},
        )
    ).one()


async def _link(db: AsyncSession, layer_id: str) -> Any:
    return (
        await db.execute(
            text(
                "SELECT connection_id, resource, resource::text AS resource_text, "
                f"legend_urls, styles, state, updated_at FROM {S}.connection_layer "
                "WHERE layer_id = :id"
            ),
            {"id": UUID(layer_id)},
        )
    ).one()


async def _snapshot(
    db: AsyncSession, connection_id: str, layer_ids: list[str]
) -> tuple[Any, ...]:
    """Everything an apply may write, as text where it is JSON."""
    connection = (
        await db.execute(
            text(
                "SELECT name, url, config::text, delivery, auth_kind, "
                "secret_encrypted, secret_hint::text, status, status_detail, "
                "failing_since, updated_at, service_description::text, described_at "
                f"FROM {S}.connection WHERE id = :id"
            ),
            {"id": UUID(connection_id)},
        )
    ).one()
    layers = (
        await db.execute(
            text(
                "SELECT l.id, l.url, l.updated_at, cl.connection_id, "
                "cl.resource::text, cl.legend_urls, cl.styles::text, cl.state, "
                f"cl.updated_at FROM {S}.layer l "
                f"LEFT JOIN {S}.connection_layer cl ON cl.layer_id = l.id "
                "WHERE l.id = ANY(:ids) ORDER BY l.id"
            ),
            {"ids": [UUID(layer_id) for layer_id in layer_ids]},
        )
    ).all()
    return tuple(connection), tuple(tuple(row) for row in layers)


async def _describe(db: AsyncSession, connection_id: str) -> None:
    """A stored service description, as geoapi writes it."""
    await db.execute(
        text(
            f"UPDATE {S}.connection SET service_description = CAST(:d AS jsonb), "
            "described_at = now() - interval '1 hour' WHERE id = :id"
        ),
        {"d": json.dumps({"title": "Stored"}), "id": UUID(connection_id)},
    )
    await db.commit()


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


async def _grant(
    db: AsyncSession, connection_id: str, user_id: UUID, role_id: UUID
) -> None:
    await db.execute(
        text(
            f"INSERT INTO {S}.resource_grant (resource_type, resource_id, "
            "grantee_type, grantee_id, role_id) "
            "VALUES ('connection', :r, 'user', :u, :role)"
        ),
        {"r": UUID(connection_id), "u": user_id, "role": role_id},
    )


def _basic(**overrides: Any) -> dict[str, Any]:
    return {
        "auth_kind": "basic",
        "secret": {"username": "ann", "password": PASSWORD},
        **overrides,
    }


# --- browser delivery ----------------------------------------------------------


@pytest.mark.asyncio
async def test_apply_browser_moves_every_layer(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    cid, host, layers = await _browser_world(client, db_session, folder)
    project_id = await _project(client, folder)
    r = await client.post(
        f"{API}/project/{project_id}/layer", params={"layer_ids": layers}
    )
    assert r.status_code == 200, r.text
    await db_session.execute(
        text(
            f"UPDATE {S}.layer_project SET other_properties = CAST(:p AS jsonb) "
            "WHERE layer_id = ANY(:ids)"
        ),
        {
            "p": json.dumps({"tile_size": 512, "note": "kept"}),
            "ids": [UUID(layer_id) for layer_id in layers],
        },
    )
    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET status = 'failed', "
            "status_detail = 'The server answers 404 Not found', "
            "failing_since = now() WHERE id = :id"
        ),
        {"id": UUID(cid)},
    )
    await db_session.commit()
    link_sql = text(
        f"SELECT id, other_properties::text FROM {S}.layer_project "
        "WHERE layer_id = ANY(:ids) ORDER BY id"
    )
    link_params = {"ids": [UUID(layer_id) for layer_id in layers]}
    project_links = (await db_session.execute(link_sql, link_params)).all()
    resources = {
        layer_id: (await _link(db_session, layer_id)).resource_text
        for layer_id in layers
    }

    new_host = _host()
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "url": f"https://{new_host}/wms",
            "layers": [
                _moved(layers[0], new_host, "a"),
                _moved(layers[1], new_host, "b"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated"] == 2 and r.json()["no_longer_offered"] == 0
    read = r.json()["connection"]
    assert read["url"] == f"https://{new_host}/wms"
    assert read["delivery"] == "browser"
    assert read["status"] == "unknown" and read["status_detail"] is None
    assert read["failing_since"] is None

    for layer_id, name in zip(layers, ("a", "b"), strict=True):
        assert (await _layer_row(db_session, layer_id)).url == _getmap(new_host, name)
        link = await _link(db_session, layer_id)
        assert link.connection_id == UUID(cid)
        assert link.legend_urls == [_legend(new_host, name)]
        assert link.state == "ok"
        # Resource and styles were left out: both kept.
        assert link.resource_text == resources[layer_id]
        assert link.styles == [
            {"name": "default", "title": "Default", "legend_url": _legend(host, name)}
        ]
    # The project links carry no service keys: apply leaves them alone.
    assert (await db_session.execute(link_sql, link_params)).all() == project_links


@pytest.mark.asyncio
async def test_apply_replaces_resource_and_styles_when_sent(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    cid, _, layers = await _browser_world(client, db_session, folder)
    new_host = _host()
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "url": f"https://{new_host}/wms",
            "layers": [
                _moved(
                    layers[0],
                    new_host,
                    "a2",
                    resource={"layers": ["a2"], "styles": ["dark"]},
                    styles=[{"name": "dark", "legend_url": _legend(new_host, "a2")}],
                ),
                _moved(layers[1], new_host, "b", styles=[]),
            ],
        },
    )
    assert r.status_code == 200, r.text
    first = await _link(db_session, layers[0])
    assert first.resource == {"layers": ["a2"], "styles": ["dark"]}
    assert first.styles == [
        {"name": "dark", "title": None, "legend_url": _legend(new_host, "a2")}
    ]
    # An empty list: the service offers no styles any more.
    assert (await _link(db_session, layers[1])).styles is None


@pytest.mark.asyncio
async def test_apply_missing_layer_400(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    cid, _, layers = await _browser_world(client, db_session, fixture_get_home_folder)
    before = await _snapshot(db_session, cid, layers)
    new_host = _host()
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "url": f"https://{new_host}/wms",
            "layers": [_moved(layers[0], new_host, "a")],
        },
    )
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert layers[1] in detail and layers[0] not in detail
    assert new_host not in detail
    assert await _snapshot(db_session, cid, layers) == before


@pytest.mark.asyncio
async def test_apply_refuses_other_layers_and_bad_sources(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A layer of another connection, a layer sent twice, a source that
    cannot be drawn: 400 with a message that repeats nothing sent (422 for
    a template that is no web address), and nothing changes."""
    folder = fixture_get_home_folder
    cid, _, layers = await _browser_world(client, db_session, folder)
    other_cid, other_host, other_layers = await _browser_world(
        client, db_session, folder
    )
    other_layer = other_layers[0]
    before = await _snapshot(db_session, cid, layers)
    other_before = await _snapshot(db_session, other_cid, [other_layer])
    new_host = _host()
    ftp_host = _host()
    both = [_moved(layers[0], new_host, "a"), _moved(layers[1], new_host, "b")]
    bodies = [
        ([*both, _moved(other_layer, new_host, "a")], 400),
        ([*both, _moved(layers[0], new_host, "a")], 400),
        ([_moved(layers[0], new_host, "a", resource={"layer": "x"}), both[1]], 400),
        ([{"layer_id": layers[0], "offered": True}, both[1]], 400),
        (
            [_moved(layers[0], new_host, "a", url=f"ftp://{ftp_host}/wms"), both[1]],
            422,
        ),
    ]
    for layer_bodies, expected in bodies:
        r = await client.post(
            f"{URL}/{cid}/apply",
            json={"url": f"https://{new_host}/wms", "layers": layer_bodies},
        )
        assert r.status_code == expected, r.text
        for host in (new_host, other_host, ftp_host):
            assert host not in r.text
    assert await _snapshot(db_session, cid, layers) == before
    assert await _snapshot(db_session, other_cid, [other_layer]) == other_before


@pytest.mark.asyncio
async def test_apply_takes_at_most_ten_thousand_layers(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    cid, _, layers = await _browser_world(client, db_session, fixture_get_home_folder)
    entry = {"layer_id": layers[0], "offered": False}
    # 10,000 pass validation (and are refused as duplicates), 10,001 do not.
    at_cap = await client.post(f"{URL}/{cid}/apply", json={"layers": [entry] * 10_000})
    assert at_cap.status_code == 400, at_cap.text
    over = await client.post(f"{URL}/{cid}/apply", json={"layers": [entry] * 10_001})
    assert over.status_code == 422, over.text[:300]


@pytest.mark.asyncio
async def test_apply_refuses_a_trashed_layer(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A trashed layer of the same connection is not one to send; left out,
    it keeps its address."""
    folder = fixture_get_home_folder
    cid, host, layers = await _browser_world(client, db_session, folder)
    trashed = await _add_layer(client, folder, cid, name="c", host=host)
    await db_session.execute(
        text(f"UPDATE {S}.layer SET deleted_at = now() WHERE id = :id"),
        {"id": UUID(trashed)},
    )
    await db_session.commit()
    before = await _snapshot(db_session, cid, [*layers, trashed])
    new_host = _host()
    live = [_moved(layers[0], new_host, "a"), _moved(layers[1], new_host, "b")]

    r = await client.post(
        f"{URL}/{cid}/apply",
        json={"layers": [*live, _moved(trashed, new_host, "c")]},
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "Only live layers of this connection can be sent"
    assert await _snapshot(db_session, cid, [*layers, trashed]) == before

    r = await client.post(f"{URL}/{cid}/apply", json={"layers": live})
    assert r.status_code == 200, r.text
    assert (await _layer_row(db_session, trashed)).url == _getmap(host, "c")


@pytest.mark.asyncio
async def test_apply_is_atomic(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second layer's write fails: the connection, the first layer and
    the stored description are as they were."""
    cid, _, layers = await _browser_world(client, db_session, fixture_get_home_folder)
    await _describe(db_session, cid)
    before = await _snapshot(db_session, cid, layers)

    real = connection_layers.write_connection_layer
    calls = 0

    async def fails_second(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("the second write fails")
        await real(*args, **kwargs)

    monkeypatch.setattr(connection_layers, "write_connection_layer", fails_second)
    new_host = _host()
    with pytest.raises(RuntimeError):
        await client.post(
            f"{URL}/{cid}/apply",
            json={
                "url": f"https://{new_host}/wms",
                "layers": [
                    _moved(layers[0], new_host, "a"),
                    _moved(layers[1], new_host, "b"),
                ],
            },
        )
    assert calls == 2
    after = await _snapshot(db_session, cid, layers)
    assert after == before
    row = await _connection_row(db_session, cid)
    assert row.description_text is not None and row.described_at is not None


@pytest.mark.asyncio
async def test_no_longer_offered_kept(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    cid, host, layers = await _browser_world(
        client, db_session, fixture_get_home_folder
    )
    gone_before = await _link(db_session, layers[1])
    new_host = _host()
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "url": f"https://{new_host}/wms",
            "layers": [
                _moved(layers[0], new_host, "a"),
                {"layer_id": layers[1], "offered": False},
            ],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated"] == 1 and r.json()["no_longer_offered"] == 1

    gone = await _layer_row(db_session, layers[1])
    assert gone.url == _getmap(host, "b")
    assert gone.deleted_at is None
    link = await _link(db_session, layers[1])
    assert link.state == "no_longer_offered"
    assert link.connection_id == UUID(cid)
    assert link.resource_text == gone_before.resource_text
    assert link.legend_urls == gone_before.legend_urls
    assert (await _link(db_session, layers[0])).state == "ok"

    # Offered again later: back to ok. The first layer's address is the same
    # as before, so its `updated_at` stays; the second one's moves.
    unchanged = await _layer_row(db_session, layers[0])
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "layers": [
                _moved(layers[0], new_host, "a"),
                _moved(layers[1], new_host, "b"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    assert (await _link(db_session, layers[1])).state == "ok"
    assert (await _layer_row(db_session, layers[0])).updated_at == unchanged.updated_at
    moved = await _layer_row(db_session, layers[1])
    assert moved.url == _getmap(new_host, "b")
    assert moved.updated_at > gone.updated_at


@pytest.mark.asyncio
async def test_kept_styles_tolerate_stored_entries(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """`connection_layer.styles` is free JSONB (the backfill writes it too):
    keeping it keeps only what validates, never a 500."""
    cid, _, layers = await _browser_world(client, db_session, fixture_get_home_folder)
    await db_session.execute(
        text(
            f"UPDATE {S}.connection_layer SET styles = CAST(:s AS jsonb) "
            "WHERE layer_id = :id"
        ),
        {
            "s": json.dumps(
                [
                    {"title": "No name"},
                    {
                        "name": "kept",
                        "title": "Kept",
                        "legend_url": "ftp://legend.example.org/a.png",
                    },
                    "junk",
                ]
            ),
            "id": UUID(layers[0]),
        },
    )
    await db_session.commit()
    new_host = _host()
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "layers": [
                _moved(layers[0], new_host, "a"),
                _moved(layers[1], new_host, "b"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    assert (await _link(db_session, layers[0])).styles == [
        {"name": "kept", "title": "Kept", "legend_url": None}
    ]


# --- server delivery -----------------------------------------------------------


@pytest.mark.asyncio
async def test_server_apply_changes_address_only(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    folder = fixture_get_home_folder
    connection = await _create_connection(client, db_session, folder, delivery="server")
    cid = connection["id"]
    layers = [await _add_layer(client, folder, cid, name=name) for name in ("a", "b")]
    resources = {
        layer_id: (await _link(db_session, layer_id)).resource_text
        for layer_id in layers
    }
    stamps = {
        layer_id: (
            (await _layer_row(db_session, layer_id)).updated_at,
            (await _link(db_session, layer_id)).updated_at,
        )
        for layer_id in layers
    }
    before = await _connection_row(db_session, cid)

    refused = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "url": f"https://{_host()}/wms",
            "layers": [{"layer_id": layers[0], "offered": False}],
        },
    )
    assert refused.status_code == 400, refused.text
    assert (await _connection_row(db_session, cid)).url == before.url

    new_url = f"https://{_host()}/wms?map=/maps/a.map"
    r = await client.post(f"{URL}/{cid}/apply", json={"url": new_url})
    assert r.status_code == 200, r.text
    assert r.json()["connection"]["url"] == new_url
    assert r.json()["connection"]["delivery"] == "server"
    assert r.json()["updated"] == 2 and r.json()["no_longer_offered"] == 0
    after = await _connection_row(db_session, cid)
    assert after.url == new_url
    assert after.updated_at > before.updated_at
    for layer_id in layers:
        link = await _link(db_session, layer_id)
        assert link.resource_text == resources[layer_id]
        assert link.legend_urls is None
        layer = await _layer_row(db_session, layer_id)
        assert layer.url is None
        # Nothing of the layer changed: neither row is rewritten.
        assert (layer.updated_at, link.updated_at) == stamps[layer_id]


@pytest.mark.asyncio
async def test_switch_to_browser_rebuilds_layers(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A server delivered connection without sign-in moves to the browser:
    every layer gets its template and legends, as a browser layer."""
    folder = fixture_get_home_folder
    connection = await _create_connection(client, db_session, folder, delivery="server")
    cid = connection["id"]
    layers = [await _add_layer(client, folder, cid, name=name) for name in ("a", "b")]
    resources = {
        layer_id: (await _link(db_session, layer_id)).resource_text
        for layer_id in layers
    }
    new_host = _host()

    # The layers must come along.
    refused = await client.post(
        f"{URL}/{cid}/apply",
        json={"url": f"https://{new_host}/wms", "delivery": "browser"},
    )
    assert refused.status_code == 400, refused.text
    assert (await _connection_row(db_session, cid)).delivery == "server"

    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "url": f"https://{new_host}/wms",
            "delivery": "browser",
            "layers": [
                _moved(layers[0], new_host, "a"),
                _moved(layers[1], new_host, "b"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["connection"]["delivery"] == "browser"
    assert r.json()["updated"] == 2 and r.json()["no_longer_offered"] == 0
    for layer_id, name in zip(layers, ("a", "b"), strict=True):
        assert (await _layer_row(db_session, layer_id)).url == _getmap(new_host, name)
        link = await _link(db_session, layer_id)
        assert link.legend_urls == [_legend(new_host, name)]
        assert link.state == "ok"
        assert link.resource_text == resources[layer_id]


@pytest.mark.asyncio
async def test_switch_to_server_with_sign_in(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    secrets_key: str,
) -> None:
    folder = fixture_get_home_folder
    cid, host, layers = await _browser_world(client, db_session, folder)
    trashed = await _add_layer(client, folder, cid, name="c", host=host)
    await db_session.execute(
        text(f"UPDATE {S}.layer SET deleted_at = now() WHERE id = :id"),
        {"id": UUID(trashed)},
    )
    await db_session.commit()
    resources = {
        layer_id: (await _link(db_session, layer_id)).resource_text
        for layer_id in [*layers, trashed]
    }

    # A refused body never repeats the password (the connection 422 handler),
    # also where pydantic's own error quotes it: a password over the length
    # cap, a sign-in that is not an object.
    for invalid_body in (
        _basic(secret={"username": "ann", "password": PASSWORD + "x" * 4096}),
        _basic(secret=["ann", PASSWORD]),
    ):
        with pytest.raises(ValidationError) as raw:
            ConnectionApply.model_validate(invalid_body)
        assert PASSWORD in str(raw.value.errors())
        invalid = await client.post(f"{URL}/{cid}/apply", json=invalid_body)
        assert invalid.status_code == 422, invalid.text
        assert PASSWORD not in invalid.text

    # A sign-in makes the connection server delivered: no layers to send.
    refused = await client.post(
        f"{URL}/{cid}/apply",
        json=_basic(
            layers=[_moved(layers[0], host, "a"), _moved(layers[1], host, "b")]
        ),
    )
    assert refused.status_code == 400, refused.text
    assert PASSWORD not in refused.text

    r = await client.post(f"{URL}/{cid}/apply", json=_basic(delivery="browser"))
    assert r.status_code == 200, r.text
    assert PASSWORD not in r.text
    assert "secret_encrypted" not in r.text
    read = r.json()["connection"]
    assert read["delivery"] == "server" and read["auth_kind"] == "basic"
    assert read["secret_hint"] == {"username": "ann"}
    row = await _connection_row(db_session, cid)
    assert row.secret_encrypted not in r.text
    assert SecretBox([secrets_key]).decrypt(row.secret_encrypted) == {
        "username": "ann",
        "password": PASSWORD,
    }

    # Every linked layer, the trashed one too, loses its own address.
    for layer_id in [*layers, trashed]:
        assert (await _layer_row(db_session, layer_id)).url is None
        link = await _link(db_session, layer_id)
        assert link.legend_urls is None
        assert link.resource_text == resources[layer_id]
    for layer_id in layers:
        styles = (await _link(db_session, layer_id)).styles
        assert styles == [{"name": "default", "title": "Default", "legend_url": None}]


# --- sign-in -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_keep_secret_when_none(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    host = _host()
    connection = await _create_connection(
        client,
        db_session,
        fixture_get_home_folder,
        url=f"https://{host}/wms",
        **_basic(),
    )
    cid = connection["id"]
    before = await _connection_row(db_session, cid)
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={"url": f"https://{host.upper()}/other/wms", "name": "Moved"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["connection"]["secret_hint"] == {"username": "ann"}
    after = await _connection_row(db_session, cid)
    assert after.url == f"https://{host.upper()}/other/wms"
    assert after.name == "Moved"
    assert after.secret_encrypted == before.secret_encrypted
    assert after.secret_hint == before.secret_hint
    assert after.auth_kind == "basic" and after.delivery == "server"


@pytest.mark.asyncio
async def test_new_host_needs_sign_in(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    secrets_key: str,
) -> None:
    folder = fixture_get_home_folder
    connection = await _create_connection(client, db_session, folder, **_basic())
    cid = connection["id"]
    before = await _snapshot(db_session, cid, [])
    other = f"https://other-{uuid4().hex[:8]}.example.com/wms"
    for body in ({"url": other}, {"url": other, "auth_kind": "basic"}):
        r = await client.post(f"{URL}/{cid}/apply", json=body)
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == NEW_HOST_NEEDS_SIGN_IN
    assert await _snapshot(db_session, cid, []) == before

    # Typed again, the sign-in goes with the new host.
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={"url": other, "secret": {"username": "bob", "password": "pw-new-1"}},
    )
    assert r.status_code == 200, r.text
    assert "pw-new-1" not in r.text
    row = await _connection_row(db_session, cid)
    assert row.url == other
    assert SecretBox([secrets_key]).decrypt(row.secret_encrypted) == {
        "username": "bob",
        "password": "pw-new-1",
    }

    # A tile template's `{s}` is the subdomain "a", as on create.
    tiles = f"t-{uuid4().hex[:8]}.example.org"
    xyz = await _create_connection(
        client,
        db_session,
        folder,
        kind="xyz",
        url=f"https://{{s}}.{tiles}/{{z}}/{{x}}/{{y}}.png",
        **_basic(),
    )
    kept = await client.post(
        f"{URL}/{xyz['id']}/apply",
        json={"url": f"https://a.{tiles}/{{z}}/{{x}}/{{y}}.png?v=2"},
    )
    assert kept.status_code == 200, kept.text


@pytest.mark.asyncio
async def test_sign_in_changes(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """Dropping a sign-in clears it; a new or different sign-in kind needs
    its secret; a kept sign-in still needs https."""
    folder = fixture_get_home_folder
    host = _host()
    signed = await _create_connection(
        client, db_session, folder, url=f"https://{host}/wms", **_basic()
    )
    plain = await _create_connection(client, db_session, folder)
    signed_before = await _snapshot(db_session, signed["id"], [])
    plain_before = await _snapshot(db_session, plain["id"], [])

    refusals = [
        (plain["id"], {"auth_kind": "basic"}, "Enter a user name and a password"),
        (signed["id"], {"auth_kind": "api_key"}, "Enter the key"),
        (
            signed["id"],
            {"url": f"http://{host}/wms"},
            "A sign-in needs an https address",
        ),
        (
            signed["id"],
            {"auth_kind": "none", "secret": {"username": "ann", "password": "x"}},
            "A secret needs a sign-in kind",
        ),
    ]
    for cid, body, detail in refusals:
        r = await client.post(f"{URL}/{cid}/apply", json=body)
        assert r.status_code == 400, (body, r.text)
        assert r.json()["detail"] == detail
    assert await _snapshot(db_session, signed["id"], []) == signed_before
    assert await _snapshot(db_session, plain["id"], []) == plain_before

    r = await client.post(f"{URL}/{signed['id']}/apply", json={"auth_kind": "none"})
    assert r.status_code == 200, r.text
    row = await _connection_row(db_session, signed["id"])
    assert row.auth_kind == "none"
    assert row.secret_encrypted is None and row.secret_hint is None
    assert r.json()["connection"]["secret_hint"] is None


@pytest.mark.asyncio
async def test_kept_key_and_the_address(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """A kept API key: its query parameter still leaves the address. Core
    never decrypts a kept key, so it is not looked for elsewhere in the
    address; a key typed again is."""
    host = _host()
    key = "k-apply-secret-1234"
    connection = await _create_connection(
        client,
        db_session,
        fixture_get_home_folder,
        url=f"https://{host}/wms?x=1",
        auth_kind="api_key",
        secret={"key": key},
    )
    cid = connection["id"]
    token = (await _connection_row(db_session, cid)).secret_encrypted

    r = await client.post(
        f"{URL}/{cid}/apply", json={"url": f"https://{host}/wms?apikey=typed&y=2"}
    )
    assert r.status_code == 200, r.text
    row = await _connection_row(db_session, cid)
    assert row.url == f"https://{host}/wms?y=2"
    assert row.secret_encrypted == token
    assert r.json()["connection"]["secret_hint"] == {"key_last4": "1234"}

    in_path = f"https://{host}/{key}/wms"
    r = await client.post(f"{URL}/{cid}/apply", json={"url": in_path})
    assert r.status_code == 200, r.text
    assert (await _connection_row(db_session, cid)).secret_encrypted == token

    r = await client.post(
        f"{URL}/{cid}/apply", json={"url": in_path, "secret": {"key": key}}
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "Remove the key from the address"
    assert key not in r.text


@pytest.mark.asyncio
async def test_config_merges_into_the_stored_one(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    """The settings sent replace only their own fields: a kept header key
    stays a header with its name (a reset to the defaults would send it as
    `?apikey=`)."""
    host = _host()
    connection = await _create_connection(
        client,
        db_session,
        fixture_get_home_folder,
        url=f"https://{host}/wms",
        auth_kind="api_key",
        secret={"key": "k-header-secret-5678"},
        config={"api_key_in": "header", "api_key_name": "X-Api-Key", "title": "T"},
    )
    cid = connection["id"]
    token = (await _connection_row(db_session, cid)).secret_encrypted

    r = await client.post(f"{URL}/{cid}/apply", json={"config": {}})
    assert r.status_code == 200, r.text
    row = await _connection_row(db_session, cid)
    assert row.config["api_key_in"] == "header"
    assert row.config["api_key_name"] == "X-Api-Key"
    assert row.config["title"] == "T"
    assert row.secret_encrypted == token

    r = await client.post(
        f"{URL}/{cid}/apply", json={"config": {"api_key_name": "token"}}
    )
    assert r.status_code == 200, r.text
    row = await _connection_row(db_session, cid)
    assert row.config["api_key_in"] == "header"
    assert row.config["api_key_name"] == "token"
    assert row.config["title"] == "T"
    assert row.secret_encrypted == token

    # A field sent as null is removed.
    r = await client.post(f"{URL}/{cid}/apply", json={"config": {"title": None}})
    assert r.status_code == 200, r.text
    assert "title" not in (await _connection_row(db_session, cid)).config

    # The merged settings keep the size cap, though each part is below it.
    r = await client.post(f"{URL}/{cid}/apply", json={"config": {"title": "t" * 2500}})
    assert r.status_code == 200, r.text
    before = await _snapshot(db_session, cid, [])
    r = await client.post(f"{URL}/{cid}/apply", json={"config": {"note": "n" * 2500}})
    assert r.status_code == 400, r.text
    assert (
        r.json()["detail"] == "The connection settings are not valid after the change"
    )
    assert await _snapshot(db_session, cid, []) == before


# --- WFS: layers are copies in GOAT --------------------------------------------


async def _wfs_world(db: AsyncSession, folder: dict[str, Any]) -> tuple[str, str, str]:
    """A WFS connection as the backfill creates it (browser delivery, no
    sign-in) and one feature copy linked to it. The copy carries a url and
    legend URLs, which the server path would clear: nothing may touch it."""
    host = _host()
    space_id = await _space_of(db, folder["id"])
    connection_id = await insert_connection(
        db,
        space_id,
        UUID(str(folder["id"])),
        settings.DEFAULT_USER_ID,
        kind="wfs",
        url=f"https://{host}/wfs",
        delivery="browser",
    )
    layer_id = uuid4()
    await db.execute(
        text(
            f"INSERT INTO {S}.layer (id, user_id, folder_id, space_id, name, "
            "type, feature_layer_type, feature_layer_geometry_type, data_type, "
            "url, other_properties, updated_at) VALUES (:id, :u, :f, :s, "
            "'Parcels', 'feature', 'standard', 'polygon', 'wfs', :url, "
            "CAST(:props AS jsonb), now())"
        ),
        {
            "id": layer_id,
            "u": settings.DEFAULT_USER_ID,
            "f": UUID(str(folder["id"])),
            "s": space_id,
            "url": f"https://{host}/wfs?SERVICE=WFS&TYPENAMES=ave:Flurstueck",
            "props": json.dumps({"note": "kept"}),
        },
    )
    await db.execute(
        text(
            f"INSERT INTO {S}.connection_layer (layer_id, connection_id, "
            "resource, legend_urls, state) VALUES (:l, :c, CAST(:r AS jsonb), "
            ":legends, 'ok')"
        ),
        {
            "l": layer_id,
            "c": connection_id,
            "r": json.dumps({"type_name": "ave:Flurstueck", "srs": "EPSG:25832"}),
            "legends": [f"https://{host}/legend.png"],
        },
    )
    await db.commit()
    return str(connection_id), host, str(layer_id)


async def _copy_rows(db: AsyncSession, layer_id: str) -> tuple[Any, ...]:
    """The copy's layer and link rows, JSON as text."""
    return tuple(
        (
            await db.execute(
                text(
                    "SELECT l.url, l.other_properties::text, l.updated_at, "
                    "l.deleted_at, cl.connection_id, cl.resource::text, "
                    "cl.legend_urls, cl.styles::text, cl.state, cl.updated_at "
                    f"FROM {S}.layer l JOIN {S}.connection_layer cl "
                    "ON cl.layer_id = l.id WHERE l.id = :id"
                ),
                {"id": UUID(layer_id)},
            )
        ).one()
    )


@pytest.mark.asyncio
async def test_wfs_apply_changes_the_address_only(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.crud import crud_project

    cid, _, copy = await _wfs_world(db_session, fixture_get_home_folder)
    await _describe(db_session, cid)
    copy_before = await _copy_rows(db_session, copy)
    patched: list[list[UUID]] = []
    real = crud_project.patch_public_snapshots

    async def records(conn: Any, layer_ids: Any) -> int:
        patched.append(list(layer_ids))
        return await real(conn, layer_ids)

    monkeypatch.setattr(crud_project, "patch_public_snapshots", records)

    new_url = f"https://{_host()}/geoserver/wfs"
    r = await client.post(f"{URL}/{cid}/apply", json={"url": new_url, "layers": []})
    assert r.status_code == 200, r.text
    assert r.json()["connection"]["url"] == new_url
    assert r.json()["connection"]["delivery"] == "browser"
    assert r.json()["updated"] == 0 and r.json()["no_longer_offered"] == 0
    row = await _connection_row(db_session, cid)
    assert row.url == new_url and row.status == "unknown"
    assert row.service_description is None and row.described_at is None
    assert await _copy_rows(db_session, copy) == copy_before
    # The copy's published snapshots still learn the connection's new state.
    assert patched == [[UUID(copy)]]


@pytest.mark.asyncio
async def test_wfs_apply_refuses_layers(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    cid, host, copy = await _wfs_world(db_session, fixture_get_home_folder)
    before = await _snapshot(db_session, cid, [copy])
    r = await client.post(
        f"{URL}/{cid}/apply",
        json={
            "url": f"https://{_host()}/wfs",
            "layers": [
                {
                    "layer_id": copy,
                    "offered": True,
                    "url": f"https://{host}/wfs?SERVICE=WFS",
                }
            ],
        },
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == (
        "A WFS connection takes no layers: its layers are copies in GOAT"
    )
    assert await _snapshot(db_session, cid, [copy]) == before


@pytest.mark.asyncio
async def test_wfs_sign_in_moves_to_server_and_leaves_the_copy(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    secrets_key: str,
) -> None:
    cid, _, copy = await _wfs_world(db_session, fixture_get_home_folder)
    copy_before = await _copy_rows(db_session, copy)
    r = await client.post(f"{URL}/{cid}/apply", json=_basic())
    assert r.status_code == 200, r.text
    assert PASSWORD not in r.text
    read = r.json()["connection"]
    assert read["delivery"] == "server" and read["auth_kind"] == "basic"
    row = await _connection_row(db_session, cid)
    assert row.secret_encrypted not in r.text
    assert SecretBox([secrets_key]).decrypt(row.secret_encrypted) == {
        "username": "ann",
        "password": PASSWORD,
    }
    # No url or legend of the copy is cleared, unlike a raster layer's.
    assert await _copy_rows(db_session, copy) == copy_before


# --- the stored description ----------------------------------------------------


@pytest.mark.asyncio
async def test_apply_clears_description(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    connection = await _create_connection(
        client, db_session, fixture_get_home_folder, delivery="server"
    )
    cid = connection["id"]
    await _describe(db_session, cid)
    r = await client.post(f"{URL}/{cid}/apply", json={"url": f"https://{_host()}/wms"})
    assert r.status_code == 200, r.text
    assert r.json()["connection"]["described_at"] is None
    row = await _connection_row(db_session, cid)
    assert row.service_description is None and row.described_at is None


@pytest.mark.asyncio
async def test_patch_keeps_description(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
) -> None:
    connection = await _create_connection(client, db_session, fixture_get_home_folder)
    cid = connection["id"]
    await _describe(db_session, cid)
    before = await _connection_row(db_session, cid)
    r = await client.patch(f"{URL}/{cid}", json={"name": "Renamed"})
    assert r.status_code == 200, r.text
    after = await _connection_row(db_session, cid)
    assert after.name == "Renamed"
    assert after.description_text == before.description_text
    assert after.described_at == before.described_at


# --- the editors' list ---------------------------------------------------------


@pytest.mark.asyncio
async def test_layers_route_needs_write(
    client: AsyncClient,
    db_session: AsyncSession,
    fixture_create_user: UUID,
    fixture_get_home_folder: dict[str, Any],
    roles: dict[str, UUID],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    folder = fixture_get_home_folder
    cid, host, layers = await _browser_world(client, db_session, folder)
    trashed = await _add_layer(client, folder, cid, name="c", host=host)
    await db_session.execute(
        text(f"UPDATE {S}.layer SET deleted_at = now() WHERE id = :id"),
        {"id": UUID(trashed)},
    )
    _, _, other_layers = await _browser_world(client, db_session, folder)
    viewer, editor = await make_user(), await make_user()
    await _grant(db_session, cid, viewer.id, roles["connection-viewer"])
    await _grant(db_session, cid, editor.id, roles["connection-editor"])
    await db_session.commit()

    for refused in (
        await client.get(f"{URL}/{cid}/layers", headers=_as(viewer.id)),
        await client.post(f"{URL}/{cid}/apply", json={}, headers=_as(viewer.id)),
    ):
        assert refused.status_code == 403, refused.text
    stranger = await make_user()
    await db_session.commit()
    hidden = await client.get(f"{URL}/{cid}/layers", headers=_as(stranger.id))
    assert hidden.status_code == 404, hidden.text

    for headers in (_as(editor.id), {}):
        r = await client.get(f"{URL}/{cid}/layers", headers=headers)
        assert r.status_code == 200, r.text
        items = {item["layer_id"]: item for item in r.json()}
        # Live layers of this connection only.
        assert set(items) == set(layers)
        assert not set(items) & {trashed, *other_layers}
        assert items[layers[0]] == {
            "layer_id": layers[0],
            "data_type": "wms",
            "resource": {"layers": ["a"], "styles": []},
            "state": "ok",
        }
        # What the service shows, never a layer's name or address.
        assert "Layer a" not in r.text and host not in r.text


@pytest.mark.asyncio
async def test_both_routes_pass_the_url_gate_with_auth_on(
    auth_on: Callable[..., dict[str, str]],
    client: AsyncClient,
    db_session: AsyncSession,
    roles: dict[str, UUID],
    make_org: Callable[[], Awaitable[Organization]],
    make_user: Callable[..., Awaitable[User]],
) -> None:
    """Called by the connection's owner through the real authorization,
    neither route answers 401: both are seeded as they are routed."""
    org = await make_org()
    member = await make_user(org.id)
    await db_session.execute(
        text(f"INSERT INTO {S}.user_role (user_id, role_id) VALUES (:u, :r)"),
        {"u": member.id, "r": roles["organization-editor"]},
    )
    space_id = await _personal_space(db_session, member)
    await db_session.commit()
    headers = auth_on(member.id)
    created = await client.post(
        URL,
        json={
            "name": "Geodata",
            "kind": "wms",
            "url": f"https://{_host()}/wms",
            "space_id": str(space_id),
            "delivery": "browser",
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]

    listed = await client.get(f"{URL}/{cid}/layers", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.json() == []
    applied = await client.post(
        f"{URL}/{cid}/apply", json={"url": f"https://{_host()}/wms"}, headers=headers
    )
    assert applied.status_code == 200, applied.text
