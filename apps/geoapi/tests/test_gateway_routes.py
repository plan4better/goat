"""geoapi's layer access route and the tile and legend proxies of server
delivered connection layers, and the preview of a connection's layers.

The connection store, the description cache and the two access predicates
are fakes; upstream services answer through an ``httpx.MockTransport``
behind the gateway's real client, except in the private host test, which
runs the app's lifespan with the real pinned transport on fake sockets.
"""

import asyncio
import base64
import socket
import struct
import threading
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qsl, quote, urlsplit
from uuid import UUID

import httpcore
import httpx
import numpy as np
import pytest
import rasterio
from fastapi import FastAPI, HTTPException, Request
from goatlib.connections.address import one_subdomain
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient, UpstreamError, UpstreamResponse
from goatlib.connections.inspect import Described, for_storage, inspect_step
from goatlib.connections.limits import URL_MAX_CHARS
from goatlib.connections.model import (
    FetchedDocument,
    LayerStyle,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import capabilities_request_url
from goatlib.connections.resources import LayerResource, parse_resource
from goatlib.secrets import parse_keys
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from pydantic import SecretStr
from rasterio.shutil import copy as rio_copy
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds

from geoapi import main
from geoapi.config import settings
from geoapi.deps import authz
from geoapi.deps.auth import get_optional_user_id, get_user_id
from geoapi.main import app
from geoapi.middleware import credit_metering
from geoapi.routers import gateway
from geoapi.services import gateway_state
from geoapi.services.connection_store import (
    ConnectionRecord,
    LayerConnection,
    StoredDescription,
)
from geoapi.services.gateway_signing import preview_subject, sign, signing_keys
from geoapi.services.gateway_templates import tile_bbox_3857

LAYER = "8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f6"
OTHER_LAYER = "8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f7"
CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")
OTHER_CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a02")
ORG = UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b10")
OTHER_ORG = UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b11")
MEMBER = UUID("11111111-1111-1111-1111-111111111111")
# Same organization, no read on the layer.
COLLEAGUE = UUID("22222222-2222-2222-2222-222222222222")
# Another organization, read on the layer.
OUTSIDER = UUID("33333333-3333-3333-3333-333333333333")
SECRETS_KEY = base64.urlsafe_b64encode(b"0" * 32).decode()
EPOCH = 1_800_000_000
PNG = b"\x89PNG\r\n\x1a\n-tile"

WMS_ADDRESS = "https://geo.example.org/geobasis/wms_nw_dop"
WMS_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Orthophotos</Title></Service>
  <Capability>
    <Request>
      <GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="https://geo.example.org/geobasis/wms_nw_dop?"/></Get></HTTP></DCPType></GetMap>
    </Request>
    <Layer>
      <Title>Orthophotos NRW</Title>
      <CRS>EPSG:3857</CRS>
      <EX_GeographicBoundingBox><westBoundLongitude>5.8</westBoundLongitude><eastBoundLongitude>9.5</eastBoundLongitude><southBoundLatitude>50.3</southBoundLatitude><northBoundLatitude>52.6</northBoundLatitude></EX_GeographicBoundingBox>
      <Layer>
        <Name>nw_dop_rgb</Name>
        <Title>DOP colour</Title>
        <Style><Name>default</Name><Title>Default</Title><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/legend/day.png"/></LegendURL></Style>
        <Style><Name>night</Name><Title>Night</Title><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/legend/night.png"/></LegendURL></Style>
      </Layer>
      <Layer><Name>nw_dop_cir</Name><Title>DOP colour infrared</Title></Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
"""

WMTS_ADDRESS = "https://geo.example.org/wmts"


def _matrices(prefix: str) -> str:
    scale = 559082264.0287178
    return "".join(
        f"<TileMatrix><ows:Identifier>{prefix}{z}</ows:Identifier>"
        f"<ScaleDenominator>{scale / 2**z!r}</ScaleDenominator>"
        "<TopLeftCorner>-20037508.3428 20037508.3428</TopLeftCorner>"
        "<TileWidth>256</TileWidth><TileHeight>256</TileHeight>"
        f"<MatrixWidth>{2**z}</MatrixWidth><MatrixHeight>{2**z}</MatrixHeight>"
        "</TileMatrix>"
        for z in range(4)
    )


# Two drawable sets: the first plain, the second with GeoWebCache's prefix.
WMTS_CAPS = f"""<?xml version="1.0" encoding="UTF-8"?>
<Capabilities version="1.0.0" xmlns="http://www.opengis.net/wmts/1.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
  <ows:ServiceIdentification><ows:Title>Tiles</ows:Title></ows:ServiceIdentification>
  <Contents>
    <Layer>
      <ows:Title>Colour</ows:Title>
      <ows:Identifier>colour</ows:Identifier>
      <Style isDefault="true"><ows:Identifier>default</ows:Identifier></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>GoogleMapsCompatible</TileMatrixSet></TileMatrixSetLink>
      <TileMatrixSetLink><TileMatrixSet>EPSG:900913</TileMatrixSet></TileMatrixSetLink>
      <ResourceURL format="image/png" resourceType="tile" template="https://geo.example.org/wmts/colour/{{Style}}/{{TileMatrixSet}}/{{TileMatrix}}/{{TileRow}}/{{TileCol}}.png"/>
    </Layer>
    <TileMatrixSet>
      <ows:Identifier>GoogleMapsCompatible</ows:Identifier>
      <ows:SupportedCRS>urn:ogc:def:crs:EPSG::3857</ows:SupportedCRS>
      {_matrices("")}
    </TileMatrixSet>
    <TileMatrixSet>
      <ows:Identifier>EPSG:900913</ows:Identifier>
      <ows:SupportedCRS>urn:ogc:def:crs:EPSG::900913</ows:SupportedCRS>
      {_matrices("EPSG:900913:")}
    </TileMatrixSet>
  </Contents>
</Capabilities>
""".encode()

XYZ_A = "https://a.example.org/tiles/{z}/{x}/{y}.png"
XYZ_B = "https://b.example.org/tiles/{z}/{x}/{y}.png"


def _describe(address: str, kind: str, body: bytes | None = None) -> ServiceDescription:
    """What the engine reads from the fixtures above (or ``body``) for the
    address; a WFS capabilities request answers 404."""
    documents: dict[str, FetchedDocument] = {}
    if body is None:
        body = WMTS_CAPS if kind == "wmts" else WMS_CAPS
    for _ in range(4):
        step = inspect_step(address, kind=kind, documents=documents)  # type: ignore[arg-type]
        if isinstance(step, Described):
            return step.description
        for url in step.urls:
            if "SERVICE=WFS" in url.upper():
                documents[url] = FetchedDocument(url=url, status=404)
            else:
                documents[url] = FetchedDocument(url=url, status=200, body=body)
    raise AssertionError("the engine kept asking")


def _record(
    *,
    url: str = WMS_ADDRESS,
    kind: str = "wms",
    delivery: str = "server",
    allow_public: bool = False,
    version: int = 1,
    deleted: bool = False,
    organization_id: UUID | None = ORG,
    auth: UpstreamAuth | None = None,
) -> ConnectionRecord:
    host = urlsplit(one_subdomain(url)).hostname or ""
    return ConnectionRecord(
        id=CONN,
        kind=kind,
        url=url,
        delivery=delivery,
        allow_public=allow_public,
        status="ok",
        organization_id=organization_id,
        deleted=deleted,
        auth=auth or UpstreamAuth(kind="none", host=host),
        config={},
        version=version,
    )


def _layer(
    record: ConnectionRecord,
    resource: dict[str, Any] | None = None,
    *,
    layer_id: str = LAYER,
    deleted: bool = False,
) -> LayerConnection:
    if resource is None:
        resource = {"layers": ["nw_dop_rgb"]} if record.kind == "wms" else {}
    parsed: LayerResource = parse_resource(record.kind, resource)
    return LayerConnection(
        layer_id=layer_id,
        deleted=deleted,
        connection=record,
        resource=parsed,
        state="ok",
    )


class FakeStore:
    """The connection store: the layer and connection rows as the database
    holds them, the copies this pod cached, and the access predicates'
    answers."""

    def __init__(self) -> None:
        self.rows: dict[str, LayerConnection] = {}
        self.cached: dict[str, LayerConnection | None] = {}
        self.layer = AsyncMock(side_effect=self._layer)
        self.connections: dict[UUID, ConnectionRecord] = {}
        self.cached_connections: dict[UUID, ConnectionRecord | None] = {}
        self.connection = AsyncMock(side_effect=self._connection)
        # (connection, user) pairs whose read customer.can allows.
        self.connection_readers: set[tuple[UUID, UUID]] = {(CONN, MEMBER)}
        self.can = AsyncMock(side_effect=self._can)
        self.store_description = AsyncMock(return_value=True)
        self.report = AsyncMock()
        self.record_layer_state = AsyncMock()
        self.organizations: dict[UUID, UUID] = {
            MEMBER: ORG,
            COLLEAGUE: ORG,
            OUTSIDER: OTHER_ORG,
        }
        self.user_organization = AsyncMock(side_effect=self.organizations.get)
        # (layer id, user) pairs whose read, or write, customer.can allows.
        self.readers: set[tuple[str, UUID]] = {(LAYER, MEMBER), (LAYER, OUTSIDER)}
        self.writers: set[tuple[str, UUID]] = set()
        self.published: set[str] = set()
        self.can_layer = AsyncMock(side_effect=self._can_layer)
        self.in_published_project = AsyncMock(side_effect=self.published.__contains__)
        self.extents: dict[str, tuple[float, float, float, float]] = {}
        self.layer_has_extent = AsyncMock(side_effect=self.extents.__contains__)
        self.store_layer_extent = AsyncMock(side_effect=self._store_layer_extent)
        self.stored: dict[UUID, StoredDescription] = {}
        self.stored_description = AsyncMock(side_effect=self.stored.get)

    async def _can_layer(
        self, layer_id: str, user_id: UUID | None, action: str
    ) -> bool:
        if user_id is None:
            return False
        if action == "write":
            return (layer_id, user_id) in self.writers
        return (layer_id, user_id) in self.readers | self.writers

    async def _store_layer_extent(
        self, layer_id: str, bbox: tuple[float, float, float, float]
    ) -> bool:
        if layer_id in self.extents:
            return False
        self.extents[layer_id] = bbox
        return True

    async def _layer(
        self, layer_id: str, *, fresh: bool = False
    ) -> LayerConnection | None:
        if not fresh and layer_id in self.cached:
            return self.cached[layer_id]
        row = self.rows.get(layer_id)
        self.cached[layer_id] = row
        return row

    async def _connection(
        self, connection_id: UUID, *, fresh: bool = False
    ) -> ConnectionRecord | None:
        if not fresh and connection_id in self.cached_connections:
            return self.cached_connections[connection_id]
        row = self.connections.get(connection_id)
        self.cached_connections[connection_id] = row
        return row

    async def _can(
        self, connection_id: UUID, user_id: UUID | None, action: str
    ) -> bool:
        return (
            action == "read"
            and user_id is not None
            and (connection_id, user_id) in self.connection_readers
        )

    def add(self, layer: LayerConnection) -> LayerConnection:
        self.rows[layer.layer_id] = layer
        self.cached.pop(layer.layer_id, None)
        self.add_connection(layer.connection)
        return layer

    def add_connection(self, connection: ConnectionRecord) -> ConnectionRecord:
        self.connections[connection.id] = connection
        self.cached_connections.pop(connection.id, None)
        return connection


class FakeCache:
    """Descriptions per connection and version, or the error a read gives."""

    def __init__(self) -> None:
        self.descriptions: dict[tuple[UUID, int], ServiceDescription] = {}
        self.error: Exception | None = None
        self.calls: list[tuple[UUID, int]] = []

    async def get(self, connection: ConnectionRecord) -> ServiceDescription:
        self.calls.append((connection.id, connection.version))
        if self.error is not None:
            raise self.error
        return self.descriptions[(connection.id, connection.version)]

    def describe(self, record: ConnectionRecord, body: bytes | None = None) -> None:
        self.descriptions[(record.id, record.version)] = _describe(
            record.url, record.kind, body
        )


class Upstream:
    """Answers a PNG, or what ``answer`` says; every request recorded."""

    def __init__(self) -> None:
        self.answer: Callable[[httpx.Request], httpx.Response] | None = None
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.answer is not None:
            return self.answer(request)
        return httpx.Response(200, headers={"Content-Type": "image/png"}, content=PNG)

    def params(self, n: int = -1) -> dict[str, str]:
        url = self.requests[n].url
        return {k.upper(): v for k, v in parse_qsl(urlsplit(str(url)).query)}


async def _optional_user_from_header(request: Request) -> UUID | None:
    value = request.headers.get("X-Test-User")
    return UUID(value) if value else None


async def _user_from_header(request: Request) -> UUID:
    value = request.headers.get("X-Test-User")
    if not value:
        raise HTTPException(401, "Not signed in")
    return UUID(value)


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStore]:
    fake = FakeStore()
    monkeypatch.setattr(gateway, "connection_store", fake)
    gateway._fetching.clear()
    gateway._boxless.clear()
    gateway._preview_requests.clear()
    yield fake
    gateway._fetching.clear()
    gateway._boxless.clear()
    gateway._preview_requests.clear()


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    fake = FakeCache()
    monkeypatch.setattr(gateway_state, "description_cache", fake)
    return fake


@pytest.fixture
async def upstream_client(
    upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[UpstreamClient]:
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", client)
    yield client
    await client.aclose()


@pytest.fixture
async def client(
    upstream_client: UpstreamClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(SECRETS_KEY))
    monkeypatch.setattr(gateway, "_epoch", lambda: EPOCH)
    app.dependency_overrides[get_optional_user_id] = _optional_user_from_header
    app.dependency_overrides[get_user_id] = _user_from_header
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_optional_user_id, None)
    app.dependency_overrides.pop(get_user_id, None)


def _keys() -> list[bytes]:
    return signing_keys(parse_keys(SECRETS_KEY))


def _signed(
    route: str = "layer-tile",
    *,
    layer_id: str = LAYER,
    version: int = 1,
    style: str = "",
    exp: int = EPOCH + 900,
    subject: str | None = None,
) -> dict[str, str]:
    """The query of a URL the access route would hand out."""
    subject = subject if subject is not None else f"{layer_id}|{version}|{style}"
    query = {
        "v": str(version),
        "exp": str(exp),
        "sig": sign(_keys()[0], route, subject, exp),  # type: ignore[arg-type]
    }
    if style:
        query["style"] = style
    return query


async def _tile(
    client: httpx.AsyncClient,
    z: int = 3,
    x: int = 2,
    y: int = 5,
    *,
    layer_id: str = LAYER,
    query: dict[str, str] | None = None,
) -> httpx.Response:
    return await client.get(
        f"/layers/{layer_id}/proxy/tiles/{z}/{x}/{y}",
        params=query if query is not None else _signed(layer_id=layer_id),
    )


async def _access(
    client: httpx.AsyncClient,
    user: UUID | None = MEMBER,
    *,
    layer_id: str = LAYER,
    style: str | None = None,
) -> httpx.Response:
    headers = {"X-Test-User": str(user)} if user else {}
    params = {"style": style} if style is not None else {}
    return await client.get(
        f"/layers/{layer_id}/access", params=params, headers=headers
    )


async def _follow(client: httpx.AsyncClient, path: str) -> httpx.Response:
    """GETs a path the access route answered, z/x/y filled with 3/2/5."""
    filled = path.replace("{z}", "3").replace("{x}", "2").replace("{y}", "5")
    return await client.get(filled)


def _server_wms(store: FakeStore, cache: FakeCache, **record: Any) -> LayerConnection:
    connection = _record(**record)
    cache.describe(connection)
    return store.add(_layer(connection))


# --- signatures -----------------------------------------------------------------


async def test_tile_bad_signature_no_db(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream
) -> None:
    query = _signed()
    query["sig"] = "A" * 43
    r = await _tile(client, query=query)
    assert r.status_code == 403
    store.layer.assert_not_awaited()
    assert upstream.requests == []
    # Missing or malformed parts of the query are a refused signature too.
    for broken in ({}, {**_signed(), "v": "x"}, {**_signed(), "exp": ""}):
        r = await _tile(client, query=broken)
        assert r.status_code == 403
    r = await _tile(client, layer_id="not-a-layer")
    assert r.status_code == 403
    store.layer.assert_not_awaited()


async def test_tile_signature_of_other_layer(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    _server_wms(store, cache)
    r = await _tile(client, layer_id=LAYER, query=_signed(layer_id=OTHER_LAYER))
    assert r.status_code == 403
    store.layer.assert_not_awaited()


async def test_preview_signature_on_layer_route(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    _server_wms(store, cache)
    for route in ("connection-preview", "connection-legend", "layer-legend"):
        r = await _tile(client, query=_signed(route))
        assert r.status_code == 403, route
    # A tile signature does not open the legend route either.
    r = await client.get(f"/layers/{LAYER}/proxy/legend/0", params=_signed())
    assert r.status_code == 403
    store.layer.assert_not_awaited()


async def test_forged_version(client: httpx.AsyncClient, store: FakeStore) -> None:
    query = _signed(version=1)
    query["v"] = "2"
    r = await _tile(client, query=query)
    assert r.status_code == 403
    store.layer.assert_not_awaited()


async def test_forged_style(client: httpx.AsyncClient, store: FakeStore) -> None:
    query = _signed(style="")
    query["style"] = "night"
    assert (await _tile(client, query=query)).status_code == 403
    query = _signed(style="night")
    query.pop("style")
    assert (await _tile(client, query=query)).status_code == 403
    store.layer.assert_not_awaited()


async def test_expired_signature(client: httpx.AsyncClient, store: FakeStore) -> None:
    r = await _tile(client, query=_signed(exp=EPOCH))
    assert r.status_code == 403
    store.layer.assert_not_awaited()


# --- access ------------------------------------------------------------------------


async def test_access_answers_signed_paths(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_wms(store, cache)
    r = await _access(client)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["expires_at"] == EPOCH + 900
    tiles = urlsplit(body["tiles"])
    assert tiles.path == f"/layers/{LAYER}/proxy/tiles/{{z}}/{{x}}/{{y}}"
    query = dict(parse_qsl(tiles.query))
    assert query == _signed()
    assert "style" not in query
    assert [urlsplit(path).path for path in body["legends"]] == [
        f"/layers/{LAYER}/proxy/legend/0"
    ]
    assert dict(parse_qsl(urlsplit(body["legends"][0]).query)) == _signed(
        "layer-legend"
    )
    store.layer.assert_awaited_once_with(LAYER, fresh=True)
    store.record_layer_state.assert_awaited_once_with(LAYER, "ok")
    # No upstream URL and nothing of the address leaves.
    assert "geo.example.org" not in r.text
    assert upstream.requests == []

    # The paths serve the tile and the legend.
    r = await _follow(client, body["tiles"])
    assert r.status_code == 200
    assert r.content == PNG
    assert upstream.params()["STYLES"] == "default"
    assert upstream.params()["BBOX"] == ",".join(
        repr(v) for v in tile_bbox_3857(3, 2, 5)
    )
    r = await _follow(client, body["legends"][0])
    assert r.status_code == 200
    assert str(upstream.requests[-1].url) == "https://geo.example.org/legend/day.png"


def _limited_caps(service: str) -> bytes:
    """``WMS_CAPS`` with these elements in its ``Service``."""
    return WMS_CAPS.replace(
        b"<Title>Orthophotos</Title>", b"<Title>Orthophotos</Title>" + service.encode()
    )


def _image_size(upstream: Upstream) -> tuple[int, int]:
    """The WIDTH and HEIGHT of the last GetMap request sent upstream."""
    params = upstream.params()
    return int(params["WIDTH"]), int(params["HEIGHT"])


@pytest.mark.parametrize(
    ("service", "size"),
    [("", 512), ("<MaxWidth>256</MaxWidth><MaxHeight>256</MaxHeight>", 256)],
)
async def test_access_names_the_size_its_tiles_are_drawn_at(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    service: str,
    size: int,
) -> None:
    # The map draws each image at the size the access answer names; the tile
    # path must ask the service for images of that size, or the map draws
    # them at another scale than they were drawn at.
    connection = _record()
    cache.describe(connection, _limited_caps(service))
    store.add(_layer(connection))
    body = (await _access(client)).json()
    assert body["tile_size"] == size
    assert (await _follow(client, body["tiles"])).status_code == 200
    assert _image_size(upstream) == (size, size)
    # In a chosen style too.
    body = (await _access(client, style="night")).json()
    assert body["tile_size"] == size
    assert (await _follow(client, body["tiles"])).status_code == 200
    assert _image_size(upstream) == (size, size)


async def test_access_names_no_size_for_a_tile_service(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    # An XYZ or WMTS service decides its own tile size.
    xyz = _record(url=XYZ_A, kind="xyz")
    cache.describe(xyz)
    store.add(_layer(xyz))
    body = (await _access(client)).json()
    assert body["tile_size"] is None


async def test_access_with_style(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_wms(store, cache)
    r = await _access(client, style="night")
    assert r.status_code == 200
    body = r.json()
    for path in (body["tiles"], *body["legends"]):
        assert dict(parse_qsl(urlsplit(path).query))["style"] == "night"
    assert len(body["legends"]) == 1
    r = await _follow(client, body["tiles"])
    assert r.status_code == 200
    assert upstream.params()["STYLES"] == "night"
    r = await _follow(client, body["legends"][0])
    assert r.status_code == 200
    assert str(upstream.requests[-1].url) == "https://geo.example.org/legend/night.png"

    r = await _access(client, style="unknown")
    assert r.status_code == 400
    assert r.json() == {"detail": "unknown_style"}

    # A resource naming several service layers takes no style.
    connection = store.rows[LAYER].connection
    store.add(_layer(connection, {"layers": ["nw_dop_rgb", "nw_dop_cir"]}))
    r = await _access(client, style="night")
    assert r.status_code == 400
    assert r.json() == {"detail": "unknown_style"}
    # Neither does a kind without styles.
    xyz = _record(url=XYZ_A, kind="xyz")
    cache.describe(xyz)
    store.add(_layer(xyz))
    r = await _access(client, style="night")
    assert r.status_code == 400


async def test_style_of_a_vanished_layer_is_no_longer_offered(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    connection = _record()
    cache.describe(connection)
    store.add(_layer(connection, {"layers": ["gone"]}))
    r = await _access(client, style="night")
    assert r.status_code == 404
    assert r.json() == {"detail": "no_longer_offered"}


async def test_access_no_longer_offered(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    connection = _record()
    cache.describe(connection)
    store.add(_layer(connection, {"layers": ["gone"]}))
    r = await _access(client)
    assert r.status_code == 404
    assert r.json() == {"detail": "no_longer_offered"}
    store.record_layer_state.assert_awaited_once_with(LAYER, "no_longer_offered")


@pytest.mark.parametrize(
    "case", ["unknown", "layer_deleted", "connection_deleted", "browser", "wfs"]
)
async def test_access_not_found(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, case: str
) -> None:
    if case == "layer_deleted":
        _server_wms(store, cache)
        store.add(_layer(store.rows[LAYER].connection, deleted=True))
    elif case == "connection_deleted":
        _server_wms(store, cache, deleted=True)
    elif case == "browser":
        _server_wms(store, cache, delivery="browser")
    elif case == "wfs":
        connection = _record(kind="wfs")
        store.add(_layer(connection, {"type_name": "Flurstueck"}))
    r = await _access(client)
    assert r.status_code == 404
    store.record_layer_state.assert_not_awaited()
    assert cache.calls == []


@pytest.mark.parametrize(
    ("user", "allow_public", "published", "allowed"),
    [
        (MEMBER, False, False, True),
        (COLLEAGUE, False, False, False),
        (COLLEAGUE, False, True, False),
        (COLLEAGUE, True, False, False),
        (COLLEAGUE, True, True, True),
        (OUTSIDER, False, True, False),
        (OUTSIDER, True, True, True),
        (None, False, True, False),
        (None, True, False, False),
        (None, True, True, True),
    ],
)
async def test_access_rule(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    user: UUID | None,
    allow_public: bool,
    published: bool,
    allowed: bool,
) -> None:
    _server_wms(store, cache, allow_public=allow_public)
    if published:
        store.published.add(LAYER)
    r = await _access(client, user)
    if allowed:
        assert r.status_code == 200
    else:
        assert r.status_code == 403
        assert r.json() == {"detail": "not_shared_for_public_use"}
        assert cache.calls == []


async def test_access_without_organization_on_either_side(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    """A user without an organization and a connection without one are no
    match: None never equals None here."""
    _server_wms(store, cache, organization_id=None)
    store.organizations[MEMBER] = None  # type: ignore[assignment]
    r = await _access(client, MEMBER)
    assert r.status_code == 403


async def test_access_asks_core_rule_itself(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The access rule asks the store (customer.can for the layer, uncached)
    every time: neither the read authz verdict cache (here an allow) nor
    ENFORCE_READ_AUTHZ lets a reader of a published layer through without
    allow_public, and no published-project shortcut stands in for the
    organization rule."""
    monkeypatch.setattr(settings, "ENFORCE_READ_AUTHZ", False)
    monkeypatch.setitem(
        authz._read_authz_cache, (LAYER, COLLEAGUE), (True, float("inf"))
    )
    _server_wms(store, cache, allow_public=False)
    store.published.add(LAYER)

    r = await _access(client, COLLEAGUE)
    assert r.status_code == 403
    store.can_layer.assert_awaited_once_with(LAYER, COLLEAGUE, "read")

    store.readers.add((LAYER, COLLEAGUE))
    assert (await _access(client, COLLEAGUE)).status_code == 200
    # Published with allow_public: drawn for anyone, the rule not asked.
    store.can_layer.reset_mock()
    _server_wms(store, cache, allow_public=True)
    assert (await _access(client, None)).status_code == 200
    store.in_published_project.assert_awaited_with(LAYER)
    store.can_layer.assert_not_awaited()


async def test_access_service_errors_are_neutral(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    _server_wms(store, cache)
    for error in (
        ServiceRefused("unreachable", detail="https://geo.example.org/?apikey=K1"),
        ServiceRefused("unreachable", upstream_status=503),
        RuntimeError("broken at https://geo.example.org/?apikey=K1"),
    ):
        cache.error = error
        r = await _access(client)
        assert r.status_code == 502
        assert r.json() == {"detail": "The service did not answer"}
        assert "retry-after" not in r.headers
    store.record_layer_state.assert_not_awaited()


async def test_access_without_signing_key(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_wms(store, cache)
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(""))
    r = await _access(client)
    assert r.status_code == 503


def test_signing_keys_derived_once_per_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The keys of one CONNECTION_SECRETS_KEY are derived once; a changed
    setting derives its own."""
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(SECRETS_KEY))
    first = gateway._keys()
    assert gateway._keys() is first
    assert first == signing_keys(parse_keys(SECRETS_KEY))

    other = base64.urlsafe_b64encode(b"1" * 32).decode()
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(other))
    changed = gateway._keys()
    assert changed is not first
    assert changed == signing_keys(parse_keys(other)) != first
    assert gateway._keys() is changed

    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(""))
    assert gateway._keys() == []


# --- proxies --------------------------------------------------------------------


async def test_tile_response(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_wms(store, cache)
    r = await _tile(client)
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "private, max-age=300"
    assert r.headers["x-content-type-options"] == "nosniff"
    store.layer.assert_awaited_once_with(LAYER)
    store.report.assert_awaited_once_with(CONN, outcome="ok", upstream_status=200)


async def test_tile_sends_the_sign_in(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    auth = UpstreamAuth(kind="api_key", host="geo.example.org", key="K1")
    _server_wms(store, cache, auth=auth)
    r = await _tile(client)
    assert r.status_code == 200
    assert upstream.params()["APIKEY"] == "K1"


async def test_newer_version_reloads_row(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    old = _record(url=XYZ_A, kind="xyz", version=1)
    new = _record(url=XYZ_B, kind="xyz", version=2)
    cache.describe(old)
    cache.describe(new)
    store.cached[LAYER] = _layer(old)
    store.rows[LAYER] = _layer(new)
    r = await _tile(client, query=_signed(version=2))
    assert r.status_code == 200
    assert store.layer.await_args_list == [
        ((LAYER,), {}),
        ((LAYER,), {"fresh": True}),
    ]
    assert str(upstream.requests[-1].url) == "https://b.example.org/tiles/3/2/5.png"


async def test_old_signature_uses_newest_row(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    new = _record(url=XYZ_B, kind="xyz", version=2)
    cache.describe(new)
    store.add(_layer(new))
    r = await _tile(client, query=_signed(version=1))
    assert r.status_code == 200
    store.layer.assert_awaited_once_with(LAYER)
    assert str(upstream.requests[-1].url) == "https://b.example.org/tiles/3/2/5.png"


async def test_tiles_resolved_from_description(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    connection = _record(url=WMTS_ADDRESS, kind="wmts")
    cache.describe(connection)
    store.add(_layer(connection, {"layer": "colour", "tile_matrix_set": "EPSG:900913"}))
    r = await _tile(client, 3, 2, 5)
    assert r.status_code == 200
    assert upstream.requests[-1].url.path == (
        "/wmts/colour/default/EPSG:900913/EPSG:900913:3/5/2.png"
    )
    # The first drawable set without a prefix, when the resource names none.
    store.add(_layer(connection, {"layer": "colour"}))
    r = await _tile(client, 3, 2, 5)
    assert r.status_code == 200
    assert upstream.requests[-1].url.path == (
        "/wmts/colour/default/GoogleMapsCompatible/3/5/2.png"
    )


async def test_tms_template_filled(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    connection = _record(url="https://{s}.example.org/tms/{z}/{x}/{-y}.png", kind="xyz")
    cache.describe(connection)
    store.add(_layer(connection))
    r = await _tile(client, 2, 1, 0)
    assert r.status_code == 200
    assert str(upstream.requests[-1].url) == "https://a.example.org/tms/2/1/3.png"


async def test_subdomain_list_template_filled_and_signed(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    # The gateway requests the list's first entry, and its host check and
    # sign-in compare the same host: never `{switch:...}` upstream.
    connection = _record(
        url="https://tiles{switch:0,1}.example.org/tms/{z}/{x}/{-y}.png",
        kind="xyz",
        auth=UpstreamAuth(
            kind="basic", host="tiles0.example.org", username="u", password="p"
        ),
    )
    cache.describe(connection)
    store.add(_layer(connection))
    r = await _tile(client, 2, 1, 0)
    assert r.status_code == 200
    sent = upstream.requests[-1]
    assert str(sent.url) == "https://tiles0.example.org/tms/2/1/3.png"
    assert sent.headers["authorization"] == "Basic dTpw"


async def test_built_url_on_other_host_refused(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_wms(store, cache)
    monkeypatch.setattr(
        gateway,
        "map_request_for",
        lambda layer, description, style="": MapRequest(
            template="https://evil.example.com/{z}/{x}/{y}.png",
            legend_urls=[
                "https://evil.example.com/legend.png",
                "/legend/relative.png",
                "ftp://geo.example.org/legend.png",
            ],
        ),
    )
    r = await _tile(client)
    assert r.status_code == 403
    for n in range(3):
        r = await client.get(
            f"/layers/{LAYER}/proxy/legend/{n}", params=_signed("layer-legend")
        )
        assert r.status_code == 403
    assert upstream.requests == []
    store.report.assert_not_awaited()


async def test_tile_no_longer_offered(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    connection = _record()
    cache.describe(connection)
    store.add(_layer(connection, {"layers": ["gone"]}))
    r = await _tile(client)
    assert r.status_code == 404
    assert r.json() == {"detail": "no_longer_offered"}
    assert upstream.requests == []
    # Only the access route records the state.
    store.record_layer_state.assert_not_awaited()


@pytest.mark.parametrize("case", ["unknown", "connection_deleted", "browser"])
async def test_tile_of_a_gone_layer(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    case: str,
) -> None:
    if case == "connection_deleted":
        _server_wms(store, cache, deleted=True)
    elif case == "browser":
        _server_wms(store, cache, delivery="browser")
    r = await _tile(client)
    assert r.status_code == 404
    assert upstream.requests == []


async def test_legend_index_out_of_range(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_wms(store, cache)
    for n in (1, -1):
        r = await client.get(
            f"/layers/{LAYER}/proxy/legend/{n}", params=_signed("layer-legend")
        )
        assert r.status_code == 404
    assert upstream.requests == []


async def test_tile_out_of_range(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    _server_wms(store, cache)
    for z, x, y in ((3, 8, 0), (3, 0, 8), (25, 0, 0), (-1, 0, 0), (2, -1, 0)):
        r = await _tile(client, z, x, y)
        assert r.status_code == 400, (z, x, y)
    store.layer.assert_not_awaited()
    assert (await _tile(client, 24, 2**24 - 1, 0)).status_code == 200


async def test_upstream_error_neutral(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_wms(store, cache)
    upstream.answer = lambda request: httpx.Response(
        500,
        headers={"Content-Type": "text/plain"},
        content=f"broken at {request.url}".encode(),
    )
    r = await _tile(client)
    assert r.status_code == 502
    assert r.json() == {"detail": "The service did not answer"}
    assert "geo.example.org" not in r.text
    assert "wms_nw_dop" not in r.text
    store.report.assert_awaited_once_with(
        CONN, outcome="upstream_error", upstream_status=500
    )

    upstream.answer = lambda request: httpx.Response(429, headers={"Retry-After": "12"})
    r = await _tile(client)
    assert r.status_code == 429
    assert r.headers["retry-after"] == "12"
    assert r.json() == {"detail": "The service did not answer"}


@pytest.mark.parametrize(
    ("answer", "reported"),
    [
        # Outside the service's coverage: no failure of the connection.
        (lambda request: httpx.Response(404), None),
        (lambda request: httpx.Response(204), None),
        (lambda request: httpx.Response(400), None),
        (lambda request: httpx.Response(401), ("upstream_error", 401)),
        (lambda request: httpx.Response(403), ("upstream_error", 403)),
        (lambda request: httpx.Response(503), ("upstream_error", 503)),
        (
            lambda request: (_ for _ in ()).throw(httpx.ConnectError("down")),
            ("upstream_error", None),
        ),
        (
            lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
            ("timeout", None),
        ),
    ],
)
async def test_what_is_reported(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    answer: Callable[[httpx.Request], httpx.Response],
    reported: tuple[str, int | None] | None,
) -> None:
    _server_wms(store, cache)
    upstream.answer = answer
    r = await _tile(client)
    assert r.status_code >= 400
    if reported is None:
        store.report.assert_not_awaited()
    else:
        outcome, status = reported
        store.report.assert_awaited_once_with(
            CONN, outcome=outcome, upstream_status=status
        )


async def test_local_capacity_refusal_not_reported(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream_client: UpstreamClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server_wms(store, cache)
    full = AsyncMock(
        side_effect=UpstreamError(
            503, "refused", "Too many requests for this connection"
        )
    )
    monkeypatch.setattr(upstream_client, "get", full)
    r = await _tile(client)
    assert r.status_code == 503
    store.report.assert_not_awaited()


async def test_dropped_connection_is_tried_once_more(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
) -> None:
    _server_wms(store, cache)
    answers: Iterator[httpx.Response | Exception] = iter(
        [
            httpx.RemoteProtocolError("closed"),
            httpx.Response(200, headers={"Content-Type": "image/png"}, content=PNG),
            httpx.RemoteProtocolError("closed"),
            httpx.RemoteProtocolError("closed"),
        ]
    )

    def answer(request: httpx.Request) -> httpx.Response:
        item = next(answers)
        if isinstance(item, Exception):
            raise item
        return item

    upstream.answer = answer
    r = await _tile(client)
    assert r.status_code == 200
    assert len(upstream.requests) == 2
    # Only once more.
    r = await _tile(client)
    assert r.status_code == 502
    assert len(upstream.requests) == 4


async def test_tile_content_type_checked(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_wms(store, cache)
    for content_type in ("text/html", "image/svg+xml", "image/png, text/html"):

        def typed(request: httpx.Request, ct: str = content_type) -> httpx.Response:
            return httpx.Response(200, headers={"Content-Type": ct}, content=b"<svg/>")

        upstream.answer = typed
        r = await _tile(client)
        assert r.status_code == 502, content_type
        assert "svg" not in r.text
    upstream.answer = lambda request: httpx.Response(
        200, headers={"Content-Type": "IMAGE/JPEG; q=1"}, content=b"jpeg"
    )
    r = await _tile(client)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"


async def test_gateway_checks_the_content_type_itself(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream_client: UpstreamClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever the client's limits let through, only a single image type
    other than SVG is answered."""
    _server_wms(store, cache)
    for content_type in ("text/html", "image/svg+xml"):
        answer = AsyncMock(
            return_value=UpstreamResponse(200, content_type, b"<svg/>", 0.1)
        )
        monkeypatch.setattr(upstream_client, "get", answer)
        r = await _tile(client)
        assert r.status_code == 502, content_type
    store.report.assert_not_awaited()


async def test_tile_service_description_error_neutral(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_wms(store, cache)
    cache.error = ServiceRefused("unreachable", detail="see https://geo.example.org/")
    r = await _tile(client)
    assert r.status_code == 502
    assert r.json() == {"detail": "The service did not answer"}


async def test_tile_metrics(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = MagicMock()
    monkeypatch.setattr(gateway, "gateway_metrics", metrics)
    _server_wms(store, cache)
    r = await _tile(client)
    assert r.status_code == 200
    metrics.record.assert_called_once()
    kwargs = metrics.record.call_args.kwargs
    assert kwargs["route"] == "tile"
    assert kwargs["layer_id"] == LAYER
    assert kwargs["connection_id"] == CONN
    assert kwargs["organization"] == str(ORG)
    assert kwargs["outcome"] == "ok"
    assert kwargs["status"] == 200
    assert kwargs["bytes_sent"] == len(PNG)

    metrics.reset_mock()
    r = await client.get(
        f"/layers/{LAYER}/proxy/legend/0", params=_signed("layer-legend")
    )
    assert r.status_code == 200
    assert metrics.record.call_args.kwargs["route"] == "legend"

    metrics.reset_mock()
    r = await _tile(client, query=_signed(version=7, exp=EPOCH))
    assert r.status_code == 403
    assert metrics.record.call_args.kwargs["status"] == 403
    assert metrics.record.call_args.kwargs["outcome"] == "refused"


async def test_no_upstream_error_reaches_a_span(
    upstream: Upstream,
    store: FakeStore,
    upstream_client: UpstreamClient,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(SECRETS_KEY))
    monkeypatch.setattr(gateway, "_epoch", lambda: EPOCH)
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    traced = FastAPI()
    traced.include_router(gateway.router)
    FastAPIInstrumentor.instrument_app(traced, tracer_provider=provider)
    auth = UpstreamAuth(kind="api_key", host="geo.example.org", key="K1")
    _server_wms(store, cache, auth=auth)

    def named(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    def unexpected(request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"broken while reading {request.url}")

    try:
        transport = httpx.ASGITransport(app=traced)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            for answer in (named, unexpected):
                upstream.answer = answer
                for path, params in (
                    (f"/layers/{LAYER}/proxy/tiles/3/2/5", _signed("layer-tile")),
                    (f"/layers/{LAYER}/proxy/legend/0", _signed("layer-legend")),
                    (f"/connections/{CONN}/preview/tiles/3/2/5", _preview_signed()),
                    (
                        f"/connections/{CONN}/preview/legend/nw_dop_rgb/0",
                        _legend_signed("nw_dop_rgb", 0),
                    ),
                ):
                    r = await c.get(path, params=params)
                    assert r.status_code == 502, path
                    assert "K1" not in r.text
    finally:
        FastAPIInstrumentor.uninstrument_app(traced)

    assert len(upstream.requests) == 8
    assert all("apikey=K1" in str(request.url) for request in upstream.requests)
    finished = spans.get_finished_spans()
    assert finished
    texts: list[str] = []
    for span in finished:
        texts.extend(str(value) for value in (span.attributes or {}).values())
        for event in span.events:
            texts.append(event.name)
            texts.extend(str(value) for value in (event.attributes or {}).values())
    assert not [text for text in texts if "K1" in text]


# --- bounds ---------------------------------------------------------------------

BBOX = [5.8, 50.3, 9.5, 52.6]
WMS_CAPS_URL = capabilities_request_url(WMS_ADDRESS, "wms")


def _wfs_caps_url() -> str:
    """What the engine asks for once the WMS capabilities are in."""
    step = inspect_step(
        WMS_ADDRESS,
        kind="wms",
        documents={
            WMS_CAPS_URL: FetchedDocument(url=WMS_CAPS_URL, status=200, body=WMS_CAPS)
        },
    )
    assert not isinstance(step, Described)
    return step.urls[0]


WFS_CAPS_URL = _wfs_caps_url()


def _doc(url: str, body: bytes = b"", status: int = 200) -> dict[str, Any]:
    return {
        "url": url,
        "status": status,
        "body_base64": base64.b64encode(body).decode(),
        "content_type": "text/xml",
    }


def _stored(description: ServiceDescription, version: int = 1) -> StoredDescription:
    return StoredDescription(
        description=for_storage(description, secrets=[]),
        described_at=datetime.now(UTC) - timedelta(days=30),
        current=True,
        version=version,
    )


def _boxes(*boxes: tuple[float, float, float, float] | None) -> ServiceDescription:
    """A WMS description whose layers l0, l1, ... have these bboxes."""
    return ServiceDescription(
        kind="wms",
        address=WMS_ADDRESS,
        title="Boxes",
        multiple=True,
        mode="live",
        direct=False,
        get_map_base=WMS_ADDRESS + "?",
        layers=[
            ServiceLayer(name=f"l{n}", title=f"Layer {n}", bbox=box)
            for n, box in enumerate(boxes)
        ],
    )


async def _bounds(
    client: httpx.AsyncClient,
    user: UUID | None = MEMBER,
    *,
    layer_id: str = LAYER,
    documents: list[dict[str, Any]] | None = None,
) -> httpx.Response:
    headers = {"X-Test-User": str(user)} if user else {}
    body = {} if documents is None else {"documents": documents}
    return await client.post(f"/layers/{layer_id}/bounds", json=body, headers=headers)


async def test_bounds_of_old_layer_zoom_and_store(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """A layer without an extent: the bbox comes from the stored description,
    even an old one, with no upstream request, and is stored once."""
    connection = _record(delivery="browser")
    store.add(_layer(connection))
    store.stored[CONN] = _stored(_describe(WMS_ADDRESS, "wms"))
    r = await _bounds(client)
    assert r.status_code == 200
    assert r.json() == {"state": "described", "bbox": BBOX, "need": []}
    assert cache.calls == []
    assert upstream.requests == []
    store.store_layer_extent.assert_awaited_once_with(LAYER, tuple(BBOX))
    # The layer has an extent now: the web uses the stored one.
    r = await _bounds(client)
    assert r.status_code == 404


async def test_bounds_from_a_server_read(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    """Nothing stored: the description cache reads the service, and what our
    server read is stored whoever asks."""
    _server_wms(store, cache)
    r = await _bounds(client, MEMBER)
    assert r.json() == {"state": "described", "bbox": BBOX, "need": []}
    assert cache.calls == [(CONN, 1)]
    store.store_layer_extent.assert_awaited_once_with(LAYER, tuple(BBOX))


async def test_bounds_courier_stored_only_for_writers(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    connection = _record(delivery="browser")
    store.add(_layer(connection))
    cache.error = ServiceRefused("unreachable")
    r = await _bounds(client)
    assert r.json() == {"state": "need_documents", "bbox": None, "need": [WMS_CAPS_URL]}
    # A document for a URL the engine did not ask for is ignored.
    elsewhere = _doc("https://evil.example.com/caps", WMS_CAPS)
    r = await _bounds(client, documents=[elsewhere])
    assert r.json()["need"] == [WMS_CAPS_URL]
    r = await _bounds(client, documents=[_doc(WMS_CAPS_URL, WMS_CAPS)])
    assert r.json() == {"state": "need_documents", "bbox": None, "need": [WFS_CAPS_URL]}
    documents = [_doc(WMS_CAPS_URL, WMS_CAPS), _doc(WFS_CAPS_URL, status=404)]
    r = await _bounds(client, documents=documents)
    assert r.json() == {"state": "described", "bbox": BBOX, "need": []}
    # A viewer's browser never sets the extent others see.
    store.store_layer_extent.assert_not_awaited()

    store.writers.add((LAYER, MEMBER))
    r = await _bounds(client, documents=documents)
    assert r.json() == {"state": "described", "bbox": BBOX, "need": []}
    store.store_layer_extent.assert_awaited_once_with(LAYER, tuple(BBOX))
    store.can_layer.assert_awaited_with(LAYER, MEMBER, "write")


async def test_bounds_courier_after_a_network_error(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    store.add(_layer(_record(delivery="browser")))
    for error in (ServiceRefused("unreachable"), ServiceRefused("refused_address")):
        cache.error = error
        r = await _bounds(client)
        assert r.json()["state"] == "need_documents"
    # The courier round makes no server fetch of its own.
    assert upstream.requests == []


async def test_bounds_failed(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    # The service answers, with an error: nothing for the browser to fetch.
    store.add(_layer(_record(delivery="browser")))
    cache.error = ServiceRefused("unreachable", upstream_status=500)
    r = await _bounds(client)
    assert r.json() == {"state": "failed", "bbox": None, "need": []}
    cache.error = ServiceRefused("unrecognised", detail="https://geo.example.org/")
    r = await _bounds(client)
    assert r.json() == {"state": "failed", "bbox": None, "need": []}
    # With a sign-in only the server reads.
    auth = UpstreamAuth(
        kind="basic", host="geo.example.org", username="u", password="p"
    )
    store.add(_layer(_record(auth=auth)))
    cache.error = ServiceRefused("unreachable")
    r = await _bounds(client, documents=[_doc(WMS_CAPS_URL, WMS_CAPS)])
    assert r.json() == {"state": "failed", "bbox": None, "need": []}
    store.store_layer_extent.assert_not_awaited()


@pytest.mark.parametrize(
    ("user", "published", "allowed"),
    [
        (MEMBER, False, True),
        (COLLEAGUE, False, False),
        (OUTSIDER, False, False),
        (None, False, False),
        # Published: anyone, without allow_public.
        (None, True, True),
        (OUTSIDER, True, True),
    ],
)
async def test_bounds_access(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    user: UUID | None,
    published: bool,
    allowed: bool,
) -> None:
    _server_wms(store, cache, allow_public=False)
    if published:
        store.published.add(LAYER)
    r = await _bounds(client, user)
    assert r.status_code == (200 if allowed else 403)
    if not allowed:
        assert cache.calls == []
        store.layer_has_extent.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["unknown", "layer_deleted", "connection_deleted", "has_extent"]
)
async def test_bounds_not_found(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, case: str
) -> None:
    if case != "unknown":
        _server_wms(store, cache, deleted=case == "connection_deleted")
    if case == "layer_deleted":
        store.add(_layer(store.rows[LAYER].connection, deleted=True))
    if case == "has_extent":
        store.extents[LAYER] = (0.0, 0.0, 1.0, 1.0)
    r = await _bounds(client)
    assert r.status_code == 404
    assert cache.calls == []


async def test_bounds_without_a_body(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    _server_wms(store, cache)
    r = await client.post(
        f"/layers/{LAYER}/bounds", headers={"X-Test-User": str(MEMBER)}
    )
    assert r.status_code == 200
    assert r.json()["bbox"] == BBOX


async def test_bounds_box_sanity(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    """Boxes that are not finite, inverted, without area, or wholly outside
    WGS84 are dropped; the others are clamped to it before the union."""
    connection = _record()
    names = [f"l{n}" for n in range(8)]
    store.add(_layer(connection, {"layers": names}))
    cache.descriptions[(CONN, 1)] = _boxes(
        (float("inf"), 0.0, 1.0, 1.0),
        (10.0, 0.0, 5.0, 1.0),
        (-200.0, -100.0, 20.0, 95.0),
        (200.0, 0.0, 300.0, 10.0),
        (0.0, 0.0, 30.0, 10.0),
        None,
        # No area: a point or a line is no extent.
        (40.0, 0.0, 40.0, 5.0),
        (0.0, -95.0, 10.0, -95.0),
    )
    r = await _bounds(client)
    assert r.json() == {
        "state": "described",
        "bbox": [-180.0, -90.0, 30.0, 90.0],
        "need": [],
    }

    # Only the resource's own service layers count.
    store.extents.clear()
    store.add(_layer(connection, {"layers": ["l4"]}))
    r = await _bounds(client)
    assert r.json()["bbox"] == [0.0, 0.0, 30.0, 10.0]

    # No usable box: described without one, nothing stored.
    store.extents.clear()
    store.store_layer_extent.reset_mock()
    store.add(_layer(connection, {"layers": ["l0", "l1", "l5", "l6", "l7"]}))
    r = await _bounds(client)
    assert r.json() == {"state": "described", "bbox": None, "need": []}
    store.store_layer_extent.assert_not_awaited()


async def test_bounds_rate_limited(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    """Only requests that make a server fetch take a slot of the inspect
    route's window; anonymous callers share one window per layer."""
    connection = _record()
    store.add(_layer(connection, {"layers": ["l0"]}))
    store.add(_layer(connection, {"layers": ["l0"]}, layer_id=OTHER_LAYER))
    store.published.update({LAYER, OTHER_LAYER})
    boxless = _boxes(None)
    store.stored[CONN] = _stored(boxless)
    for _ in range(gateway.INSPECT_PER_MINUTE + 1):
        assert (await _bounds(client, None)).status_code == 200
    assert cache.calls == []

    # Failed reads take a slot each (and are not remembered).
    store.stored.clear()
    gateway._boxless.clear()
    cache.error = ServiceRefused("unreachable", upstream_status=500)
    for _ in range(gateway.INSPECT_PER_MINUTE):
        assert (await _bounds(client, None)).json()["state"] == "failed"
    r = await _bounds(client, None)
    assert r.status_code == 429
    assert "retry-after" in r.headers
    assert (await _bounds(client, None, layer_id=OTHER_LAYER)).status_code == 200
    assert (await _bounds(client, MEMBER)).status_code == 200


async def test_bounds_no_courier_for_server_delivery(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A server delivered connection keeps its upstream address from
    browsers: when our server cannot read it, the bounds route answers
    failed, names no document, and never reads the posted ones."""
    reads = AsyncMock(side_effect=gateway._read_body)
    monkeypatch.setattr(gateway, "_read_body", reads)
    _server_wms(store, cache)
    store.published.add(LAYER)
    for error in (ServiceRefused("unreachable"), ServiceRefused("refused_address")):
        cache.error = error
        r = await _bounds(client, None, documents=[_doc(WMS_CAPS_URL, WMS_CAPS)])
        assert r.json() == {"state": "failed", "bbox": None, "need": []}
        assert "geo.example.org" not in r.text
    reads.assert_not_awaited()
    store.store_layer_extent.assert_not_awaited()


async def test_bounds_checks_before_the_body(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The layer, access and extent checks run before the body is read, and
    the body is read only when the courier may run."""
    reads = AsyncMock(side_effect=gateway._read_body)
    monkeypatch.setattr(gateway, "_read_body", reads)
    monkeypatch.setattr(gateway, "INSPECT_MAX_BODY", 100)
    big = b"x" * 1000

    async def post(user: UUID | None, content: bytes) -> httpx.Response:
        headers = {"X-Test-User": str(user)} if user else {}
        return await client.post(
            f"/layers/{LAYER}/bounds", content=content, headers=headers
        )

    # Unknown layer: 404, not a 422 for the body.
    assert (await post(None, b"not json")).status_code == 404
    # Outside a published project: 403.
    _server_wms(store, cache)
    assert (await post(None, b"not json")).status_code == 403
    # A server read: the oversized body is never read.
    r = await post(MEMBER, big)
    assert r.json()["state"] == "described"
    # A server delivered connection the server cannot read: no courier, so
    # the body is not read either.
    store.extents.clear()
    cache.error = ServiceRefused("unreachable")
    assert (await post(MEMBER, big)).json()["state"] == "failed"
    reads.assert_not_awaited()
    # Browser delivery: the courier may run, so the body is read, capped and
    # validated.
    store.add(_layer(_record(delivery="browser")))
    assert (await post(MEMBER, big)).status_code == 413
    assert (await post(MEMBER, b"not json")).status_code == 422
    assert reads.await_count == 2


async def test_bounds_remembers_a_description_without_a_box(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A description that gives the layer no usable box is remembered for a
    while: repeated calls do not read and validate it again."""
    now = [1000.0]
    monkeypatch.setattr(gateway, "_clock", lambda: now[0])
    connection = _record()
    store.add(_layer(connection, {"layers": ["l0"]}))
    store.published.add(LAYER)
    store.stored[CONN] = _stored(_boxes(None))
    for _ in range(5):
        r = await _bounds(client, None)
        assert r.json() == {"state": "described", "bbox": None, "need": []}
    assert store.stored_description.await_count == 1
    now[0] += gateway.BOXLESS_SECONDS + 1
    assert (await _bounds(client, None)).json()["bbox"] is None
    assert store.stored_description.await_count == 2
    # A newer version of the connection is asked again.
    store.add(_layer(_record(version=2), {"layers": ["l0"]}))
    store.stored[CONN] = _stored(_boxes((1.0, 2.0, 3.0, 4.0)), version=2)
    assert (await _bounds(client, None)).json()["bbox"] == [1.0, 2.0, 3.0, 4.0]


async def test_bounds_courier_without_a_box_is_not_remembered(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    """A browser's documents never decide what others are answered."""
    store.add(_layer(_record(delivery="browser")))
    cache.error = ServiceRefused("unreachable")
    boxless = WMS_CAPS.replace(b"<EX_GeographicBoundingBox>", b"<Ignored>").replace(
        b"</EX_GeographicBoundingBox>", b"</Ignored>"
    )
    documents = [_doc(WMS_CAPS_URL, boxless), _doc(WFS_CAPS_URL, status=404)]
    r = await _bounds(client, documents=documents)
    assert r.json() == {"state": "described", "bbox": None, "need": []}
    assert gateway._boxless == {}


# --- bounds of a COG ---------------------------------------------------------------

COG_ADDRESS = "https://data.example.org/cogs/dem.tif"
COG_BOX = (11.5, 48.1, 11.6, 48.2)


def _geotiff(
    path: Path,
    bounds: tuple[float, float, float, float],
    *,
    crs: str | None = "EPSG:3857",
    size: int = 256,
    compress: str = "DEFLATE",
) -> bytes:
    """A cloud optimised GeoTIFF of one band over ``bounds`` in ``crs`` (no
    coordinate system when None), as a file host serves it."""
    plain = path.with_suffix(".plain.tif")
    profile: dict[str, Any] = {
        "driver": "GTiff",
        "width": size,
        "height": size,
        "count": 1,
        "dtype": "uint8",
        "crs": crs,
        "transform": from_bounds(*bounds, size, size),
    }
    with rasterio.open(plain, "w", **profile) as dst:
        dst.write((np.arange(size * size) % 251).astype("uint8").reshape(1, size, size))
    rio_copy(plain, path, driver="COG", BLOCKSIZE=512, COMPRESS=compress)
    return path.read_bytes()


def _ifd_at_end(path: Path) -> bytes:
    """A plain GeoTIFF of 2 MiB whose header (its first IFD) lies past the
    image data: GDAL writes the IFD first, and moves it to the end of the
    file when a later update changes it."""
    profile: dict[str, Any] = {
        "driver": "GTiff",
        "width": 1024,
        "height": 2048,
        "count": 1,
        "dtype": "uint8",
        "crs": "EPSG:3857",
        "transform": from_bounds(0.0, 0.0, 1000.0, 1000.0, 1024, 2048),
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(np.ones((1, 2048, 1024), "uint8"))
    with rasterio.open(path, "r+") as dst:
        dst.update_tags(NOTE="updated")
    return path.read_bytes()


def _first_ifd(tiff: bytes) -> int:
    """Where a classic TIFF's first IFD starts."""
    order = "<I" if tiff[:2] == b"II" else ">I"
    return int(struct.unpack(order, tiff[4:8])[0])


class _Tiffs(NamedTuple):
    # Several MiB, in web mercator: only its first MiB is ever fetched.
    large: bytes
    # The same area within the header limit, served whole.
    small: bytes
    no_crs: bytes
    # A hair past the world's edge.
    world: bytes
    # Not cloud optimised: its header lies past the first MiB.
    ifd_at_end: bytes


@pytest.fixture(scope="module")
def tiffs(tmp_path_factory: pytest.TempPathFactory) -> _Tiffs:
    root = tmp_path_factory.mktemp("cogs")
    mercator = transform_bounds("EPSG:4326", "EPSG:3857", *COG_BOX)
    return _Tiffs(
        large=_geotiff(root / "large.tif", mercator, size=2048, compress="NONE"),
        small=_geotiff(root / "small.tif", mercator),
        no_crs=_geotiff(root / "no_crs.tif", (0.0, 0.0, 1.0, 1.0), crs=None),
        world=_geotiff(
            root / "world.tif",
            (-180.0000001, -85.1, 180.0000001, 85.1),
            crs="EPSG:4326",
        ),
        ifd_at_end=_ifd_at_end(root / "ifd_at_end.tif"),
    )


def _file_host(
    body: bytes, *, ranges: bool = True
) -> Callable[[httpx.Request], httpx.Response]:
    """A host serving ``body``: the asked range as 206, or the whole file as
    200 when it ignores ranges."""

    def answer(request: httpx.Request) -> httpx.Response:
        asked = request.headers.get("range", "")
        headers = {"Content-Type": "image/tiff"}
        if ranges and asked.startswith("bytes="):
            first, last = (int(v) for v in asked.removeprefix("bytes=").split("-"))
            part = body[first : last + 1]
            headers["Content-Range"] = (
                f"bytes {first}-{first + len(part) - 1}/{len(body)}"
            )
            return httpx.Response(206, headers=headers, content=part)
        return httpx.Response(200, headers=headers, content=body)

    return answer


async def test_bounds_of_a_cog_from_its_header(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    tiffs: _Tiffs,
) -> None:
    """A COG's description has no box: the gateway's client fetches the
    file's first MiB as a range, the header in it gives the bounds (here
    from web mercator), without reading a description, and they are stored
    once."""
    assert len(tiffs.large) > 2 * gateway.COG_HEADER_BYTES
    store.add(_layer(_record(url=COG_ADDRESS, kind="cog")))
    upstream.answer = _file_host(tiffs.large)
    r = await _bounds(client)
    body = r.json()
    assert body["state"] == "described"
    assert body["bbox"] == pytest.approx(COG_BOX, abs=1e-6)
    assert len(upstream.requests) == 1
    sent = upstream.requests[0]
    assert str(sent.url) == COG_ADDRESS
    assert sent.headers["range"] == "bytes=0-1048575"
    assert sent.headers["accept-encoding"] == "identity"
    assert cache.calls == []
    store.stored_description.assert_not_awaited()
    store.store_layer_extent.assert_awaited_once()
    assert store.extents[LAYER] == pytest.approx(COG_BOX, abs=1e-6)
    # The layer has an extent now: the file is not fetched again.
    assert (await _bounds(client)).status_code == 404
    assert len(upstream.requests) == 1


async def test_bounds_of_a_cog_whose_host_ignores_ranges(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream, tiffs: _Tiffs
) -> None:
    """A whole file within the header limit is read; a larger one is
    refused by the client's limit, never read past it."""
    store.add(_layer(_record(url=COG_ADDRESS, kind="cog")))
    upstream.answer = _file_host(tiffs.small, ranges=False)
    r = await _bounds(client)
    assert r.json()["bbox"] == pytest.approx(COG_BOX, abs=1e-6)

    store.add(_layer(_record(url=COG_ADDRESS, kind="cog"), layer_id=OTHER_LAYER))
    store.readers.add((OTHER_LAYER, MEMBER))
    upstream.answer = _file_host(tiffs.large, ranges=False)
    r = await _bounds(client, layer_id=OTHER_LAYER)
    assert r.json() == {"state": "failed", "bbox": None, "need": []}
    assert OTHER_LAYER not in store.extents


async def test_bounds_of_a_cog_that_gives_none(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream, tiffs: _Tiffs
) -> None:
    """An answer that is no GeoTIFF, or a header cut short, answers failed
    and stores nothing; a file without a coordinate system answers
    described without a box, and is remembered like a description without
    one; bounds a hair past the world's edge are clamped."""
    store.add(_layer(_record(url=COG_ADDRESS, kind="cog")))
    for answer in (
        lambda request: httpx.Response(404),
        lambda request: httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=PNG
        ),
        lambda request: httpx.Response(206, content=b""),
        _file_host(tiffs.large[:64]),
    ):
        upstream.answer = answer
        r = await _bounds(client)
        assert r.json() == {"state": "failed", "bbox": None, "need": []}
    store.store_layer_extent.assert_not_awaited()

    upstream.answer = _file_host(tiffs.no_crs)
    upstream.requests.clear()
    for _ in range(3):
        r = await _bounds(client)
        assert r.json() == {"state": "described", "bbox": None, "need": []}
    assert len(upstream.requests) == 1
    store.store_layer_extent.assert_not_awaited()

    gateway._boxless.clear()
    upstream.answer = _file_host(tiffs.world)
    west, south, east, north = (await _bounds(client)).json()["bbox"]
    assert (west, east) == (-180.0, 180.0)
    assert (south, north) == pytest.approx((-85.1, 85.1))


async def test_bounds_of_a_plain_geotiff_with_its_header_past_the_limit(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream, tiffs: _Tiffs
) -> None:
    """A GeoTIFF that keeps its header at the end, past the first MiB,
    answers failed: the bytes fetched hold no header, and nothing more is
    fetched. Whole, the same file gives a box."""
    assert _first_ifd(tiffs.ifd_at_end) > gateway.COG_HEADER_BYTES
    assert gateway._cog_box(tiffs.ifd_at_end) is not None
    store.add(_layer(_record(url=COG_ADDRESS, kind="cog")))
    upstream.answer = _file_host(tiffs.ifd_at_end)
    r = await _bounds(client)
    assert r.json() == {"state": "failed", "bbox": None, "need": []}
    assert len(upstream.requests) == 1
    store.store_layer_extent.assert_not_awaited()


class _Drip(httpx.AsyncByteStream):
    """A body that never ends: one byte now and then, each read in time."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            await asyncio.sleep(0.01)
            yield b"I"


async def test_bounds_of_a_cog_within_a_total_deadline(
    client: httpx.AsyncClient,
    store: FakeStore,
    upstream: Upstream,
    upstream_client: UpstreamClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host that drips its answer is cut off after COG_HEADER_SECONDS in
    all, although every read arrives in time, and the connection's slot in
    the client is free again."""
    monkeypatch.setattr(gateway, "COG_HEADER_SECONDS", 0.2)
    store.add(_layer(_record(url=COG_ADDRESS, kind="cog")))
    upstream.answer = lambda request: httpx.Response(
        206, headers={"Content-Type": "image/tiff"}, stream=_Drip()
    )
    r = await asyncio.wait_for(_bounds(client), 5)
    assert r.json() == {"state": "failed", "bbox": None, "need": []}
    assert upstream_client._slots == {}
    store.store_layer_extent.assert_not_awaited()


async def test_bounds_of_a_cog_rate_limited(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream
) -> None:
    """Every fetch of the file takes a slot of the inspect route's window."""
    store.add(_layer(_record(url=COG_ADDRESS, kind="cog")))
    store.published.add(LAYER)
    upstream.answer = lambda request: httpx.Response(404)
    for _ in range(gateway.INSPECT_PER_MINUTE):
        assert (await _bounds(client, None)).json()["state"] == "failed"
    r = await _bounds(client, None)
    assert r.status_code == 429
    assert len(upstream.requests) == gateway.INSPECT_PER_MINUTE


async def test_bounds_of_a_cog_never_hands_gdal_an_address(
    client: httpx.AsyncClient,
    store: FakeStore,
    upstream: Upstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GDAL gets only the fetched bytes, opened as a GeoTIFF without looking
    for files beside them and with PROJ's network off: a served document
    that names an address (a TiledWMS service description, which GDAL's WMS
    driver fetches while it opens) answers failed, and GDAL connects
    nowhere."""
    assert not hasattr(gateway, "RasterSource")
    real_env = rasterio.Env
    options: list[dict[str, Any]] = []

    def env(**kwargs: Any) -> rasterio.Env:
        options.append(kwargs)
        return real_env(**kwargs)

    # The gateway reads rasterio.Env from the shared module.
    monkeypatch.setattr(rasterio, "Env", env)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(0.1)
    peers: list[Any] = []
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                peer, address = listener.accept()
            except TimeoutError:
                continue
            peers.append(address)
            peer.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        port = listener.getsockname()[1]
        document = (
            '<GDAL_WMS><Service name="TiledWMS">'
            f"<ServerUrl>http://127.0.0.1:{port}/wms?</ServerUrl>"
            "<TiledGroupName>x</TiledGroupName></Service></GDAL_WMS>"
        ).encode()
        upstream.answer = lambda request: httpx.Response(
            206, headers={"Content-Type": "image/tiff"}, content=document
        )
        store.add(_layer(_record(url=COG_ADDRESS, kind="cog")))
        r = await _bounds(client)
        assert r.json() == {"state": "failed", "bbox": None, "need": []}
    finally:
        stop.set()
        thread.join(5)
        listener.close()
    assert peers == []
    assert options == [
        {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "PROJ_NETWORK": "OFF"}
    ]


async def test_access_and_bounds_metrics(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = MagicMock()
    monkeypatch.setattr(gateway, "gateway_metrics", metrics)
    _server_wms(store, cache)

    r = await _access(client)
    assert r.status_code == 200
    metrics.record.assert_called_once()
    kwargs = metrics.record.call_args.kwargs
    assert kwargs["route"] == "access"
    assert kwargs["layer_id"] == LAYER
    assert kwargs["connection_id"] == CONN
    assert kwargs["organization"] == str(ORG)
    assert kwargs["kind"] == "wms"
    assert (kwargs["outcome"], kwargs["status"]) == ("ok", 200)
    assert kwargs["bytes_sent"] == len(r.content)

    metrics.reset_mock()
    assert (await _access(client, COLLEAGUE)).status_code == 403
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
        "access",
        "refused",
        403,
    )

    metrics.reset_mock()
    cache.error = ServiceRefused("unreachable")
    assert (await _access(client)).status_code == 502
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["outcome"], kwargs["status"]) == ("upstream_error", 502)

    metrics.reset_mock()
    r = await _bounds(client)
    assert r.json()["state"] == "failed"
    metrics.record.assert_called_once()
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
        "bounds",
        "upstream_error",
        200,
    )
    assert kwargs["layer_id"] == LAYER

    metrics.reset_mock()
    cache.error = None
    r = await _bounds(client)
    assert r.json()["state"] == "described"
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
        "bounds",
        "ok",
        200,
    )

    metrics.reset_mock()
    assert (await _bounds(client)).status_code == 404
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
        "bounds",
        "refused",
        404,
    )


# --- connection preview -----------------------------------------------------------


def _split(value: str) -> list[str]:
    return value.split(",") if value else []


def _preview_signed(
    layers: str = "nw_dop_rgb",
    styles: str = "",
    *,
    version: int = 1,
    exp: int = EPOCH + 900,
    connection_id: UUID = CONN,
) -> dict[str, str]:
    """The query of a preview tile path the connection access route would
    hand out."""
    subject = preview_subject(connection_id, version, _split(layers), _split(styles))
    return {
        "layers": layers,
        "styles": styles,
        "v": str(version),
        "exp": str(exp),
        "sig": sign(_keys()[0], "connection-preview", subject, exp),
    }


def _legend_signed(
    layer: str, n: int, *, exp: int = EPOCH + 900, connection_id: UUID = CONN
) -> dict[str, str]:
    subject = f"{connection_id}|{layer}|legend|{n}"
    return {"exp": str(exp), "sig": sign(_keys()[0], "connection-legend", subject, exp)}


def _preview_legend(layer: str, n: int) -> str:
    """The preview legend path the gateway hands out for the layer's n-th
    style."""
    query = _legend_signed(layer, n)
    return (
        f"/connections/{CONN}/preview/legend/{quote(layer, safe='')}/{n}"
        f"?exp={query['exp']}&sig={query['sig']}"
    )


async def _preview_access(
    client: httpx.AsyncClient,
    user: UUID | None = MEMBER,
    *,
    layers: str | None = "nw_dop_rgb",
    styles: str | None = None,
    connection_id: UUID = CONN,
) -> httpx.Response:
    headers = {"X-Test-User": str(user)} if user else {}
    params = {}
    if layers is not None:
        params["layers"] = layers
    if styles is not None:
        params["styles"] = styles
    return await client.get(
        f"/connections/{connection_id}/access", params=params, headers=headers
    )


async def _preview_tile(
    client: httpx.AsyncClient,
    z: int = 3,
    x: int = 2,
    y: int = 5,
    *,
    query: dict[str, str] | None = None,
    connection_id: UUID | str = CONN,
) -> httpx.Response:
    return await client.get(
        f"/connections/{connection_id}/preview/tiles/{z}/{x}/{y}",
        params=query if query is not None else _preview_signed(),
    )


async def _preview_legend_get(
    client: httpx.AsyncClient, layer: str, n: int, *, connection_id: UUID = CONN
) -> httpx.Response:
    """A preview legend, correctly signed."""
    return await client.get(
        f"/connections/{connection_id}/preview/legend/{quote(layer, safe='')}/{n}",
        params=_legend_signed(layer, n, connection_id=connection_id),
    )


def _query(path: str) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(path).query, keep_blank_values=True))


def _server_connection(
    store: FakeStore, cache: FakeCache, *, body: bytes | None = None, **record: Any
) -> ConnectionRecord:
    connection = _record(**record)
    cache.describe(connection, body)
    return store.add_connection(connection)


def _styled_layers() -> ServiceDescription:
    """A WMS description: a with styles s1 and s2, b without styles, c with
    t1; no style has a legend URL of its own."""
    return ServiceDescription(
        kind="wms",
        address=WMS_ADDRESS,
        title="Styled",
        multiple=True,
        mode="live",
        direct=False,
        version="1.3.0",
        get_map_base=WMS_ADDRESS + "?",
        layers=[
            ServiceLayer(
                name="a",
                title="A",
                styles=[LayerStyle(name="s1"), LayerStyle(name="s2")],
            ),
            ServiceLayer(name="b", title="B"),
            ServiceLayer(name="c", title="C", styles=[LayerStyle(name="t1")]),
            ServiceLayer(
                name="refused",
                title="Refused",
                styles=[LayerStyle(name="s1")],
                refusal=Refusal(reason="projection"),
            ),
        ],
    )


async def test_preview_access_answers_signed_paths(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_connection(store, cache)
    r = await _preview_access(client)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["expires_at"] == EPOCH + 900
    tiles = urlsplit(body["tiles"])
    assert tiles.path == f"/connections/{CONN}/preview/tiles/{{z}}/{{x}}/{{y}}"
    assert _query(body["tiles"]) == _preview_signed()
    assert body["legends"] == [_preview_legend("nw_dop_rgb", 0)]
    store.connection.assert_awaited_once_with(CONN, fresh=True)
    store.can.assert_awaited_once_with(CONN, MEMBER, "read")
    # No upstream URL and nothing of the address leaves.
    assert "geo.example.org" not in r.text
    assert upstream.requests == []

    r = await _follow(client, body["tiles"])
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["cache-control"] == "private, max-age=300"
    assert r.headers["x-content-type-options"] == "nosniff"
    params = upstream.params()
    assert (params["LAYERS"], params["STYLES"]) == ("nw_dop_rgb", "default")
    assert params["BBOX"] == ",".join(repr(v) for v in tile_bbox_3857(3, 2, 5))
    r = await _follow(client, body["legends"][0])
    assert r.status_code == 200
    assert str(upstream.requests[-1].url) == "https://geo.example.org/legend/day.png"

    # Several layers in one map request, each in its default style; a layer
    # without styles has no legend.
    r = await _preview_access(client, layers="nw_dop_rgb,nw_dop_cir")
    assert r.status_code == 200
    assert r.json()["legends"] == [_preview_legend("nw_dop_rgb", 0)]
    r = await _follow(client, r.json()["tiles"])
    assert r.status_code == 200
    params = upstream.params()
    assert (params["LAYERS"], params["STYLES"]) == ("nw_dop_rgb,nw_dop_cir", "default,")


@pytest.mark.parametrize(
    ("service", "size"),
    [("", 512), ("<MaxWidth>4096</MaxWidth><MaxHeight>300</MaxHeight>", 256)],
)
async def test_preview_access_names_the_size_its_tiles_are_drawn_at(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    service: str,
    size: int,
) -> None:
    _server_connection(store, cache, body=_limited_caps(service))
    for layers in ("nw_dop_rgb", "nw_dop_rgb,nw_dop_cir"):
        body = (await _preview_access(client, layers=layers)).json()
        assert body["tile_size"] == size
        assert (await _follow(client, body["tiles"])).status_code == 200
        assert _image_size(upstream) == (size, size)


@pytest.mark.parametrize(
    "case", ["unknown", "deleted", "stranger", "browser", "anonymous"]
)
async def test_preview_access_refused(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, case: str
) -> None:
    if case != "unknown":
        _server_connection(
            store,
            cache,
            deleted=case == "deleted",
            delivery="browser" if case == "browser" else "server",
        )
    user = {"stranger": COLLEAGUE, "anonymous": None}.get(case, MEMBER)
    r = await _preview_access(client, user)
    assert r.status_code == {"stranger": 403, "anonymous": 401}.get(case, 404)
    assert cache.calls == []
    if case in ("unknown", "deleted"):
        store.can.assert_not_awaited()


async def test_preview_access_read_before_anything_else(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache
) -> None:
    """Someone who may not read the connection learns nothing of it: not
    its delivery, not its kind."""
    _server_connection(store, cache, delivery="browser")
    assert (await _preview_access(client, COLLEAGUE)).status_code == 403
    store.add_connection(_record(kind="wfs"))
    assert (await _preview_access(client, COLLEAGUE)).status_code == 403
    assert cache.calls == []


async def test_preview_signature_is_bound_to_layer_name(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_connection(store, cache)
    query = _query((await _preview_access(client)).json()["tiles"])
    store.connection.reset_mock()
    for changed in (
        {"layers": "nw_dop_cir"},
        {"layers": "nw_dop_rgb,nw_dop_cir"},
        {"styles": "night"},
        {"v": "2"},
        {"exp": str(EPOCH + 3600)},
        {"sig": "A" * 43},
    ):
        r = await _preview_tile(client, query={**query, **changed})
        assert r.status_code == 403, changed
    # Missing or malformed parts of the query are a refused signature too.
    for broken in ({}, {**query, "v": "x"}, {**query, "exp": ""}):
        assert (await _preview_tile(client, query=broken)).status_code == 403
    # Another connection, or no connection id at all.
    for other in (OTHER_CONN, "not-a-connection"):
        r = await _preview_tile(client, query=query, connection_id=other)
        assert r.status_code == 403
    # A "|" in a name cannot move a name from the layers to the styles.
    signed = _preview_signed("a|b", "c")
    r = await _preview_tile(client, query={**signed, "layers": "a", "styles": "b|c"})
    assert r.status_code == 403
    # An expired path.
    assert (
        await _preview_tile(client, query=_preview_signed(exp=EPOCH))
    ).status_code == 403
    # A signature of another route does not open the preview.
    subject = preview_subject(CONN, 1, ["nw_dop_rgb"], [])
    for route in ("layer-tile", "connection-legend"):
        forged = {**query, "sig": sign(_keys()[0], route, subject, EPOCH + 900)}  # type: ignore[arg-type]
        assert (await _preview_tile(client, query=forged)).status_code == 403
    store.connection.assert_not_awaited()
    assert upstream.requests == []
    # The path as it was handed out draws.
    assert (await _preview_tile(client, query=query)).status_code == 200


async def test_preview_wmts_needs_no_tms(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """The tile matrix set and the zoom prefix come from the description:
    neither is in the path the access route answers, nor taken from a
    request."""
    prefixed = WMTS_CAPS.replace(
        b"<TileMatrixSetLink><TileMatrixSet>GoogleMapsCompatible"
        b"</TileMatrixSet></TileMatrixSetLink>",
        b"",
    )
    _server_connection(store, cache, url=WMTS_ADDRESS, kind="wmts", body=prefixed)
    r = await _preview_access(client, layers="colour")
    assert r.status_code == 200
    tiles = r.json()["tiles"]
    assert set(_query(tiles)) == {"layers", "styles", "v", "exp", "sig"}
    r = await _follow(client, tiles)
    assert r.status_code == 200
    expected = "/wmts/colour/default/EPSG:900913/EPSG:900913:3/5/2.png"
    assert upstream.requests[-1].url.path == expected
    # A tile matrix set in the request changes nothing.
    query = {**_query(tiles), "tile_matrix_set": "GoogleMapsCompatible"}
    r = await _preview_tile(client, query=query)
    assert r.status_code == 200
    assert upstream.requests[-1].url.path == expected

    # Two drawable sets: the first one, which has no prefix.
    _server_connection(store, cache, url=WMTS_ADDRESS, kind="wmts", version=2)
    r = await _preview_access(client, layers="colour")
    r = await _follow(client, r.json()["tiles"])
    assert r.status_code == 200
    assert upstream.requests[-1].url.path == (
        "/wmts/colour/default/GoogleMapsCompatible/3/5/2.png"
    )


async def test_preview_never_other_host(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evil = "nw_dop_cir@evil.example.com"
    caps = WMS_CAPS.replace(b"<Name>nw_dop_cir</Name>", f"<Name>{evil}</Name>".encode())
    _server_connection(store, cache, body=caps)
    r = await _preview_access(client, layers=evil)
    assert r.status_code == 200
    r = await _follow(client, r.json()["tiles"])
    assert r.status_code == 200
    # The name stays a value of the map request on the connection's host.
    assert [request.url.host for request in upstream.requests] == ["geo.example.org"]
    assert upstream.params()["LAYERS"] == evil

    # Names the service does not offer build no request at all.
    for layers in (
        "https://evil.example.com/x",
        "//evil.example.com",
        "@evil.example.com",
    ):
        r = await _preview_access(client, layers=layers)
        assert r.status_code == 404
        assert r.json() == {"detail": "no_longer_offered"}
        r = await _preview_tile(client, query=_preview_signed(layers))
        assert r.status_code == 404
    assert len(upstream.requests) == 1

    # A built URL on another host is refused before it is sent.
    monkeypatch.setattr(
        gateway,
        "resolve",
        lambda *args, **kwargs: MapRequest(
            template="https://evil.example.com/{z}/{x}/{y}.png",
            legend_urls=["https://evil.example.com/legend.png"],
        ),
    )
    gateway._preview_requests.clear()
    assert (await _preview_tile(client)).status_code == 403
    assert (await _preview_legend_get(client, "nw_dop_rgb", 0)).status_code == 403
    assert len(upstream.requests) == 1
    store.report.assert_awaited_once_with(CONN, outcome="ok", upstream_status=200)


@pytest.mark.parametrize("kind", ["wfs", "cog"])
async def test_preview_wfs_404(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    kind: str,
) -> None:
    """A WFS layer is copied into GOAT and a COG is read by the raster
    routes: neither has a preview here."""
    url = WMS_ADDRESS if kind == "wfs" else "https://geo.example.org/dem.tif"
    store.add_connection(_record(url=url, kind=kind))
    layers = "Flurstueck" if kind == "wfs" else ""
    r = await _preview_access(client, layers=layers)
    assert r.status_code == 404
    r = await _preview_tile(client, query=_preview_signed(layers))
    assert r.status_code == 404
    r = await _preview_legend_get(client, "Flurstueck", 0)
    assert r.status_code == 404
    assert cache.calls == []
    assert upstream.requests == []


async def test_preview_legend_signed_and_bound(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """The legend paths the inspect route hands out for a server delivered
    connection load each style's legend from the connection's host, and
    only the layer and style they were signed for."""
    odd = "ns:roads/main"
    cir = b"<Layer><Name>nw_dop_cir</Name><Title>DOP colour infrared</Title></Layer>"
    caps = WMS_CAPS.replace(
        cir,
        cir + b"<Layer><Name>" + odd.encode() + b"</Name><Title>Roads</Title>"
        b"<Style><Name>lines</Name><Title>Lines</Title><LegendURL>"
        b"<Format>image/png</Format><OnlineResource "
        b'xlink:href="https://geo.example.org/legend/roads.png"/>'
        b"</LegendURL></Style></Layer>",
    )
    _server_connection(store, cache, body=caps)
    store.stored[CONN] = StoredDescription(
        description=for_storage(cache.descriptions[(CONN, 1)], secrets=[]),
        described_at=datetime.now(UTC),
        current=True,
        version=1,
    )
    r = await client.post(
        "/connections/inspect",
        json={"url": WMS_ADDRESS, "connection_id": str(CONN)},
        headers={"X-Test-User": str(MEMBER)},
    )
    assert r.status_code == 200
    result = r.json()
    assert result["fetched_by"] == "stored"
    layers = {layer["name"]: layer for layer in result["description"]["layers"]}
    path = layers["nw_dop_rgb"]["styles"][0]["legend_url"]
    assert path == _preview_legend("nw_dop_rgb", 0)
    assert upstream.requests == []

    r = await client.get(path)
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["x-content-type-options"] == "nosniff"
    assert str(upstream.requests[-1].url) == "https://geo.example.org/legend/day.png"
    r = await client.get(layers["nw_dop_rgb"]["styles"][1]["legend_url"])
    assert r.status_code == 200
    assert str(upstream.requests[-1].url) == "https://geo.example.org/legend/night.png"
    sent = len(upstream.requests)

    # The signature opens only the layer, style and connection it names.
    store.connection.reset_mock()
    signed = urlsplit(path).query
    for other in (
        f"/connections/{CONN}/preview/legend/nw_dop_cir/0",
        f"/connections/{CONN}/preview/legend/nw_dop_rgb/1",
        f"/connections/{OTHER_CONN}/preview/legend/nw_dop_rgb/0",
        "/connections/not-a-connection/preview/legend/nw_dop_rgb/0",
    ):
        assert (await client.get(f"{other}?{signed}")).status_code == 403, other
    expired = _legend_signed("nw_dop_rgb", 0, exp=EPOCH)
    r = await client.get(
        f"/connections/{CONN}/preview/legend/nw_dop_rgb/0", params=expired
    )
    assert r.status_code == 403
    # Another route's signature over the same subject does not open it.
    exp = EPOCH + 900
    legend = f"/connections/{CONN}/preview/legend/nw_dop_rgb/0"
    for route in ("connection-preview", "layer-legend", "layer-tile"):
        sig = sign(_keys()[0], route, f"{CONN}|nw_dop_rgb|legend|0", exp)  # type: ignore[arg-type]
        r = await client.get(legend, params={"exp": str(exp), "sig": sig})
        assert r.status_code == 403, route
    # Nor does a preview signature whose subject spells a legend subject:
    # only the route in the signature keeps the two apart.
    spelled = preview_subject(CONN, 5, ["legend"], ["0"])
    assert spelled == f"{CONN}|5|legend|0"
    sig = sign(_keys()[0], "connection-preview", spelled, exp)
    r = await client.get(
        f"/connections/{CONN}/preview/legend/5/0",
        params={"exp": str(exp), "sig": sig},
    )
    assert r.status_code == 403
    store.connection.assert_not_awaited()
    # A preview legend signature does not open the layer legend route.
    store.layer.reset_mock()
    r = await client.get(
        f"/layers/{LAYER}/proxy/legend/0",
        params={**_signed("layer-legend"), **_legend_signed("nw_dop_rgb", 0)},
    )
    assert r.status_code == 403
    store.layer.assert_not_awaited()

    # Signed correctly, an index past the layer's styles.
    assert (await _preview_legend_get(client, "nw_dop_rgb", 2)).status_code == 404
    assert len(upstream.requests) == sent

    # A name with "/" and ":" travels percent-encoded and is signed decoded.
    odd_path = layers[odd]["styles"][0]["legend_url"]
    assert odd_path == _preview_legend(odd, 0)
    assert odd_path.startswith(
        f"/connections/{CONN}/preview/legend/ns%3Aroads%2Fmain/0?"
    )
    r = await client.get(odd_path)
    assert r.status_code == 200
    assert str(upstream.requests[-1].url) == "https://geo.example.org/legend/roads.png"


async def test_preview_legend_not_found(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    store.add_connection(_record())
    cache.descriptions[(CONN, 1)] = _styled_layers()
    for layer in ("gone", "refused"):
        assert (await _preview_legend_get(client, layer, 0)).status_code == 404
    assert upstream.requests == []
    r = await _preview_legend_get(client, "a", 1)
    assert r.status_code == 200
    params = upstream.params()
    assert (params["REQUEST"], params["LAYER"], params["STYLE"]) == (
        "GetLegendGraphic",
        "a",
        "s2",
    )
    assert upstream.requests[-1].url.host == "geo.example.org"

    sent = len(upstream.requests)
    for record in (_record(delivery="browser"), _record(deleted=True)):
        store.add_connection(record)
        assert (await _preview_legend_get(client, "a", 0)).status_code == 404
    r = await _preview_legend_get(client, "a", 0, connection_id=OTHER_CONN)
    assert r.status_code == 404
    assert len(upstream.requests) == sent


async def test_access_legends_use_style_index(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    store.add_connection(_record())
    cache.descriptions[(CONN, 1)] = _styled_layers()
    r = await _preview_access(client, layers="a", styles="s2")
    assert r.status_code == 200
    sig = _legend_signed("a", 1)["sig"]
    assert r.json()["legends"] == [
        f"/connections/{CONN}/preview/legend/a/1?exp={EPOCH + 900}&sig={sig}"
    ]
    r = await _follow(client, r.json()["tiles"])
    assert upstream.params()["STYLES"] == "s2"

    # Without a style, the default: a WMS layer's first.
    r = await _preview_access(client, layers="a")
    assert r.json()["legends"] == [_preview_legend("a", 0)]

    # One style per layer, "" for the default; a layer without styles has
    # no legend.
    r = await _preview_access(client, layers="a,b,c", styles="s2,,")
    assert r.status_code == 200
    body = r.json()
    assert body["legends"] == [_preview_legend("a", 1), _preview_legend("c", 0)]
    assert {k: _query(body["tiles"])[k] for k in ("layers", "styles")} == {
        "layers": "a,b,c",
        "styles": "s2,,",
    }
    r = await _follow(client, body["tiles"])
    assert r.status_code == 200
    assert upstream.params()["STYLES"] == "s2,,t1"
    r = await _follow(client, body["legends"][0])
    assert r.status_code == 200
    assert upstream.params()["STYLE"] == "s2"


async def test_preview_access_bad_requests(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    store.add_connection(_record())
    cache.descriptions[(CONN, 1)] = _styled_layers()
    for layers, styles, detail in (
        ("a", "unknown", "unknown_style"),
        # A layer without styles offers none to choose.
        ("b", "s1", "unknown_style"),
        ("a,c", "s1,s2", "unknown_style"),
        # One style per layer, or none.
        ("a", "s1,s2", None),
        ("a,b", "s1", None),
        # A WMS preview names its layers.
        ("", None, None),
        (None, None, None),
        ("a" * (URL_MAX_CHARS + 1), None, None),
    ):
        r = await _preview_access(client, layers=layers, styles=styles)
        assert r.status_code == 400, (layers, styles)
        if detail is not None:
            assert r.json() == {"detail": detail}
    # A WMTS preview names one layer.
    _server_connection(store, cache, url=WMTS_ADDRESS, kind="wmts", version=2)
    assert (await _preview_access(client, layers="colour,colour")).status_code == 400
    assert (await _preview_access(client, layers="colour")).status_code == 200
    # A tile template is the layer: it takes no style, and names change
    # nothing of what is drawn.
    _server_connection(store, cache, url=XYZ_A, kind="xyz", version=3)
    r = await _preview_access(client, layers="", styles="s1")
    assert r.status_code == 400
    for layers in ("", "x"):
        r = await _preview_access(client, layers=layers)
        assert r.status_code == 200, layers
        assert r.json()["legends"] == []
        r = await _follow(client, r.json()["tiles"])
        assert r.status_code == 200
        assert str(upstream.requests[-1].url) == "https://a.example.org/tiles/3/2/5.png"


async def test_preview_wmts_legend_only_on_the_connection_host(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """A WMTS legend on another host has no request to become on the
    connection's host: no legend path is handed out for it, and the legend
    route finds none."""
    style = b'<Style isDefault="true"><ows:Identifier>default</ows:Identifier></Style>'

    def caps(legend: str) -> bytes:
        return WMTS_CAPS.replace(
            style,
            style[:-8]
            + f'<LegendURL format="image/png" xlink:href="{legend}"/>'.encode()
            + b"</Style>",
        )

    on_host = caps("https://geo.example.org/legend/colour.png")
    _server_connection(store, cache, url=WMTS_ADDRESS, kind="wmts", body=on_host)
    r = await _preview_access(client, layers="colour")
    assert r.json()["legends"] == [_preview_legend("colour", 0)]
    r = await _follow(client, r.json()["legends"][0])
    assert r.status_code == 200
    assert str(upstream.requests[-1].url) == "https://geo.example.org/legend/colour.png"

    elsewhere = caps("https://legends.example.com/colour.png")
    _server_connection(
        store, cache, url=WMTS_ADDRESS, kind="wmts", version=2, body=elsewhere
    )
    r = await _preview_access(client, layers="colour")
    assert r.status_code == 200
    assert r.json()["legends"] == []
    assert (await _preview_legend_get(client, "colour", 0)).status_code == 404
    assert len(upstream.requests) == 1


async def test_preview_wmts_default_style_index(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """A WMTS layer's default style is the one marked isDefault, not the
    first: the access route's legend names its index, the tile is drawn in
    it, and each legend path serves its own style's legend."""
    two_styles = WMTS_CAPS.replace(
        b'<Style isDefault="true"><ows:Identifier>default</ows:Identifier></Style>',
        b"<Style><ows:Identifier>plain</ows:Identifier>"
        b'<LegendURL format="image/png" '
        b'xlink:href="https://geo.example.org/legend/plain.png"/></Style>'
        b'<Style isDefault="true"><ows:Identifier>default</ows:Identifier>'
        b'<LegendURL format="image/png" '
        b'xlink:href="https://geo.example.org/legend/default.png"/></Style>',
    )
    _server_connection(store, cache, url=WMTS_ADDRESS, kind="wmts", body=two_styles)
    r = await _preview_access(client, layers="colour")
    assert r.status_code == 200
    assert r.json()["legends"] == [_preview_legend("colour", 1)]
    r = await _follow(client, r.json()["tiles"])
    assert r.status_code == 200
    assert upstream.requests[-1].url.path.startswith("/wmts/colour/default/")
    for n, legend in ((0, "plain"), (1, "default")):
        r = await _follow(client, _preview_legend("colour", n))
        assert r.status_code == 200
        assert str(upstream.requests[-1].url) == (
            f"https://geo.example.org/legend/{legend}.png"
        )
    # The style that is not the default, chosen.
    r = await _preview_access(client, layers="colour", styles="plain")
    assert r.json()["legends"] == [_preview_legend("colour", 0)]
    r = await _follow(client, r.json()["tiles"])
    assert r.status_code == 200
    assert upstream.requests[-1].url.path.startswith("/wmts/colour/plain/")


async def test_preview_names_stay_query_values(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """A name holding "{x}", "&" or "#" disturbs neither the tile template
    nor the query: it reaches the service as the name."""
    odd = "a{x}&b=c#d"
    caps = WMS_CAPS.replace(
        b"<Name>nw_dop_cir</Name>", f"<Name>{odd}</Name>".replace("&", "&amp;").encode()
    )
    _server_connection(store, cache, body=caps)
    r = await _preview_access(client, layers=odd)
    assert r.status_code == 200
    tiles = r.json()["tiles"]
    assert tiles.count("{x}") == 1
    assert urlsplit(tiles).fragment == ""
    assert _query(tiles)["layers"] == odd
    r = await _follow(client, tiles)
    assert r.status_code == 200
    assert upstream.params()["LAYERS"] == odd


async def test_preview_no_longer_offered(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _server_connection(store, cache)
    r = await _preview_access(client, layers="gone")
    assert r.status_code == 404
    assert r.json() == {"detail": "no_longer_offered"}
    r = await _preview_tile(client, query=_preview_signed("gone"))
    assert r.status_code == 404
    assert r.json() == {"detail": "no_longer_offered"}
    assert upstream.requests == []
    # A connection layer's state is not the preview's business.
    store.record_layer_state.assert_not_awaited()

    for error in (
        ServiceRefused("unreachable", detail="https://geo.example.org/?apikey=K1"),
        RuntimeError("broken at https://geo.example.org/?apikey=K1"),
    ):
        cache.error = error
        for r in (
            await _preview_access(client),
            await _preview_tile(client),
            await _preview_legend_get(client, "nw_dop_rgb", 0),
        ):
            assert r.status_code == 502
            assert r.json() == {"detail": "The service did not answer"}


async def test_preview_newer_version_reloads_connection(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    old = _record(url=XYZ_A, kind="xyz", version=1)
    new = _record(url=XYZ_B, kind="xyz", version=2)
    cache.describe(old)
    cache.describe(new)
    store.cached_connections[CONN] = old
    store.connections[CONN] = new
    r = await _preview_tile(client, query=_preview_signed("", version=2))
    assert r.status_code == 200
    assert store.connection.await_args_list == [
        ((CONN,), {}),
        ((CONN,), {"fresh": True}),
    ]
    assert str(upstream.requests[-1].url) == "https://b.example.org/tiles/3/2/5.png"
    # An older signature is served from the newest row.
    store.connection.reset_mock()
    r = await _preview_tile(client, query=_preview_signed("", version=1))
    assert r.status_code == 200
    store.connection.assert_awaited_once_with(CONN)
    assert str(upstream.requests[-1].url) == "https://b.example.org/tiles/3/2/5.png"


async def test_preview_proxy_like_the_layer_proxy(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """The preview tile goes through the layer tile's forwarding: the
    sign-in, the checked image type, neutral errors and what counts for the
    connection's status."""
    auth = UpstreamAuth(kind="api_key", host="geo.example.org", key="K1")
    _server_connection(store, cache, auth=auth)
    r = await _preview_tile(client)
    assert r.status_code == 200
    assert upstream.params()["APIKEY"] == "K1"
    store.report.assert_awaited_once_with(CONN, outcome="ok", upstream_status=200)

    # Outside the service's coverage: no failure of the connection.
    store.report.reset_mock()
    for status in (404, 204):

        def outside(request: httpx.Request, s: int = status) -> httpx.Response:
            return httpx.Response(s)

        upstream.answer = outside
        assert (await _preview_tile(client)).status_code >= 400
    store.report.assert_not_awaited()

    upstream.answer = lambda request: httpx.Response(
        500,
        headers={"Content-Type": "text/plain"},
        content=f"broken at {request.url}".encode(),
    )
    r = await _preview_tile(client)
    assert r.status_code == 502
    assert r.json() == {"detail": "The service did not answer"}
    assert "geo.example.org" not in r.text
    assert "K1" not in r.text
    store.report.assert_awaited_once_with(
        CONN, outcome="upstream_error", upstream_status=500
    )

    upstream.answer = lambda request: httpx.Response(
        200, headers={"Content-Type": "text/html"}, content=b"<html/>"
    )
    assert (await _preview_tile(client)).status_code == 502

    store.connection.reset_mock()
    for z, x, y in ((3, 8, 0), (3, 0, 8), (25, 0, 0), (-1, 0, 0)):
        assert (await _preview_tile(client, z, x, y)).status_code == 400, (z, x, y)
    store.connection.assert_not_awaited()


async def test_preview_metrics(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = MagicMock()
    monkeypatch.setattr(gateway, "gateway_metrics", metrics)
    _server_connection(store, cache)

    r = await _preview_access(client)
    assert r.status_code == 200
    metrics.record.assert_called_once()
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
        "access",
        "ok",
        200,
    )
    assert kwargs["connection_id"] == CONN
    assert kwargs["layer_id"] is None
    assert kwargs["organization"] == str(ORG)
    assert kwargs["kind"] == "wms"
    assert kwargs["bytes_sent"] == len(r.content)

    for request in (
        _preview_tile(client),
        _preview_legend_get(client, "nw_dop_rgb", 0),
    ):
        metrics.reset_mock()
        r = await request
        assert r.status_code == 200
        metrics.record.assert_called_once()
        kwargs = metrics.record.call_args.kwargs
        assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
            "preview",
            "ok",
            200,
        )
        assert kwargs["connection_id"] == CONN
        assert kwargs["organization"] == str(ORG)
        assert kwargs["bytes_sent"] == len(PNG)
        assert kwargs["upstream_seconds"] is not None

    metrics.reset_mock()
    r = await _preview_tile(client, query=_preview_signed(exp=EPOCH))
    assert r.status_code == 403
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
        "preview",
        "refused",
        403,
    )

    metrics.reset_mock()
    assert (await _preview_access(client, COLLEAGUE)).status_code == 403
    kwargs = metrics.record.call_args.kwargs
    assert (kwargs["route"], kwargs["outcome"], kwargs["status"]) == (
        "access",
        "refused",
        403,
    )
    # A refused preview names its connection too.
    assert (kwargs["connection_id"], kwargs["organization"]) == (CONN, str(ORG))
    assert kwargs["kind"] == "wms"
    for record in (_record(delivery="browser"), _record(kind="wfs")):
        metrics.reset_mock()
        store.add_connection(record)
        assert (await _preview_access(client)).status_code == 404
        kwargs = metrics.record.call_args.kwargs
        assert (kwargs["connection_id"], kwargs["organization"]) == (CONN, str(ORG))
        assert kwargs["kind"] == record.kind


# --- private hosts --------------------------------------------------------------


class _FakeStream(httpcore.AsyncNetworkStream):
    """One plain http connection answering every request with a PNG, and a
    request for a ``.tif`` path with the whole ``tiff``."""

    def __init__(self, tiff: bytes = b"") -> None:
        self._pending: list[bytes] = []
        self._tiff = tiff

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._pending.pop(0) if self._pending else b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if buffer.startswith(b"GET "):
            path = buffer.split(b" ", 2)[1]
            body, kind = (
                (self._tiff, b"image/tiff")
                if path.endswith(b".tif")
                else (PNG, b"image/png")
            )
            self._pending.append(
                b"HTTP/1.1 200 OK\r\nContent-Type: %s\r\n"
                b"Content-Length: %d\r\n\r\n%s" % (kind, len(body), body)
            )

    async def aclose(self) -> None:
        pass


class _FakeNetwork(httpcore.AsyncNetworkBackend):
    """The sockets behind the pinned transport: records every address a
    connection is opened to."""

    def __init__(self, tiff: bytes = b"") -> None:
        self.opened: list[tuple[str, int]] = []
        self._tiff = tiff

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.opened.append((host, port))
        return _FakeStream(self._tiff)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise AssertionError("no unix sockets")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


async def test_raster_private_host_refused_for_connection(
    mock_ducklake_manager: MagicMock,
    mock_layer_service: MagicMock,
    store: FakeStore,
    tiffs: _Tiffs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connections reach only CONNECTION_PRIVATE_HOSTS beyond public
    addresses: a host listed only in RASTER_PRIVATE_HOSTS that resolves to a
    private address is refused by the client the app's lifespan builds, on
    the tile route, the inspect route and a COG's bounds, before any socket
    opens."""
    host = "intranet.example.org"
    network = _FakeNetwork(tiff=tiffs.small)
    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(name: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        if name == host:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
        return real_getaddrinfo(name, port, *args, **kwargs)

    class OnFakeSockets(UpstreamClient):
        def __init__(self, *, private_hosts: frozenset[str]) -> None:
            super().__init__(private_hosts=private_hosts, network_backend=network)

    cache = FakeCache()
    connection = _record(url=f"http://{host}/tiles/{{z}}/{{x}}/{{y}}.png", kind="xyz")
    cache.describe(connection)
    store.add(_layer(connection))
    cog = _record(url=f"http://{host}/cogs/dem.tif", kind="cog")
    store.add(_layer(cog, layer_id=OTHER_LAYER))
    store.published.add(OTHER_LAYER)

    async def idle() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(main, "UpstreamClient", OnFakeSockets)
    monkeypatch.setattr(main, "description_cache_for", lambda client: cache)
    monkeypatch.setattr(main, "start_subscriber", lambda: None)
    monkeypatch.setattr(main, "stop_subscriber", lambda: None)
    monkeypatch.setattr(main, "_clean_explorer_hourly", idle)
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(SECRETS_KEY))
    monkeypatch.setattr(settings, "RASTER_PRIVATE_HOSTS", host)
    monkeypatch.setattr(gateway, "_epoch", lambda: EPOCH)
    overrides: dict[Any, Any] = app.dependency_overrides
    monkeypatch.setitem(overrides, get_user_id, _user_from_header)
    monkeypatch.setitem(overrides, get_optional_user_id, _optional_user_from_header)

    async def run() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        async with main.lifespan(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as c:
                tile = await _tile(c)
                inspect = await c.post(
                    "/connections/inspect",
                    json={"url": f"http://{host}/wms", "delivery": "server"},
                    headers={"X-Test-User": str(MEMBER)},
                )
                bounds = await _bounds(c, None, layer_id=OTHER_LAYER)
                return tile, inspect, bounds

    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", "")
    tile, inspect, bounds = await run()
    assert tile.status_code == 502
    assert tile.json() == {"detail": "The service did not answer"}
    assert inspect.status_code == 200
    assert inspect.json()["state"] == "failed"
    assert inspect.json()["failure"] == "refused_address"
    assert bounds.json() == {"state": "failed", "bbox": None, "need": []}
    assert network.opened == []
    assert OTHER_LAYER not in store.extents

    monkeypatch.setattr(settings, "CONNECTION_PRIVATE_HOSTS", host)
    tile, _, bounds = await run()
    assert tile.status_code == 200
    assert tile.content == PNG
    assert network.opened[0] == ("10.0.0.5", 80)
    assert bounds.json()["bbox"] == pytest.approx(COG_BOX, abs=1e-6)
    assert store.extents[OTHER_LAYER] == pytest.approx(COG_BOX, abs=1e-6)


# --- credits -----------------------------------------------------------------------

# The layer's owner, of another organization than the connection's.
OWNER = UUID("44444444-4444-4444-4444-444444444444")


@pytest.fixture
def charged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """What the gateway counts for credits, with billing on: the arguments
    of each in-memory count (org, owner, layer, service, size, anonymous)."""
    counts: list[tuple[Any, ...]] = []
    monkeypatch.setattr(credit_metering.settings, "BILLING_ENABLED", True)
    monkeypatch.setattr(credit_metering, "_record", lambda *args: counts.append(args))
    return counts


def _owned_wms(store: FakeStore, cache: FakeCache, **record: Any) -> LayerConnection:
    """A server delivered WMS layer owned by OWNER of OTHER_ORG, on a
    connection of ORG."""
    connection = _record(**record)
    cache.describe(connection)
    return store.add(
        replace(_layer(connection), owner_id=OWNER, owner_organization_id=OTHER_ORG)
    )


async def test_layer_access_tiles_and_legends_count_for_the_owners_organization(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    charged: list[tuple[Any, ...]],
) -> None:
    _owned_wms(store, cache)
    access = await _access(client)
    assert access.status_code == 200
    assert (await _follow(client, access.json()["tiles"])).status_code == 200
    assert (await _follow(client, access.json()["legends"][0])).status_code == 200
    # To the layer and its owner's organization, as a collection's traffic
    # (its metadata included), not to the connection's organization. No
    # request here carries a token.
    to_owner = (str(OTHER_ORG), str(OWNER), LAYER, "connections")
    assert charged == [
        (*to_owner, len(access.content), True),
        (*to_owner, len(PNG), True),
        (*to_owner, len(PNG), True),
    ]


async def test_a_layer_without_an_owners_organization_counts_nothing(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    charged: list[tuple[Any, ...]],
) -> None:
    _server_wms(store, cache)
    assert (await _tile(client)).status_code == 200
    assert charged == []


async def test_preview_tiles_and_legends_count_for_the_organization_browsing(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    charged: list[tuple[Any, ...]],
) -> None:
    _server_connection(store, cache)
    access = await _preview_access(client, MEMBER)
    assert access.status_code == 200
    assert (await _follow(client, access.json()["tiles"])).status_code == 200
    assert (await _follow(client, access.json()["legends"][0])).status_code == 200
    # Only readers of the connection get preview paths, and a connection is
    # shared only inside its organization: the member's, with no layer.
    assert store.organizations[MEMBER] == ORG
    to_organization = (str(ORG), None, "none", "connections")
    assert charged == [
        (*to_organization, len(access.content), True),
        (*to_organization, len(PNG), True),
        (*to_organization, len(PNG), True),
    ]


async def test_refused_access_and_the_post_routes_count_nothing(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    charged: list[tuple[Any, ...]],
) -> None:
    _owned_wms(store, cache)
    # Not shared for public use; no reader of the connection.
    assert (await _access(client, None)).status_code == 403
    assert (await _preview_access(client, OUTSIDER)).status_code == 403
    # A POST counts for nothing, as a collection's.
    bounds = await client.post(
        f"/layers/{LAYER}/bounds",
        json={"documents": []},
        headers={"X-Test-User": str(MEMBER)},
    )
    assert bounds.status_code == 200
    assert charged == []


@pytest.mark.parametrize(
    "answer",
    [
        lambda request: httpx.Response(404),
        lambda request: httpx.Response(403),
        lambda request: httpx.Response(500),
        lambda request: httpx.Response(200, content=b"<html>not an image</html>"),
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
        lambda request: (_ for _ in ()).throw(httpx.ConnectError("down")),
    ],
)
async def test_a_failed_upstream_counts_nothing(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    charged: list[tuple[Any, ...]],
    answer: Callable[[httpx.Request], httpx.Response],
) -> None:
    _owned_wms(store, cache)
    upstream.answer = answer
    assert (await _tile(client)).status_code >= 400
    assert (await _preview_tile(client)).status_code >= 400
    assert charged == []


async def test_refused_requests_count_nothing(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    charged: list[tuple[Any, ...]],
) -> None:
    _owned_wms(store, cache)
    forged = {**_signed(), "sig": "A" * 43}
    assert (await _tile(client, query=forged)).status_code == 403
    assert (await _tile(client, 30, 0, 0)).status_code == 400
    legend = f"/layers/{LAYER}/proxy/legend/7"
    assert (await client.get(legend, params=_signed("layer-legend"))).status_code == 404
    assert charged == []


async def test_billing_off_counts_nothing(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(credit_metering.settings, "BILLING_ENABLED", False)
    monkeypatch.setattr(credit_metering, "_pending", {})
    _owned_wms(store, cache)
    assert (await _tile(client)).status_code == 200
    assert (await _preview_tile(client)).status_code == 200
    assert credit_metering._pending == {}


async def test_a_browser_delivered_layer_is_never_counted(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    charged: list[tuple[Any, ...]],
) -> None:
    # The browser loads it from the service: nothing reaches geoapi, and a
    # signed path for it is answered 404 without a request upstream.
    _owned_wms(store, cache, delivery="browser")
    assert (await _tile(client)).status_code == 404
    assert upstream.requests == []
    assert charged == []
