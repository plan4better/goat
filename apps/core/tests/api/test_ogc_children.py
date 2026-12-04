"""The services of an OGC services entry, made on first use, and an address
change applied per service (connectors phase 2 spec 7.2, D18).

A service (child connection, one per kind) is made by `connection_child` in
the same unit as the link of the first layer drawn from it: core's raster
route for `offer` wms or wmts, the `layer_import` job for wfs. An apply on
the entry carries the server's offers: each service still offered takes its
offer's address and phase 1's D18 for its layers, a service no longer
offered turns Not reachable with "No longer offered by the server" and its
layers "No longer offered by the service". Delivery lives on the entry: an
apply mirrors it onto every service, and a status report on a service reads
the entry's.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from core.core.config import settings
from core.crud.crud_connection import NO_LONGER_OFFERED_BY_THE_SERVER
from core.db.models.user import User
from core.endpoints.v2 import layer as layer_endpoints
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.api import test_ogc_entries as ogc_entries
from tests.api.test_ogc_entries import (
    _address,
    _create,
    _layer,
    _offers,
    _row,
    _service,
)
from tests.api.test_vector_tile_layers import stranger_home
from tests.authz import conftest as authz_fixtures
from tests.authz.conftest import insert_connection

# The fixtures of the OGC entries tests, made visible to pytest here.
home = ogc_entries.home
secrets_key = ogc_entries.secrets_key
authz_sql = authz_fixtures.authz_sql
roles = authz_fixtures.roles
make_user = authz_fixtures.make_user
make_org = authz_fixtures.make_org
auth_on = authz_fixtures.auth_on

API = settings.API_V2_STR
URL = f"{API}/connection"
RASTER = f"{API}/layer/raster"
S = settings.SCHEMA


def _host(address: str) -> str:
    return address.split("/")[2]


def _getmap(base: str, layers: str = "a") -> str:
    return (
        f"{base}?bbox={{bbox-epsg-3857}}&SERVICE=WMS&REQUEST=GetMap"
        f"&LAYERS={layers}&STYLES=&FORMAT=image/png&CRS=EPSG:3857"
    )


def _raster_body(
    home: dict[str, UUID], parent: UUID, url: str | None, **more: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "folder_id": str(home["folder"]),
        "name": "Luftbild",
        "type": "raster",
        "data_type": "wms",
        "connection_id": str(parent),
        "offer": "wms",
        "resource": {"layers": ["a"]},
        **more,
    }
    if url is not None:
        body["url"] = url
    return body


async def _children(db: AsyncSession, parent: UUID) -> list[Any]:
    return list(
        (
            await db.execute(
                text(
                    f"SELECT * FROM {S}.connection WHERE parent_id = :p ORDER BY kind"
                ),
                {"p": parent},
            )
        ).all()
    )


async def _layers_named(db: AsyncSession, name: str) -> int:
    return (
        await db.execute(
            text(f"SELECT count(*) FROM {S}.layer WHERE name = :n"), {"n": name}
        )
    ).scalar_one()


async def _link(db: AsyncSession, layer_id: Any) -> Any:
    return (
        await db.execute(
            text(f"SELECT * FROM {S}.connection_layer WHERE layer_id = :l"),
            {"l": UUID(str(layer_id))},
        )
    ).one()


async def _wms_layer(
    client: AsyncClient, home: dict[str, UUID], parent: UUID, address: str
) -> str:
    response = await client.post(
        RASTER, json=_raster_body(home, parent, _getmap(address))
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


# --- children on first use ------------------------------------------------------


@pytest.mark.asyncio
async def test_first_wms_layer_makes_child(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """The first WMS layer of the entry makes its WMS service, at the offer's
    address; the layer is drawn from the service. A second one reuses it."""
    address = _address()
    parent = await _create(client, home["space"], address)
    assert await _children(db_session, parent) == []

    first = await client.post(RASTER, json=_raster_body(home, parent, _getmap(address)))
    assert first.status_code == 201, first.text
    children = await _children(db_session, parent)
    assert [(c.kind, c.url, c.delivery) for c in children] == [
        ("wms", address, "browser")
    ]
    child = children[0].id
    assert (await _link(db_session, first.json()["id"])).connection_id == child
    read = first.json()
    assert read["connection_id"] == str(child)
    assert read["connection"]["kind"] == "wms"
    assert read["connection"]["name"] == "Geoportal"
    assert read["connection_state"] == "ok"
    assert read["url"] == _getmap(address)

    second = await client.post(
        RASTER, json=_raster_body(home, parent, _getmap(address, "b"))
    )
    assert second.status_code == 201, second.text
    assert [c.id for c in await _children(db_session, parent)] == [child]
    assert (await _link(db_session, second.json()["id"])).connection_id == child
    # Adding layers is using the entry (Recent lists entries).
    used = (
        await db_session.execute(
            text(
                f"SELECT count(*) FROM {S}.connection_user "
                "WHERE connection_id = :c AND last_used_at IS NOT NULL"
            ),
            {"c": parent},
        )
    ).scalar_one()
    assert used == 1


@pytest.mark.asyncio
async def test_server_delivered_entry_makes_a_server_child(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A signed-in entry is server delivered: its service is too, and the
    layer keeps no address of its own."""
    address = _address()
    parent = await _create(
        client,
        home["space"],
        address,
        auth_kind="basic",
        secret={"username": "goat", "password": "pw"},
    )
    response = await client.post(RASTER, json=_raster_body(home, parent, None))
    assert response.status_code == 201, response.text
    assert response.json()["url"] is None
    [child] = await _children(db_session, parent)
    assert (child.kind, child.delivery, child.secret_encrypted) == (
        "wms",
        "server",
        None,
    )


@pytest.mark.parametrize(
    ("change", "code"),
    [
        pytest.param({"offer": None}, 400, id="entry without offer"),
        pytest.param({"offer": "wmts", "data_type": "wmts"}, 400, id="not offered"),
        pytest.param({"data_type": "wmts"}, 400, id="data type not the offer"),
        pytest.param({"offer": "wfs"}, 422, id="wfs is no raster offer"),
    ],
)
@pytest.mark.asyncio
async def test_offer_refusals(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    change: dict[str, Any],
    code: int,
) -> None:
    """Refused before anything is written: no layer, no service."""
    address = _address()
    parent = await _create(client, home["space"], address)
    body = {**_raster_body(home, parent, _getmap(address)), **change}
    response = await client.post(RASTER, json=body)
    assert response.status_code == code, response.text
    assert await _children(db_session, parent) == []


@pytest.mark.asyncio
async def test_offer_needs_an_entry(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """`offer` names a service of an OGC services entry: with a standalone
    connection it is refused."""
    address = _address()
    created = await client.post(
        URL,
        json={
            "name": "WMS",
            "kind": "wms",
            "url": address,
            "space_id": str(home["space"]),
            "delivery": "browser",
        },
    )
    assert created.status_code == 201, created.text
    response = await client.post(
        RASTER, json=_raster_body(home, UUID(created.json()["id"]), _getmap(address))
    )
    assert response.status_code == 400, response.text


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
    address = _address()
    parent = await insert_connection(
        db_session,
        home["space"],
        home["folder"],
        home["user"],
        kind="ogc",
        url=address,
        config={"offers": _offers(address)},
    )
    await db_session.commit()
    stranger = await stranger_home(db_session, roles, make_org, make_user)
    name = f"stranger-{uuid4().hex[:8]}"
    body = {**_raster_body(stranger, parent, _getmap(address)), "name": name}
    refused = await client.post(RASTER, json=body, headers=auth_on(stranger["user"]))
    assert refused.status_code == 404, refused.text
    assert await _layers_named(db_session, name) == 0
    assert await _children(db_session, parent) == []


@pytest.mark.asyncio
async def test_a_link_that_fails_leaves_no_service(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The service and the layer's link are one transaction: when the link
    cannot be written, the layer is deleted again and no service is left."""
    address = _address()
    parent = await _create(client, home["space"], address)

    async def refused(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the link cannot be written")

    monkeypatch.setattr(layer_endpoints, "write_connection_layer", refused)
    name = f"unlinked-{uuid4().hex[:8]}"
    body = {**_raster_body(home, parent, _getmap(address)), "name": name}
    response = await client.post(RASTER, json=body)
    assert response.status_code == 500, response.text
    assert response.json()["detail"] == (
        "The layer could not be linked to its connection"
    )
    assert await _layers_named(db_session, name) == 0
    assert await _children(db_session, parent) == []


# --- an address change, per service -----------------------------------------------


@pytest.mark.asyncio
async def test_address_change_per_child(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Offers holding only the WMS: the WMS service takes its new address and
    its layer the new template; the WFS service turns Not reachable, its copy
    No longer offered. Offering the WFS again brings both back."""
    address = _address()
    parent = await _create(client, home["space"], address)
    wms_layer = await _wms_layer(client, home, parent, address)
    wfs = await _service(db_session, parent, "wfs", address)
    copy = await _layer(db_session, home, wfs)
    wms = next(c.id for c in await _children(db_session, parent) if c.kind == "wms")

    listed = await client.get(f"{URL}/{parent}/layers")
    assert listed.status_code == 200, listed.text
    assert {row["layer_id"] for row in listed.json()} == {wms_layer, str(copy)}

    moved = f"https://{_host(address)}/geoserver/wms"
    only_wms = [{"kind": "wms", "url": moved, "version": "1.3.0", "count": 3}]
    applied = await client.post(
        f"{URL}/{parent}/apply",
        json={
            "config": {"offers": only_wms},
            "layers": [{"layer_id": wms_layer, "offered": True, "url": _getmap(moved)}],
        },
    )
    assert applied.status_code == 200, applied.text
    assert (applied.json()["updated"], applied.json()["no_longer_offered"]) == (1, 1)

    gone = await _row(db_session, wfs)
    assert (gone.status, gone.status_detail) == (
        "failed",
        "No longer offered by the server",
    )
    assert NO_LONGER_OFFERED_BY_THE_SERVER == "No longer offered by the server"
    assert gone.failing_since is not None
    assert gone.url == address
    copy_read = (await client.get(f"{API}/layer/{copy}")).json()
    assert copy_read["connection_state"] == "no_longer_offered"
    assert (await _link(db_session, copy)).state == "no_longer_offered"

    kept = await _row(db_session, wms)
    assert (kept.url, kept.status, kept.status_detail) == (moved, "unknown", None)
    layer_read = (await client.get(f"{API}/layer/{wms_layer}")).json()
    assert layer_read["url"] == _getmap(moved)
    assert layer_read["connection_state"] == "ok"
    # The entry shows the worst of its services.
    assert (await client.get(f"{URL}/{parent}")).json()["status"] == "failed"

    back = await client.post(
        f"{URL}/{parent}/apply",
        json={
            "config": {"offers": [*only_wms, *_offers(address)[1:]]},
            "layers": [{"layer_id": wms_layer, "offered": True, "url": _getmap(moved)}],
        },
    )
    assert back.status_code == 200, back.text
    again = await _row(db_session, wfs)
    assert (again.status, again.status_detail, again.failing_since) == (
        "unknown",
        None,
        None,
    )
    assert (await _link(db_session, copy)).state == "ok"


@pytest.mark.asyncio
async def test_layers_of_a_service_no_longer_offered(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """The offers decide which services stay: a layer of a service no longer
    offered may be sent only as not offered; every layer of a service still
    offered must be sent."""
    address = _address()
    parent = await _create(client, home["space"], address)
    wms_layer = await _wms_layer(client, home, parent, address)
    wfs_only = {"offers": _offers(address)[1:]}

    as_offered = await client.post(
        f"{URL}/{parent}/apply",
        json={
            "config": wfs_only,
            "layers": [
                {"layer_id": wms_layer, "offered": True, "url": _getmap(address)}
            ],
        },
    )
    assert as_offered.status_code == 400, as_offered.text

    missing = await client.post(
        f"{URL}/{parent}/apply", json={"config": {"offers": _offers(address)}}
    )
    assert missing.status_code == 400, missing.text

    as_gone = await client.post(
        f"{URL}/{parent}/apply",
        json={
            "config": wfs_only,
            "layers": [{"layer_id": wms_layer, "offered": False}],
        },
    )
    assert as_gone.status_code == 200, as_gone.text
    left_out = await client.post(f"{URL}/{parent}/apply", json={"config": wfs_only})
    assert left_out.status_code == 200, left_out.text
    assert (await _link(db_session, wms_layer)).state == "no_longer_offered"
    read = (await client.get(f"{API}/layer/{wms_layer}")).json()
    assert read["connection_state"] == "no_longer_offered"
    # It keeps the address it had.
    assert read["url"] == _getmap(address)


@pytest.mark.asyncio
async def test_host_change_needs_signin(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A new host takes the sign-in typed again (phase 1 rule), offers and
    all; typed again, the services follow."""
    address = _address()
    parent = await _create(
        client,
        home["space"],
        address,
        auth_kind="basic",
        secret={"username": "goat", "password": "pw"},
    )
    await client.post(RASTER, json=_raster_body(home, parent, None))
    moved = _address()
    refused = await client.post(
        f"{URL}/{parent}/apply",
        json={"url": moved, "config": {"offers": _offers(moved)}},
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "Enter the sign-in again for a new host"
    assert (await _row(db_session, parent)).url == address

    typed = await client.post(
        f"{URL}/{parent}/apply",
        json={
            "url": moved,
            "config": {"offers": _offers(moved)},
            "secret": {"username": "goat", "password": "pw"},
        },
    )
    assert typed.status_code == 200, typed.text
    [child] = await _children(db_session, parent)
    assert child.url == moved


@pytest.mark.asyncio
async def test_an_entry_without_offers_keeps_its_services(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """An entry that holds no offers (none were ever stored): an apply keeps
    every service at its address, and a new host asks for the offers."""
    address = _address()
    parent = await insert_connection(
        db_session, home["space"], home["folder"], home["user"], kind="ogc", url=address
    )
    await db_session.commit()
    wfs = await _service(db_session, parent, "wfs", address)
    copy = await _layer(db_session, home, wfs)

    applied = await client.post(
        f"{URL}/{parent}/apply",
        json={
            "auth_kind": "basic",
            "secret": {"username": "goat", "password": "pw"},
        },
    )
    assert applied.status_code == 200, applied.text
    kept = await _row(db_session, wfs)
    assert (kept.url, kept.status, kept.status_detail) == (address, "unknown", None)
    assert (await _link(db_session, copy)).state == "ok"

    moved = await client.post(
        f"{URL}/{parent}/apply",
        json={"url": _address(), "secret": {"username": "goat", "password": "pw"}},
    )
    assert moved.status_code == 400, moved.text
    assert (await _row(db_session, parent)).url == address


# --- offers on apply (R-T29-2) -----------------------------------------------------


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(None, id="config absent"),
        pytest.param({}, id="offers absent"),
        pytest.param({"offers": None}, id="offers null"),
    ],
)
@pytest.mark.asyncio
async def test_offers_left_out_are_kept(
    client: AsyncClient,
    db_session: AsyncSession,
    home: dict[str, UUID],
    config: dict[str, Any] | None,
) -> None:
    address = _address()
    parent = await _create(client, home["space"], address)
    body: dict[str, Any] = {"name": "Renamed"}
    if config is not None:
        body["config"] = config
    applied = await client.post(f"{URL}/{parent}/apply", json=body)
    assert applied.status_code == 200, applied.text
    stored = (await _row(db_session, parent)).config["offers"]
    assert [offer["kind"] for offer in stored] == ["wms", "wfs"]


@pytest.mark.asyncio
async def test_empty_offers_refused(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    address = _address()
    parent = await _create(client, home["space"], address)
    refused = await client.post(
        f"{URL}/{parent}/apply", json={"config": {"offers": []}}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == (
        "An OGC services entry needs the services the server offers"
    )
    assert len((await _row(db_session, parent)).config["offers"]) == 2


# --- delivery lives on the entry (R-T29-1) ----------------------------------------


@pytest.mark.asyncio
async def test_delivery_mirrors_onto_the_services(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A switch to server delivery on the entry: every service follows, and
    their raster layers lose their own address."""
    address = _address()
    parent = await _create(client, home["space"], address)
    wms_layer = await _wms_layer(client, home, parent, address)
    wfs = await _service(db_session, parent, "wfs", address)

    applied = await client.post(f"{URL}/{parent}/apply", json={"delivery": "server"})
    assert applied.status_code == 200, applied.text
    assert {c.kind: c.delivery for c in await _children(db_session, parent)} == {
        "wfs": "server",
        "wms": "server",
    }
    assert (await _row(db_session, wfs)).delivery == "server"
    read = (await client.get(f"{API}/layer/{wms_layer}")).json()
    assert read.get("url") is None
    assert read["connection"]["delivery"] == "server"


@pytest.mark.asyncio
async def test_status_report_reads_the_entrys_delivery(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Whether the browser may report a service's status is the entry's
    delivery, whatever the service's own column says."""
    address = _address()
    parent = await _create(client, home["space"], address)
    wms = await _service(db_session, parent, "wms", address)

    await db_session.execute(
        text(f"UPDATE {S}.connection SET delivery = 'server' WHERE id = :c"),
        {"c": wms},
    )
    await db_session.commit()
    accepted = await client.post(f"{URL}/{wms}/status", json={"status": "ok"})
    assert accepted.status_code == 204, accepted.text

    await db_session.execute(
        text(
            f"UPDATE {S}.connection SET delivery = CASE WHEN id = :p THEN 'server' "
            "ELSE 'browser' END WHERE id IN (:p, :c)"
        ),
        {"p": parent, "c": wms},
    )
    await db_session.commit()
    refused = await client.post(f"{URL}/{wms}/status", json={"status": "failed"})
    assert refused.status_code == 409, refused.text
    assert (await _row(db_session, wms)).status == "ok"


@pytest.mark.asyncio
async def test_a_status_report_never_clears_no_longer_offered(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """Only an apply on the entry sets or clears "No longer offered by the
    server": no report changes a service that holds it, a failure with
    another detail then an "ok" included. An ordinary failure still turns
    ok."""
    address = _address()
    parent = await _create(client, home["space"], address)
    wms = await _service(db_session, parent, "wms", address)
    wfs = await _service(db_session, parent, "wfs", address)
    dropped = await client.post(
        f"{URL}/{parent}/apply", json={"config": {"offers": _offers(address)[1:]}}
    )
    assert dropped.status_code == 200, dropped.text
    before = await _row(db_session, wms)

    for report in ({"status": "failed", "detail": "HTTP 404"}, {"status": "ok"}):
        answered = await client.post(f"{URL}/{wms}/status", json=report)
        assert answered.status_code == 204, answered.text
        row = await _row(db_session, wms)
        assert (row.status, row.status_detail) == (
            "failed",
            NO_LONGER_OFFERED_BY_THE_SERVER,
        )
        assert (row.failing_since, row.checked_at) == (
            before.failing_since,
            before.checked_at,
        )

    failed = await client.post(f"{URL}/{wfs}/status", json={"status": "failed"})
    assert failed.status_code == 204, failed.text
    assert (await _row(db_session, wfs)).status == "failed"
    ok = await client.post(f"{URL}/{wfs}/status", json={"status": "ok"})
    assert ok.status_code == 204, ok.text
    row = await _row(db_session, wfs)
    assert (row.status, row.status_detail, row.failing_since) == ("ok", None, None)


@pytest.mark.asyncio
async def test_a_report_cannot_forge_no_longer_offered(
    client: AsyncClient, db_session: AsyncSession, home: dict[str, UUID]
) -> None:
    """A failure reported with the contract text as its detail is stored
    without a detail, so it neither shows nor blocks the next "ok"."""
    created = await client.post(
        URL,
        json={
            "name": "WMS",
            "kind": "wms",
            "url": _address(),
            "space_id": str(home["space"]),
            "delivery": "browser",
        },
    )
    assert created.status_code == 201, created.text
    connection = UUID(created.json()["id"])

    forged = await client.post(
        f"{URL}/{connection}/status",
        json={"status": "failed", "detail": NO_LONGER_OFFERED_BY_THE_SERVER},
    )
    assert forged.status_code == 204, forged.text
    row = await _row(db_session, connection)
    assert (row.status, row.status_detail) == ("failed", None)

    ok = await client.post(f"{URL}/{connection}/status", json={"status": "ok"})
    assert ok.status_code == 204, ok.text
    assert (await _row(db_session, connection)).status == "ok"
