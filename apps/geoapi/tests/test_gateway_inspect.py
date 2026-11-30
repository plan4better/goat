"""geoapi's inspect route (server reads, the browser as courier, stored
sign-ins and stored descriptions) and its resolve route.

The connection store and the description cache are fakes; upstream services
answer through an ``httpx.MockTransport`` behind the gateway's real client.
"""

import asyncio
import base64
import threading
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient
from goatlib.connections.inspect import Described, for_storage, inspect_step
from goatlib.connections.limits import MAX_LAYERS, NAME_MAX_CHARS
from goatlib.connections.model import FetchedDocument, ServiceDescription
from goatlib.connections.ogc import capabilities_request_url
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from pydantic import SecretStr

from geoapi.config import settings
from geoapi.deps.auth import get_user_id
from geoapi.main import app, request_validation_exception_handler
from geoapi.routers import gateway
from geoapi.services import gateway_state
from geoapi.services.connection_store import ConnectionRecord, StoredDescription
from geoapi.services.description_cache import DescriptionCache, fetch_description

ADDRESS = "https://geo.example.org/geobasis/wms_nw_dop"
CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")
OTHER_CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a02")
ORG = UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b10")
EDITOR = UUID("11111111-1111-1111-1111-111111111111")
VIEWER = UUID("22222222-2222-2222-2222-222222222222")
STRANGER = UUID("33333333-3333-3333-3333-333333333333")
# A fixed key and clock make every signed legend path the same on every run.
SECRETS_KEY = base64.urlsafe_b64encode(b"0" * 32).decode()
EPOCH = 1_800_000_000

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

WFS_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
  <ows:ServiceIdentification><ows:Title>Parcels</ows:Title><ows:ServiceType>WFS</ows:ServiceType><ows:ServiceTypeVersion>2.0.0</ows:ServiceTypeVersion></ows:ServiceIdentification>
  <ows:OperationsMetadata>
    <ows:Operation name="GetFeature">
      <ows:DCP><ows:HTTP><ows:Get xlink:href="https://geo.example.org/geobasis/wms_nw_dop?"/></ows:HTTP></ows:DCP>
    </ows:Operation>
  </ows:OperationsMetadata>
  <wfs:FeatureTypeList>
    <wfs:FeatureType><wfs:Name>Flurstueck</wfs:Name><wfs:Title>Parcel</wfs:Title><wfs:DefaultCRS>urn:ogc:def:crs:EPSG::25832</wfs:DefaultCRS></wfs:FeatureType>
  </wfs:FeatureTypeList>
</wfs:WFS_Capabilities>
"""


def _latin1_caps(prolog: str) -> bytes:
    """WMS capabilities in ISO-8859-1 whose one layer is titled "Flurstücke"."""
    text = (
        WMS_CAPS.decode()
        .replace('<?xml version="1.0" encoding="UTF-8"?>', prolog)
        .replace("<Title>DOP colour</Title>", "<Title>Flurstücke</Title>")
    )
    return text.encode("iso-8859-1")


WMTS_ADDRESS = "https://geo.example.org/wmts"
# Echoes the key K1 the request carried in every place a service can.
WMTS_CAPS_WITH_KEY = b"""<?xml version="1.0" encoding="UTF-8"?>
<Capabilities version="1.0.0" xmlns="http://www.opengis.net/wmts/1.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
  <ows:ServiceIdentification><ows:Title>Tiles</ows:Title></ows:ServiceIdentification>
  <ows:OperationsMetadata>
    <ows:Operation name="GetTile"><ows:DCP><ows:HTTP><ows:Get xlink:href="https://geo.example.org/wmts?apikey=K1&amp;"><ows:Constraint name="GetEncoding"><ows:AllowedValues><ows:Value>KVP</ows:Value></ows:AllowedValues></ows:Constraint></ows:Get></ows:HTTP></ows:DCP></ows:Operation>
  </ows:OperationsMetadata>
  <Contents>
    <Layer>
      <ows:Title>Colour</ows:Title>
      <ows:Abstract>Opened with the key K1</ows:Abstract>
      <ows:WGS84BoundingBox><ows:LowerCorner>5.5 47.2</ows:LowerCorner><ows:UpperCorner>15.5 55.1</ows:UpperCorner></ows:WGS84BoundingBox>
      <ows:Identifier>colour</ows:Identifier>
      <Style isDefault="true"><ows:Identifier>default</ows:Identifier><LegendURL format="image/png" xlink:href="https://geo.example.org/legend/colour.png?apikey=K1"/></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>GLOBAL_WEBMERCATOR</TileMatrixSet></TileMatrixSetLink>
      <ResourceURL format="image/png" resourceType="tile" template="https://geo.example.org/wmts/colour/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png?apikey=K1"/>
    </Layer>
    <TileMatrixSet>
      <ows:Identifier>GLOBAL_WEBMERCATOR</ows:Identifier>
      <ows:SupportedCRS>urn:ogc:def:crs:EPSG::3857</ows:SupportedCRS>
      <WellKnownScaleSet>urn:ogc:def:wkss:OGC:1.0:GoogleMapsCompatible</WellKnownScaleSet>
      <TileMatrix><ows:Identifier>0</ows:Identifier><ScaleDenominator>559082264.0287178</ScaleDenominator><TopLeftCorner>-20037508.3428 20037508.3428</TopLeftCorner><TileWidth>256</TileWidth><TileHeight>256</TileHeight><MatrixWidth>1</MatrixWidth><MatrixHeight>1</MatrixHeight></TileMatrix>
    </TileMatrixSet>
  </Contents>
</Capabilities>
"""

CAPS_URL = capabilities_request_url(ADDRESS)


def _second_url() -> str:
    """The URL the engine asks for once the WMS capabilities are in: the
    WFS capabilities of the same address."""
    step = inspect_step(
        ADDRESS,
        kind=None,
        documents={CAPS_URL: FetchedDocument(url=CAPS_URL, status=200, body=WMS_CAPS)},
    )
    assert not isinstance(step, Described)
    return step.urls[0]


WFS_CAPS_URL = _second_url()


def _engine_description(address: str = ADDRESS) -> ServiceDescription:
    """What the engine reads from the WMS and WFS capabilities above."""
    documents: dict[str, FetchedDocument] = {}
    while True:
        step = inspect_step(address, kind="wms", documents=documents)
        if isinstance(step, Described):
            return step.description
        for url in step.urls:
            wfs = "SERVICE=WFS" in url
            documents[url] = FetchedDocument(
                url=url, status=200, body=WFS_CAPS if wfs else WMS_CAPS
            )


class Upstream:
    """Answers WMS capabilities, WFS capabilities for SERVICE=WFS, or what
    ``answer`` says; every request recorded."""

    def __init__(self) -> None:
        self.answer: Callable[[httpx.Request], httpx.Response] | None = None
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.answer is not None:
            return self.answer(request)
        params = {k.upper(): v for k, v in parse_qsl(urlsplit(str(request.url)).query)}
        body = WFS_CAPS if params.get("SERVICE", "").upper() == "WFS" else WMS_CAPS
        return httpx.Response(
            200, headers={"Content-Type": "application/xml"}, content=body
        )

    def hosts(self) -> set[str]:
        return {request.url.host for request in self.requests}


def _down(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused")


class FakeStore:
    """The connection store: rows, roles and stored descriptions in memory."""

    def __init__(self) -> None:
        self.records: dict[UUID, ConnectionRecord] = {}
        self.roles: dict[tuple[UUID, UUID], str] = {}
        self.stored: dict[UUID, StoredDescription] = {}
        self.store_description = AsyncMock(return_value=True)
        self.report = AsyncMock()
        self.stored_description = AsyncMock(side_effect=self.stored.get)
        self.connection_calls: list[tuple[UUID, bool]] = []

    async def connection(
        self, connection_id: UUID, *, fresh: bool = False
    ) -> ConnectionRecord | None:
        self.connection_calls.append((connection_id, fresh))
        return self.records.get(connection_id)

    async def can(self, connection_id: UUID, user_id: UUID | None, action: str) -> bool:
        role = self.roles.get((connection_id, user_id)) if user_id else None
        return role == "editor" or (role == "viewer" and action == "read")

    def add(self, record: ConnectionRecord) -> ConnectionRecord:
        self.records[record.id] = record
        self.roles[(record.id, EDITOR)] = "editor"
        self.roles[(record.id, VIEWER)] = "viewer"
        return record


def _record(
    *,
    connection_id: UUID = CONN,
    url: str = ADDRESS,
    kind: str = "wms",
    delivery: str = "browser",
    auth: UpstreamAuth | None = None,
) -> ConnectionRecord:
    host = urlsplit(url).hostname or ""
    return ConnectionRecord(
        id=connection_id,
        kind=kind,
        url=url,
        delivery=delivery,
        allow_public=False,
        status="ok",
        organization_id=ORG,
        deleted=False,
        auth=auth or UpstreamAuth(kind="none", host=host),
        config={},
        version=1,
    )


BASIC = UpstreamAuth(
    kind="basic", host="geo.example.org", username="reader", password="pw-s3cr3t"
)
BASIC_HEADER = "Basic " + base64.b64encode(b"reader:pw-s3cr3t").decode()
KEY_K1 = UpstreamAuth(kind="api_key", host="geo.example.org", key="K1")


def _stored(age: timedelta, address: str = ADDRESS) -> StoredDescription:
    return StoredDescription(
        description=for_storage(_engine_description(address), secrets=[]),
        described_at=datetime.now(UTC) - age,
        current=True,
    )


class FakeCache:
    def __init__(self) -> None:
        self.refresh = AsyncMock()


async def _user_from_header(request: Request) -> UUID:
    return UUID(request.headers["X-Test-User"])


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    monkeypatch.setattr(gateway, "connection_store", fake)
    return fake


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
    gateway._fetching.clear()
    gateway._refreshing.clear()
    app.dependency_overrides[get_user_id] = _user_from_header
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_user_id, None)
    gateway._fetching.clear()
    gateway._refreshing.clear()


async def _inspect(
    client: httpx.AsyncClient, user: UUID = EDITOR, **body: Any
) -> httpx.Response:
    body.setdefault("url", ADDRESS)
    return await client.post(
        "/connections/inspect", json=body, headers={"X-Test-User": str(user)}
    )


async def _resolve(
    client: httpx.AsyncClient, description: dict[str, Any], resources: list[Any]
) -> httpx.Response:
    return await client.post(
        "/connections/resolve",
        json={"description": description, "resources": resources},
        headers={"X-Test-User": str(EDITOR)},
    )


def _doc(
    url: str,
    body: bytes | None = None,
    *,
    status: int | None = 200,
    content_type: str | None = "text/xml",
    failure: str | None = None,
) -> dict[str, Any]:
    if failure is not None:
        return {"url": url, "failure": failure}
    return {
        "url": url,
        "status": status,
        "body_base64": base64.b64encode(body).decode() if body is not None else None,
        "content_type": content_type,
    }


async def _background_done() -> None:
    for _ in range(200):
        if not gateway._refreshing:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the background refresh did not end")


# --- sign-in and server reads ------------------------------------------------


async def test_inspect_needs_sign_in_user(client: httpx.AsyncClient) -> None:
    app.dependency_overrides.pop(get_user_id, None)
    r = await client.post("/connections/inspect", json={"url": ADDRESS})
    assert r.status_code == 401
    r = await client.post(
        "/connections/resolve", json={"description": {}, "resources": [{}]}
    )
    assert r.status_code == 401


async def test_server_reads_the_service(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    r = await _inspect(client)
    assert r.status_code == 200
    result = r.json()
    assert result["state"] == "described"
    assert result["fetched_by"] == "server"
    assert result["described_at"] is not None
    assert result["probe_url"] == CAPS_URL
    names = [layer["name"] for layer in result["description"]["layers"]]
    assert names == ["nw_dop_rgb", "nw_dop_cir"]
    # Browser form: what the map loads for a layer.
    assert result["description"]["layers"][0]["browser"]["template"]
    assert [str(request.url) for request in upstream.requests] == [
        CAPS_URL,
        WFS_CAPS_URL,
    ]


async def test_html_page_not_a_service(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    upstream.answer = lambda request: httpx.Response(
        200, headers={"Content-Type": "text/html"}, content=b"<html>Hello</html>"
    )
    r = await _inspect(client)
    assert r.status_code == 200
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "unrecognised"


async def test_invalid_address(client: httpx.AsyncClient, upstream: Upstream) -> None:
    r = await _inspect(client, url="ftp://geo.example.org/wms")
    assert r.status_code == 200
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "invalid"
    assert upstream.requests == []


async def test_direct_address_probe_is_tile_zero(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    r = await _inspect(client, url="https://{s}.tile.example.org/{z}/{x}/{y}.png")
    assert r.json()["state"] == "described"
    assert r.json()["probe_url"] == "https://a.tile.example.org/0/0/0.png"
    assert upstream.requests == []


async def test_subdomain_list_address_is_described_and_probed_on_its_first_entry(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    template = "https://{switch:t0,t1}.tile.example.org/{z}/{x}/{-y}.png"
    r = await _inspect(client, url=template)
    assert r.json()["state"] == "described"
    assert r.json()["description"]["address"] == template
    assert r.json()["probe_url"] == "https://t0.tile.example.org/0/0/0.png"
    assert upstream.requests == []


async def test_refused_sign_in(client: httpx.AsyncClient, upstream: Upstream) -> None:
    upstream.answer = lambda request: httpx.Response(401)
    r = await _inspect(
        client, auth_kind="basic", username="reader", password="pw-s3cr3t"
    )
    assert r.status_code == 200
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "refused_sign_in"
    assert r.json()["upstream_status"] == 401
    assert "pw-s3cr3t" not in r.text
    assert upstream.requests[0].headers["Authorization"] == BASIC_HEADER


async def test_browser_delivery_with_sign_in_refused(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    r = await _inspect(
        client,
        auth_kind="basic",
        username="reader",
        password="pw-s3cr3t",
        delivery="browser",
    )
    assert r.status_code == 400
    assert "pw-s3cr3t" not in r.text
    assert upstream.requests == []


async def test_missing_field_no_echo(client: httpx.AsyncClient) -> None:
    for body in (
        {"auth_kind": "basic", "username": "reader", "password": "pw-s3cr3t"},
        {"url": ADDRESS, "kind": "nope", "password": "pw-s3cr3t"},
        {"url": ADDRESS, "auth_kind": "api_key", "key": "pw-s3cr3t", "documents": 3},
    ):
        r = await client.post(
            "/connections/inspect", json=body, headers={"X-Test-User": str(EDITOR)}
        )
        assert r.status_code == 422
        assert "pw-s3cr3t" not in r.text
    # Not JSON at all: the parser's error would quote the text.
    r = await client.post(
        "/connections/inspect",
        content=b'{"url": "x", "password": "pw-s3cr3t"',
        headers={"X-Test-User": str(EDITOR), "Content-Type": "application/json"},
    )
    assert r.status_code == 422
    assert "pw-s3cr3t" not in r.text


async def test_route_answers_422_without_input_on_its_own() -> None:
    """The route builds its 422 without values, whatever handler the app
    has."""
    bare = FastAPI()
    bare.include_router(gateway.router)
    bare.dependency_overrides[get_user_id] = _user_from_header
    transport = httpx.ASGITransport(app=bare)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/connections/inspect",
            json={"auth_kind": "basic", "password": "pw-s3cr3t"},
            headers={"X-Test-User": str(EDITOR)},
        )
    assert r.status_code == 422
    assert "pw-s3cr3t" not in r.text
    assert r.json()["detail"][0]["loc"] == ["body", "url"]


async def test_validation_handler_strips_input_under_root_path() -> None:
    errors = [
        {
            "type": "missing",
            "loc": ("body", "url"),
            "msg": "Field required",
            "input": {"password": "pw-s3cr3t"},
            "ctx": {"error": "pw-s3cr3t"},
        }
    ]

    def request(path: str, root_path: str) -> Request:
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": path,
                "root_path": root_path,
                "headers": [],
                "query_string": b"",
            }
        )

    for path, root_path in (
        ("/connections/inspect", ""),
        ("/geoapi/connections/inspect", "/geoapi"),
    ):
        response = await request_validation_exception_handler(
            request(path, root_path), RequestValidationError(errors)
        )
        assert response.status_code == 422
        assert b"pw-s3cr3t" not in response.body
        assert b"Field required" in response.body
    # Any other route keeps FastAPI's own answer.
    response = await request_validation_exception_handler(
        request("/collections/x/items", ""), RequestValidationError(errors)
    )
    assert b"pw-s3cr3t" in response.body


async def test_rate_limited(client: httpx.AsyncClient) -> None:
    for _ in range(gateway.INSPECT_PER_MINUTE):
        assert (await _inspect(client)).status_code == 200
    r = await _inspect(client)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1
    assert (await _inspect(client, user=VIEWER)).status_code == 200


async def test_resolve_body_cap(client: httpx.AsyncClient) -> None:
    big = b"x" * (gateway.RESOLVE_MAX_BODY + 1)
    r = await client.post(
        "/connections/resolve",
        content=big,
        headers={"X-Test-User": str(EDITOR), "Content-Type": "application/json"},
    )
    assert r.status_code == 413


# --- the courier --------------------------------------------------------------


async def test_courier_round(client: httpx.AsyncClient, upstream: Upstream) -> None:
    upstream.answer = _down
    r = await _inspect(client)
    assert r.json()["state"] == "need_documents"
    assert r.json()["need"] == [CAPS_URL]

    caps = _doc(CAPS_URL, WMS_CAPS)
    r = await _inspect(client, documents=[caps])
    assert r.json()["state"] == "need_documents"
    assert r.json()["need"] == [WFS_CAPS_URL]
    assert WFS_CAPS_URL == ADDRESS + "?SERVICE=WFS&REQUEST=GetCapabilities"

    r = await _inspect(client, documents=[caps, _doc(WFS_CAPS_URL, failure="network")])
    result = r.json()
    assert result["state"] == "described"
    assert result["fetched_by"] == "browser"
    assert [layer["name"] for layer in result["description"]["layers"]] == [
        "nw_dop_rgb",
        "nw_dop_cir",
    ]


async def test_courier_never_with_sign_in(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    upstream.answer = _down
    sign_in: dict[str, Any] = {
        "auth_kind": "basic",
        "username": "reader",
        "password": "pw-s3cr3t",
    }
    r = await _inspect(client, **sign_in)
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "unreachable"
    assert r.json()["need"] == []
    # A posted document is not used either.
    r = await _inspect(client, documents=[_doc(CAPS_URL, WMS_CAPS)], **sign_in)
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "unreachable"


async def test_courier_never_while_browsing_a_server_delivered_connection(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server"))
    upstream.answer = _down
    for user, delivery in ((VIEWER, None), (EDITOR, "browser")):
        body: dict[str, Any] = {"documents": [_doc(CAPS_URL, WMS_CAPS)]}
        if delivery is not None:
            body["delivery"] = delivery
        r = await _inspect(client, user=user, connection_id=str(CONN), **body)
        assert r.json()["state"] == "failed"
        assert r.json()["failure"] == "unreachable"
    store.store_description.assert_not_awaited()


async def test_courier_in_the_edit_flow_of_a_server_delivered_connection(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    """An editor moving a connection to an address only browsers reach: the
    edit flow never stores, so the courier may run for browser delivery."""
    store.add(_record(delivery="server"))
    upstream.answer = _down
    other = "https://geo.example.org/geobasis/other"
    r = await _inspect(client, connection_id=str(CONN), url=other, delivery="browser")
    assert r.json()["state"] == "need_documents"
    assert r.json()["need"] == [capabilities_request_url(other)]
    # Server delivery for the same address: no courier.
    r = await _inspect(client, connection_id=str(CONN), url=other)
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "unreachable"
    store.store_description.assert_not_awaited()


async def test_courier_document_for_unrequested_url_ignored(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    upstream.answer = _down
    r = await _inspect(
        client, documents=[_doc("https://evil.example.com/caps.xml", WMS_CAPS)]
    )
    assert r.json()["state"] == "need_documents"
    assert r.json()["need"] == [CAPS_URL]
    assert "evil.example.com" not in upstream.hosts()


async def test_courier_document_naming_another_host_is_not_followed(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    upstream.answer = _down
    caps = WMS_CAPS.replace(
        b"https://geo.example.org/geobasis/wms_nw_dop?",
        b"https://evil.example.com/wms?",
    )
    r = await _inspect(client, documents=[_doc(CAPS_URL, caps)])
    assert r.json()["state"] == "need_documents"
    assert r.json()["need"] == [WFS_CAPS_URL]
    assert upstream.hosts() == {"geo.example.org"}


async def test_courier_document_with_dtd_subset(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    caps = WMS_CAPS.replace(
        b"<WMS_Capabilities ",
        b"<!DOCTYPE WMS_Capabilities [ not a declaration ]>\n<WMS_Capabilities ",
        1,
    )
    r = await _inspect(client, documents=[_doc(CAPS_URL, caps)])
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "document_refused"
    assert upstream.requests == []


async def test_courier_document_of_50_mb(
    client: httpx.AsyncClient, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[object] = []
    monkeypatch.setattr(gateway, "inspect_step", lambda *a, **k: steps.append(a))
    body = "A" * (50 * 2**20 * 4 // 3)
    r = await _inspect(
        client, documents=[{"url": CAPS_URL, "status": 200, "body_base64": body}]
    )
    assert r.status_code == 413
    assert steps == []
    assert upstream.requests == []


async def test_courier_document_not_base64(client: httpx.AsyncClient) -> None:
    r = await _inspect(
        client, documents=[{"url": CAPS_URL, "status": 200, "body_base64": "%%%"}]
    )
    assert r.status_code == 422


async def test_courier_prolog_charset(client: httpx.AsyncClient) -> None:
    caps = _latin1_caps('<?xml version="1.0" encoding="ISO-8859-1"?>')
    r = await _inspect(
        client,
        documents=[
            _doc(CAPS_URL, caps, content_type="text/xml"),
            _doc(WFS_CAPS_URL, status=404),
        ],
    )
    assert r.json()["state"] == "described"
    assert r.json()["description"]["layers"][0]["title"] == "Flurstücke"


async def test_courier_content_type_charset(client: httpx.AsyncClient) -> None:
    caps = _latin1_caps('<?xml version="1.0"?>')
    r = await _inspect(
        client,
        documents=[
            _doc(CAPS_URL, caps, content_type="text/xml; charset=ISO-8859-1"),
            _doc(WFS_CAPS_URL, status=404),
        ],
    )
    assert r.json()["state"] == "described"
    assert r.json()["description"]["layers"][0]["title"] == "Flurstücke"


# --- stored sign-ins ----------------------------------------------------------


async def test_stored_secret_browse_as_viewer(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server", auth=BASIC))
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN))
    assert r.status_code == 200
    assert r.json()["state"] == "described"
    assert upstream.requests
    assert all(r.headers["Authorization"] == BASIC_HEADER for r in upstream.requests)
    assert "pw-s3cr3t" not in r.text
    # Read fresh, so an address changed a moment ago counts.
    assert store.connection_calls == [(CONN, True)]


async def test_stranger_and_unknown_connection(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server", auth=BASIC))
    r = await _inspect(client, user=STRANGER, connection_id=str(CONN))
    assert r.status_code == 403
    # The wrong kind too: a stranger learns nothing, not even the kind.
    r = await _inspect(client, user=STRANGER, connection_id=str(CONN), kind="wmts")
    assert r.status_code == 403
    r = await _inspect(client, connection_id=str(OTHER_CONN))
    assert r.status_code == 404
    assert upstream.requests == []


async def test_stored_secret_other_url_viewer_403(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server", auth=BASIC))
    r = await _inspect(
        client,
        user=VIEWER,
        connection_id=str(CONN),
        url="https://geo.example.org/geobasis/other",
    )
    assert r.status_code == 403
    # The same address with a typed sign-in is the edit flow too.
    r = await _inspect(
        client,
        user=VIEWER,
        connection_id=str(CONN),
        auth_kind="basic",
        username="reader",
        password="another",
    )
    assert r.status_code == 403
    assert upstream.requests == []


async def test_stored_secret_other_url_editor(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server", auth=BASIC))
    r = await _inspect(
        client, connection_id=str(CONN), url="https://geo.example.org/geobasis/other"
    )
    assert r.status_code == 200
    assert r.json()["state"] == "described"
    assert upstream.requests[0].headers["Authorization"] == BASIC_HEADER
    sent = len(upstream.requests)

    r = await _inspect(
        client, connection_id=str(CONN), url="https://other.example.com/wms"
    )
    assert r.status_code == 400
    assert len(upstream.requests) == sent
    assert "pw-s3cr3t" not in r.text

    # A sign-in typed again may go to another host.
    r = await _inspect(
        client,
        connection_id=str(CONN),
        url="https://other.example.com/wms",
        auth_kind="basic",
        username="reader",
        password="pw-n3w",
    )
    assert r.status_code == 200
    assert upstream.requests[-1].url.host == "other.example.com"
    expected = "Basic " + base64.b64encode(b"reader:pw-n3w").decode()
    assert upstream.requests[-1].headers["Authorization"] == expected


async def test_kind_must_match_the_connection(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record())
    r = await _inspect(client, connection_id=str(CONN), kind="wmts")
    assert r.status_code == 400
    assert upstream.requests == []


async def test_exception_report_detail(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server", auth=KEY_K1))
    report = (
        b'<?xml version="1.0"?><ServiceExceptionReport><ServiceException>'
        b"Layer x unknown (key K1)</ServiceException></ServiceExceptionReport>"
    )
    upstream.answer = lambda request: httpx.Response(
        200, headers={"Content-Type": "text/xml"}, content=report
    )
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN))
    result = r.json()
    assert result["state"] == "failed"
    assert result["failure"] == "unrecognised"
    assert "Layer x unknown" in result["detail"]
    assert "K1" not in r.text
    # The stored key went to the service.
    assert "apikey=K1" in str(upstream.requests[0].url)


async def test_server_delivery_description_scrubbed(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(url=WMTS_ADDRESS, kind="wmts", delivery="server", auth=KEY_K1))
    upstream.answer = lambda request: httpx.Response(
        200, headers={"Content-Type": "application/xml"}, content=WMTS_CAPS_WITH_KEY
    )
    r = await _inspect(client, user=VIEWER, url=WMTS_ADDRESS, connection_id=str(CONN))
    result = r.json()
    assert result["state"] == "described"
    assert "K1" not in r.text
    assert "apikey" not in r.text
    [layer] = result["description"]["layers"]
    assert layer["refusal"] is None
    legends = [style["legend_url"] for style in layer["styles"]]
    assert legends and all(url.startswith("/connections/") for url in legends)
    assert legends[0].startswith(f"/connections/{CONN}/preview/legend/colour/0?exp=")


async def test_no_legend_paths_before_a_connection_exists(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    upstream.answer = lambda request: httpx.Response(
        200, headers={"Content-Type": "application/xml"}, content=WMTS_CAPS_WITH_KEY
    )
    r = await _inspect(
        client,
        url=WMTS_ADDRESS,
        kind="wmts",
        auth_kind="api_key",
        key="K1",
    )
    result = r.json()
    assert result["state"] == "described"
    assert "K1" not in r.text
    assert result["description"]["layers"][0]["styles"][0]["legend_url"] is None


# --- the stored description ----------------------------------------------------


async def test_inspect_stores_after_server_read(
    client: httpx.AsyncClient, store: FakeStore
) -> None:
    record = store.add(_record())
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN))
    result = r.json()
    assert result["state"] == "described"
    assert result["fetched_by"] == "server"
    assert result["described_at"] is not None
    store.store_description.assert_awaited_once_with(record, _engine_description())


async def test_inspect_answers_from_stored_description(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore, cache: FakeCache
) -> None:
    store.add(_record())
    stored = store.stored[CONN] = _stored(timedelta(hours=1))
    for _ in range(25):
        r = await _inspect(client, user=VIEWER, connection_id=str(CONN))
        assert r.status_code == 200
    result = r.json()
    assert result["state"] == "described"
    assert result["fetched_by"] == "stored"
    assert datetime.fromisoformat(result["described_at"]) == stored.described_at
    assert [layer["name"] for layer in result["description"]["layers"]] == [
        "nw_dop_rgb",
        "nw_dop_cir",
    ]
    assert result["description"]["layers"][0]["browser"]["template"]
    assert upstream.requests == []
    store.store_description.assert_not_awaited()
    # Younger than a day: no background read either.
    assert gateway._refreshing == {}
    cache.refresh.assert_not_awaited()


async def test_inspect_refresh_true_fetches(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record())
    store.stored[CONN] = _stored(timedelta(hours=1))
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN), refresh=True)
    assert r.json()["fetched_by"] == "server"
    assert str(upstream.requests[0].url) == CAPS_URL
    store.store_description.assert_awaited_once()


async def test_old_description_served_and_refreshed_in_background(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore, cache: FakeCache
) -> None:
    store.add(_record())
    store.add(_record(connection_id=OTHER_CONN))
    store.stored[CONN] = _stored(timedelta(hours=25))
    store.stored[OTHER_CONN] = _stored(timedelta(hours=25))
    release = asyncio.Event()

    async def slow_refresh(connection: ConnectionRecord) -> ServiceDescription:
        await release.wait()
        return _engine_description()

    cache.refresh.side_effect = slow_refresh
    first, second = await asyncio.gather(
        _inspect(client, user=VIEWER, connection_id=str(CONN)),
        _inspect(client, user=EDITOR, connection_id=str(CONN)),
    )
    assert first.json()["fetched_by"] == "stored"
    assert second.json()["fetched_by"] == "stored"
    release.set()
    await _background_done()
    cache.refresh.assert_awaited_once()
    assert [call.args[0].id for call in cache.refresh.await_args_list] == [CONN]
    assert upstream.requests == []


async def test_courier_not_asked_when_stored(
    client: httpx.AsyncClient,
    upstream: Upstream,
    store: FakeStore,
    upstream_client: UpstreamClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fetch(connection: ConnectionRecord) -> ServiceDescription:
        return await fetch_description(connection, upstream_client)

    real_cache = DescriptionCache(
        fetch=fetch,
        load_stored=store.stored_description,
        store=store.store_description,
    )
    monkeypatch.setattr(gateway_state, "description_cache", real_cache)
    upstream.answer = _down
    store.add(_record())
    stored = store.stored[CONN] = _stored(timedelta(hours=30))

    r = await _inspect(client, user=VIEWER, connection_id=str(CONN))
    assert r.json()["state"] == "described"
    assert r.json()["fetched_by"] == "stored"
    await _background_done()
    # The background read failed without a word and wrote nothing.
    assert upstream.requests
    store.store_description.assert_not_awaited()
    assert store.stored[CONN] is stored

    r = await _inspect(client, user=VIEWER, connection_id=str(CONN), refresh=True)
    assert r.json()["state"] == "need_documents"
    assert r.json()["need"] == [CAPS_URL]


async def test_reader_courier_round_not_stored(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record())
    upstream.answer = _down
    documents = [_doc(CAPS_URL, WMS_CAPS), _doc(WFS_CAPS_URL, failure="network")]
    r = await _inspect(
        client, user=VIEWER, connection_id=str(CONN), documents=documents
    )
    assert r.json()["state"] == "described"
    assert r.json()["fetched_by"] == "browser"
    store.store_description.assert_not_awaited()

    r = await _inspect(
        client, user=EDITOR, connection_id=str(CONN), documents=documents
    )
    assert r.json()["fetched_by"] == "browser"
    store.store_description.assert_awaited_once()


async def test_edit_flow_never_stores(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record())
    store.stored[CONN] = _stored(timedelta(hours=1))
    r = await _inspect(
        client, connection_id=str(CONN), url="https://geo.example.org/geobasis/other"
    )
    assert r.json()["state"] == "described"
    assert r.json()["fetched_by"] == "server"
    r = await _inspect(
        client,
        connection_id=str(CONN),
        auth_kind="basic",
        username="reader",
        password="pw-s3cr3t",
    )
    assert r.json()["fetched_by"] == "server"
    assert upstream.requests[-1].headers["Authorization"] == BASIC_HEADER
    store.store_description.assert_not_awaited()
    store.stored_description.assert_not_awaited()


async def test_report_for_a_server_delivered_connection(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server", auth=BASIC))
    upstream.answer = lambda request: httpx.Response(401)
    await _inspect(client, user=VIEWER, connection_id=str(CONN))
    # Reading the capabilities: a refusal there may ask for the sign-in.
    store.report.assert_awaited_once_with(
        CONN, outcome="upstream_error", upstream_status=401, capabilities=True
    )
    store.add(_record(connection_id=OTHER_CONN))
    await _inspect(client, user=VIEWER, connection_id=str(OTHER_CONN))
    store.report.assert_awaited_once()


# --- metrics and traces ---------------------------------------------------------


async def test_metrics_recorded_once(
    client: httpx.AsyncClient, store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    metrics = MagicMock()
    monkeypatch.setattr(gateway, "gateway_metrics", metrics)
    store.add(_record())
    await _inspect(client, user=VIEWER, connection_id=str(CONN))
    metrics.record.assert_called_once()
    call = metrics.record.call_args.kwargs
    assert call["route"] == "inspect"
    assert call["organization"] == str(ORG)
    assert call["kind"] == "wms"
    assert call["outcome"] == "ok"
    assert call["status"] == 200
    assert call["connection_id"] == CONN
    assert call["upstream_seconds"] is not None

    metrics.reset_mock()
    r = await _inspect(client, user=STRANGER, connection_id=str(CONN))
    assert r.status_code == 403
    metrics.record.assert_called_once()
    assert metrics.record.call_args.kwargs["status"] == 403
    assert metrics.record.call_args.kwargs["organization"] == "none"

    metrics.reset_mock()
    await _resolve(client, {"kind": "wms"}, [{}])
    metrics.record.assert_called_once()
    assert metrics.record.call_args.kwargs["route"] == "resolve"
    assert metrics.record.call_args.kwargs["organization"] == "none"


async def test_no_upstream_error_reaches_a_span(
    upstream: Upstream,
    store: FakeStore,
    upstream_client: UpstreamClient,
    cache: FakeCache,
) -> None:
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    traced = FastAPI()
    traced.include_router(gateway.router)
    traced.dependency_overrides[get_user_id] = _user_from_header
    FastAPIInstrumentor.instrument_app(traced, tracer_provider=provider)
    store.add(_record(delivery="server", auth=KEY_K1))
    gateway._fetching.clear()

    def named(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    def unexpected(request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"broken while reading {request.url}")

    try:
        transport = httpx.ASGITransport(app=traced)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            for answer in (named, unexpected):
                upstream.answer = answer
                r = await _inspect(c, user=VIEWER, connection_id=str(CONN))
                assert r.status_code == 200
                assert r.json()["state"] == "failed"
                assert "K1" not in r.text
    finally:
        FastAPIInstrumentor.uninstrument_app(traced)
        gateway._fetching.clear()

    # The upstream requests carried the key, so the errors named it.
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


# --- resolve --------------------------------------------------------------------


async def _browser_description(client: httpx.AsyncClient) -> dict[str, Any]:
    r = await _inspect(client)
    assert r.json()["state"] == "described"
    description: dict[str, Any] = r.json()["description"]
    return description


async def test_resolve_combines_wms_layers(client: httpx.AsyncClient) -> None:
    description = await _browser_description(client)
    r = await _resolve(client, description, [{"layers": ["nw_dop_rgb", "nw_dop_cir"]}])
    assert r.status_code == 200
    [result] = r.json()["results"]
    assert result["offered"] is True
    assert "layers=nw_dop_rgb,nw_dop_cir" in result["url"]
    assert len(result["legend_urls"]) == 2
    assert result["styles"] == []
    assert result["resource"]["layers"] == ["nw_dop_rgb", "nw_dop_cir"]
    # Completed with the service's defaults, as the template was built.
    assert result["resource"]["styles"] == ["default", ""]
    assert result["resource"]["format"] == "image/png"

    r = await _resolve(client, description, [{"layers": ["nw_dop_rgb"]}])
    [result] = r.json()["results"]
    assert result["styles"] == [
        {
            "name": "default",
            "title": "Default",
            "legend_url": "https://geo.example.org/legend/day.png",
        },
        {
            "name": "night",
            "title": "Night",
            "legend_url": "https://geo.example.org/legend/night.png",
        },
    ]
    # A single pick resolves to the template the inspect answer carries.
    assert result["url"] == description["layers"][0]["browser"]["template"]


@pytest.mark.parametrize(
    ("limits", "size"),
    [({}, 512), ({"max_width": 256}, 256), ({"max_height": 400}, 256)],
)
async def test_resolve_names_the_size_its_template_asks_for(
    client: httpx.AsyncClient, limits: dict[str, int], size: int
) -> None:
    # The map draws each image at ``tile_size``: it is the size the template
    # asks for, or the map draws the images at another scale.
    description = {**await _browser_description(client), **limits}
    for names in (["nw_dop_rgb"], ["nw_dop_rgb", "nw_dop_cir"]):
        r = await _resolve(client, description, [{"layers": names}])
        [result] = r.json()["results"]
        assert result["offered"] is True
        assert result["tile_size"] == size
        query = dict(parse_qsl(urlsplit(result["url"]).query))
        assert (query["WIDTH"], query["HEIGHT"]) == (str(size), str(size))
    # The inspect answer's own template, for a single pick, says the same.
    if not limits:
        [layer, *_] = description["layers"]
        assert layer["browser"]["tile_size"] == 512
        assert "WIDTH=512&HEIGHT=512" in layer["browser"]["template"]


async def test_resolve_keeps_a_chosen_style(client: httpx.AsyncClient) -> None:
    description = await _browser_description(client)
    r = await _resolve(
        client, description, [{"layers": ["nw_dop_rgb"], "styles": ["night"]}]
    )
    [result] = r.json()["results"]
    assert "STYLES=night" in result["url"]
    assert result["legend_urls"] == ["https://geo.example.org/legend/night.png"]
    assert result["resource"]["styles"] == ["night"]


async def test_resolve_offers_only_styles_a_layer_can_keep(
    client: httpx.AsyncClient,
) -> None:
    """The description comes from a browser: a style named longer than a
    layer keeps is left out and a longer title is cut, as the adapters do,
    so the offered styles never make adding the layer fail."""
    description = await _browser_description(client)
    layer = description["layers"][0]
    long_name = "n" * (NAME_MAX_CHARS + 1)
    layer["styles"] = [
        {"name": "night", "title": "T" * (NAME_MAX_CHARS + 45), "legend_url": None},
        {"name": long_name, "title": "Too long a name", "legend_url": None},
        {"name": "n" * NAME_MAX_CHARS, "title": None, "legend_url": None},
    ]
    r = await _resolve(client, description, [{"layers": [layer["name"]]}])
    assert r.status_code == 200
    [result] = r.json()["results"]
    assert result["styles"] == [
        {"name": "night", "title": "T" * NAME_MAX_CHARS, "legend_url": None},
        {"name": "n" * NAME_MAX_CHARS, "title": None, "legend_url": None},
    ]
    assert long_name not in r.text


def _two_layer_wmts() -> bytes:
    """WMTS capabilities without the key, offering the layer twice: as
    ``colour`` and as ``grey``."""
    caps = WMTS_CAPS_WITH_KEY.replace(b"apikey=K1&amp;", b"").replace(
        b"?apikey=K1", b""
    )
    start = caps.index(b"<Layer>")
    end = caps.index(b"</Layer>") + len(b"</Layer>")
    grey = caps[start:end].replace(b"colour", b"grey").replace(b"Colour", b"Grey")
    return caps[:end] + grey + caps[end:]


async def test_resolve_reads_only_the_named_layers(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    """The web posts only the layers its resources name: the adapters look
    up nothing else of a description, so the trimmed one resolves exactly
    as the whole one does."""
    wms = await _browser_description(client)
    wmts_caps = _two_layer_wmts()
    upstream.answer = lambda request: httpx.Response(
        200, headers={"Content-Type": "application/xml"}, content=wmts_caps
    )
    r = await _inspect(client, url=WMTS_ADDRESS, kind="wmts")
    assert r.json()["state"] == "described", r.text
    wmts = r.json()["description"]
    assert [layer["name"] for layer in wmts["layers"]] == ["colour", "grey"]
    # Addresses that are themselves the layer: a resource names nothing, so
    # the web posts them without layers.
    direct: list[dict[str, Any]] = []
    for url, kind in (
        ("https://tiles.example.org/{z}/{x}/{y}.png", "xyz"),
        ("https://files.example.org/data/ortho.tif", "cog"),
        ("https://tiles.example.org/wmts/ortho/{z}/{x}/{y}.png", "wmts"),
    ):
        r = await _inspect(client, url=url, kind=kind)
        assert r.json()["state"] == "described", r.text
        assert r.json()["description"]["direct"] is True
        direct.append(r.json()["description"])

    cases: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
        (wms, [{"layers": ["nw_dop_cir"]}]),
        (wms, [{"layers": ["nw_dop_rgb"], "styles": ["night"]}]),
        (wms, [{"layers": ["nw_dop_cir", "nw_dop_rgb"]}]),
        (wmts, [{"layer": "grey"}]),
        *((description, [{}]) for description in direct),
    ]
    for description, resources in cases:
        named = {
            name
            for resource in resources
            for name in [*resource.get("layers", []), resource.get("layer")]
            if name
        }
        trimmed = {
            **description,
            "layers": [
                layer for layer in description["layers"] if layer["name"] in named
            ],
        }
        whole = await _resolve(client, description, resources)
        cut = await _resolve(client, trimmed, resources)
        assert whole.status_code == cut.status_code == 200
        assert whole.json()["results"][0]["offered"] is True
        assert cut.json() == whole.json()


async def test_resolve_marks_vanished(client: httpx.AsyncClient) -> None:
    description = await _browser_description(client)
    r = await _resolve(
        client, description, [{"layers": ["nw_dop_rgb"]}, {"layers": ["gone"]}]
    )
    first, second = r.json()["results"]
    assert first["offered"] is True
    assert second["offered"] is False
    assert second["url"] is None
    assert second["legend_urls"] == []
    assert second["resource"] is None


async def test_resolve_never_lets_an_adapter_error_out(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = await _browser_description(client)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("broken at https://geo.example.org/wms?apikey=K1")

    monkeypatch.setattr(gateway, "resolve", broken)
    r = await _resolve(client, description, [{"layers": ["nw_dop_rgb"]}])
    assert r.status_code == 200
    assert r.json()["results"][0]["offered"] is False
    assert "K1" not in r.text


async def test_resolve_rejects_bad_resource(client: httpx.AsyncClient) -> None:
    description = await _browser_description(client)
    r = await _resolve(client, description, [{"layer": "nw_dop_rgb"}])
    assert r.status_code == 400
    assert "0" in r.json()["detail"]
    r = await _resolve(
        client, description, [{"layers": ["nw_dop_rgb"]}, {"layers": []}]
    )
    assert r.status_code == 400
    assert "1" in r.json()["detail"]
    r = await _resolve(client, {"kind": "wms", "title": "x"}, [{"layers": ["a"]}])
    assert r.status_code == 400


# --- courier documents: charsets, decoding, counting ---------------------------


# About 1 MiB that Python's punycode codec decodes in quadratic time (every
# byte after the last hyphen is a punycode digit): many seconds.
SLOW_PUNYCODE = b"a" * 10 + b"-" + b"z9" * 2**19


async def test_courier_charset_outside_the_allowlist_is_left_alone(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    threads: list[int] = []
    real = gateway._courier_body

    def recorded(body: bytes, content_type: str | None) -> bytes:
        threads.append(threading.get_ident())
        result = real(body, content_type)
        calls.append((body, result))
        return result

    monkeypatch.setattr(gateway, "_courier_body", recorded)
    started = time.monotonic()
    r = await _inspect(
        client,
        documents=[
            _doc(CAPS_URL, SLOW_PUNYCODE, content_type="text/xml; charset=punycode")
        ],
    )
    assert time.monotonic() - started < 3
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "unrecognised"
    [(body, result)] = calls
    assert body == SLOW_PUNYCODE
    assert result is body
    # Decoded off the event loop, in the thread the step runs in.
    assert threads != [threading.get_ident()]


async def test_unnamed_courier_document_is_never_decoded(
    client: httpx.AsyncClient, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    converted: list[str] = []
    transcoded: list[bytes] = []
    real_document = gateway._courier_document

    def recorded_document(document: Any) -> FetchedDocument:
        converted.append(document.url)
        return real_document(document)

    def recorded_body(body: bytes, content_type: str | None) -> bytes:
        transcoded.append(body)
        return body

    monkeypatch.setattr(gateway, "_courier_document", recorded_document)
    monkeypatch.setattr(gateway, "_courier_body", recorded_body)
    upstream.answer = _down
    r = await _inspect(
        client,
        documents=[
            _doc(
                "https://evil.example.com/caps.xml",
                SLOW_PUNYCODE,
                content_type="text/xml; charset=punycode",
            )
        ],
    )
    assert r.json()["state"] == "need_documents"
    assert converted == []
    assert transcoded == []


async def test_courier_only_requests_are_rate_limited(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    documents = [_doc(CAPS_URL, WMS_CAPS), _doc(WFS_CAPS_URL, failure="network")]
    for _ in range(gateway.INSPECT_PER_MINUTE):
        r = await _inspect(client, documents=documents)
        assert r.json()["fetched_by"] == "browser"
    assert upstream.requests == []
    r = await _inspect(client, documents=documents)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1


async def test_reader_posting_only_the_second_document(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    """The server reads the capabilities; the browser carries the WFS
    capabilities only."""
    store.add(_record())
    r = await _inspect(
        client,
        user=VIEWER,
        connection_id=str(CONN),
        documents=[_doc(WFS_CAPS_URL, WFS_CAPS)],
    )
    result = r.json()
    assert result["state"] == "described"
    assert result["fetched_by"] == "browser"
    assert result["description"]["also_wfs"]["count"] == 1
    assert [str(request.url) for request in upstream.requests] == [CAPS_URL]
    store.store_description.assert_not_awaited()


async def test_chunked_body_over_the_cap(client: httpx.AsyncClient) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(6):
            yield b"x" * 2**20

    r = await client.post(
        "/connections/resolve",
        content=chunks(),
        headers={"X-Test-User": str(EDITOR), "Content-Type": "application/json"},
    )
    assert r.status_code == 413


# --- sign-in kinds and readers ----------------------------------------------------


async def test_explicit_none_reads_without_the_stored_sign_in(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    store.add(_record(delivery="server", auth=BASIC))
    store.stored[CONN] = _stored(timedelta(hours=1))
    r = await _inspect(client, connection_id=str(CONN), auth_kind="none")
    result = r.json()
    assert result["state"] == "described"
    assert result["fetched_by"] == "server"
    # Without a sign-in the form is the browser's.
    assert result["description"]["layers"][0]["browser"]["template"]
    assert upstream.requests
    assert all("Authorization" not in request.headers for request in upstream.requests)
    store.stored_description.assert_not_awaited()
    store.store_description.assert_not_awaited()

    # It is the edit flow: a reader may not.
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN), auth_kind="none")
    assert r.status_code == 403

    # No sign-in is involved, so an address only browsers reach gets the courier.
    upstream.answer = _down
    r = await _inspect(client, connection_id=str(CONN), auth_kind="none")
    assert r.json()["state"] == "need_documents"
    assert r.json()["need"] == [CAPS_URL]


def _user_report(user: str) -> Callable[[httpx.Request], httpx.Response]:
    report = (
        '<?xml version="1.0"?><ServiceExceptionReport><ServiceException>'
        f"user {user} may not read layer x</ServiceException></ServiceExceptionReport>"
    ).encode()
    return lambda request: httpx.Response(
        200, headers={"Content-Type": "text/xml"}, content=report
    )


async def test_reader_never_sees_the_stored_user_name(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    named = UpstreamAuth(
        kind="basic", host="geo.example.org", username="mapuser", password="pw-s3cr3t"
    )
    store.add(_record(delivery="server", auth=named))
    upstream.answer = _user_report("mapuser")
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN))
    assert "may not read layer x" in r.json()["detail"]
    assert "mapuser" not in r.text
    r = await _inspect(client, user=EDITOR, connection_id=str(CONN))
    assert "user mapuser may not" in r.json()["detail"]

    # In a description's texts too.
    caps = WMS_CAPS.replace(
        b"<Title>Orthophotos</Title>", b"<Title>Maps for mapuser</Title>"
    )
    upstream.answer = lambda request: httpx.Response(
        200,
        headers={"Content-Type": "application/xml"},
        content=WFS_CAPS if "SERVICE=WFS" in str(request.url) else caps,
    )
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN), refresh=True)
    assert r.json()["state"] == "described"
    assert "mapuser" not in r.text


async def test_short_user_name_is_not_redacted(
    client: httpx.AsyncClient, upstream: Upstream, store: FakeStore
) -> None:
    short = UpstreamAuth(
        kind="basic", host="geo.example.org", username="ab", password="pw-s3cr3t"
    )
    store.add(_record(delivery="server", auth=short))
    upstream.answer = _user_report("ab")
    r = await _inspect(client, user=VIEWER, connection_id=str(CONN))
    assert "user ab may not" in r.json()["detail"]


# --- resolve bounds -------------------------------------------------------------


def _many_layers(count: int) -> dict[str, Any]:
    return {
        "kind": "wms",
        "address": ADDRESS,
        "title": "Many",
        "multiple": True,
        "mode": "live",
        "direct": False,
        "get_map_base": ADDRESS + "?",
        "layers": [{"name": f"l{i}", "title": f"l{i}"} for i in range(count)],
    }


async def test_resolve_near_the_cap_answers_quickly(client: httpx.AsyncClient) -> None:
    description = _many_layers(MAX_LAYERS)
    resources = [
        {"layers": [f"l{(start * 680 + j) % MAX_LAYERS}" for j in range(680)]}
        for start in range(500)
    ]
    body = {"description": description, "resources": resources}
    size = len(httpx.Request("POST", "http://test", json=body).content)
    assert 3 * 2**20 < size < gateway.RESOLVE_MAX_BODY
    started = time.monotonic()
    r = await _resolve(client, description, resources)
    assert r.status_code == 200
    assert len(r.json()["results"]) == 500
    assert time.monotonic() - started < 5


async def test_resolve_refuses_too_many_layers(client: httpx.AsyncClient) -> None:
    r = await _resolve(client, _many_layers(MAX_LAYERS + 1), [{"layers": ["l1"]}])
    assert r.status_code == 400


async def test_resolve_refuses_names_past_a_map_request(
    client: httpx.AsyncClient,
) -> None:
    description = _many_layers(10)
    r = await _resolve(
        client,
        description,
        [{"layers": ["l1"]}, {"layers": ["abcde"] * 1000}],
    )
    assert r.status_code == 400
    assert "1" in r.json()["detail"]
