"""geoapi's inspect route for an OGC services entry (one address, every
service of a server) and for vector tiles (TileJSON, PMTiles by byte ranges,
a tile template's sample tile), and the legends of an entry's services.

The connection store and the description cache are fakes; the upstream
services answer through an ``httpx.MockTransport`` behind the gateway's real
client, from goatlib's GeoServer and vector tile fixtures.
"""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import pytest
from fastapi import Request
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient
from goatlib.connections.inspect import (
    MAX_ROUNDS,
    Described,
    for_storage,
    from_storage,
    inspect_step,
)
from goatlib.connections.model import (
    FetchedDocument,
    Kind,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.ogcapi_tiles import TILESET_LISTS_MAX
from goatlib.connections.registry import adapter_for
from goatlib.connections.vector_tiles import RANGE_FRAGMENT, SAMPLE_TILE_MAX
from pydantic import SecretStr

from geoapi.config import settings
from geoapi.deps.auth import get_user_id
from geoapi.main import app
from geoapi.models.gateway import (
    _ENTRY_FIRST_ROUND,
    MAX_DOCUMENTS,
    CourierDocument,
    InspectRequest,
)
from geoapi.routers import gateway
from geoapi.services import gateway_state
from geoapi.services.connection_store import ConnectionRecord, StoredDescription
from geoapi.services.description_cache import fetch_description, range_request

FIXTURES = Path(__file__).parents[3] / (
    "packages/python/goatlib/tests/fixtures/connections"
)
ROOT = "https://geo.example.org/geoserver"
OWS = f"{ROOT}/ows"
GWC = f"{ROOT}/gwc/service/wmts"
TILES = f"{ROOT}/ogc/tiles/v1"
WFS_ADDRESS = f"{ROOT}/wfs"
PMTILES = "https://t.example.org/basiskarte.pmtiles"
TEMPLATE = "https://t.example.org/basis/{z}/{x}/{y}.pbf"

ENTRY = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a11")
WMS_CONNECTION = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a12")
VT_CONNECTION = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a13")
ORG = UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b10")
EDITOR = UUID("11111111-1111-1111-1111-111111111111")
VIEWER = UUID("22222222-2222-2222-2222-222222222222")
SECRETS_KEY = base64.urlsafe_b64encode(b"0" * 32).decode()
EPOCH = 1_800_000_000

BASIC = UpstreamAuth(
    kind="basic", host="geo.example.org", username="reader", password="pw-s3cr3t"
)
BASIC_HEADER = "Basic " + base64.b64encode(b"reader:pw-s3cr3t").decode()


def _caps(base: str, service: str) -> str:
    return f"{base}?SERVICE={service}&REQUEST=GetCapabilities"


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# The GeoServer of goatlib's fixtures, by URL as the engine asks for it.
GEOSERVER: dict[str, str] = {
    _caps(OWS, "WMS"): "ogc/wms-1.3.0.xml",
    _caps(OWS, "WMTS"): "ogc/gwc-wmts-1.0.0.xml",
    _caps(OWS, "WFS"): "ogc/wfs-2.0.0.xml",
    _caps(GWC, "WMTS"): "ogc/gwc-wmts-1.0.0.xml",
    f"{TILES}?f=json": "ogc/ogcapi-landing.json",
    f"{TILES}/conformance?f=json": "ogc/ogcapi-conformance.json",
    f"{TILES}/collections?f=json": "ogc/ogcapi-collections.json",
    f"{TILES}/collections/gebaeude/tiles?f=json": "ogc/ogcapi-tiles-vector.json",
    _caps(WFS_ADDRESS, "WFS"): "ogc/wfs-2.0.0.xml",
}


class Upstream:
    """The GeoServer, a PMTiles file answering byte ranges (206), the
    legends of the WMS; 404 for anything else. Every request recorded."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.sample: bytes | None = None
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused")
        url = str(request.url)
        if url in GEOSERVER:
            name = GEOSERVER[url]
            media = "application/json" if name.endswith(".json") else "text/xml"
            return httpx.Response(
                200, headers={"Content-Type": media}, content=_fixture(name)
            )
        if url == PMTILES:
            head = _fixture("vector_tiles/basiskarte.pmtiles.head")
            start, _, end = (
                request.headers["range"].removeprefix("bytes=").partition("-")
            )
            return httpx.Response(
                206,
                headers={"Content-Type": "application/octet-stream"},
                content=head[int(start) : int(end) + 1],
            )
        if (
            url.startswith("https://t.example.org/basis/14/")
            and self.sample is not None
        ):
            return httpx.Response(
                200,
                headers={"Content-Type": "application/x-protobuf"},
                content=self.sample,
            )
        if "GetLegendGraphic" in url:
            return httpx.Response(
                200, headers={"Content-Type": "image/png"}, content=b"\x89PNGlegend"
            )
        return httpx.Response(404, content=b"<html>no</html>")

    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]


def _record(
    connection_id: UUID,
    url: str,
    kind: str,
    *,
    delivery: str = "server",
    auth: UpstreamAuth | None = None,
    config: dict[str, Any] | None = None,
) -> ConnectionRecord:
    return ConnectionRecord(
        id=connection_id,
        kind=kind,
        url=url,
        delivery=delivery,
        allow_public=False,
        status="ok",
        organization_id=ORG,
        deleted=False,
        auth=auth or UpstreamAuth(kind="none", host=urlsplit(url).hostname or ""),
        config=config or {},
        version=1,
        entry_id=connection_id,
    )


class FakeStore:
    def __init__(self) -> None:
        self.records: dict[UUID, ConnectionRecord] = {}
        self.stored: dict[UUID, StoredDescription] = {}
        self.store_description = AsyncMock(return_value=True)
        self.report = AsyncMock()
        self.stored_description = AsyncMock(side_effect=self.stored.get)

    async def connection(
        self, connection_id: UUID, *, fresh: bool = False
    ) -> ConnectionRecord | None:
        return self.records.get(connection_id)

    async def can(self, connection_id: UUID, user_id: UUID | None, action: str) -> bool:
        if connection_id not in self.records:
            return False
        return user_id == EDITOR or (user_id == VIEWER and action == "read")

    def add(self, record: ConnectionRecord) -> ConnectionRecord:
        self.records[record.id] = record
        return record


class FakeCache:
    def __init__(self) -> None:
        self.refresh = AsyncMock()
        self.get = AsyncMock()


def _read(address: str, kind: Kind) -> ServiceDescription:
    """What the engine reads from the fixtures, as the route drives it."""
    upstream = Upstream()
    documents: dict[str, FetchedDocument] = {}
    for _ in range(MAX_ROUNDS + 1):
        step = inspect_step(address, kind=kind, documents=documents)
        if isinstance(step, Described):
            return step.description
        for url in step.urls:
            answer = upstream(httpx.Request("GET", url))
            documents[url] = FetchedDocument(
                url=url, status=answer.status_code, body=answer.content
            )
    raise AssertionError("no description")


ENTRY_CONFIG = {
    "offers": [
        {"kind": "wms", "url": OWS, "version": "1.3.0", "count": 24},
        {"kind": "wfs", "url": WFS_ADDRESS, "version": "2.0.0", "count": 9},
    ]
}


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
async def client(
    upstream: Upstream,
    store: FakeStore,
    cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    upstream_client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", upstream_client)
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(SECRETS_KEY))
    monkeypatch.setattr(gateway, "_epoch", lambda: EPOCH)
    gateway._fetching.clear()
    gateway._refreshing.clear()

    async def user_from_header(request: Request) -> UUID:
        return UUID(request.headers["X-Test-User"])

    app.dependency_overrides[get_user_id] = user_from_header
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_user_id, None)
    gateway._fetching.clear()
    gateway._refreshing.clear()
    await upstream_client.aclose()


async def _inspect(
    client: httpx.AsyncClient, user: UUID = EDITOR, **body: Any
) -> httpx.Response:
    return await client.post(
        "/connections/inspect", json=body, headers={"X-Test-User": str(user)}
    )


def _stored(description: ServiceDescription) -> StoredDescription:
    return StoredDescription(
        description=for_storage(description, secrets=[]),
        described_at=datetime.now(UTC),
        current=True,
        version=1,
    )


# --- an OGC services entry -----------------------------------------------------


async def test_geoserver_entry_offers_four_services(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    r = await _inspect(client, url=OWS, kind="ogc")
    assert r.status_code == 200
    result = r.json()
    assert result["state"] == "described"
    description = result["description"]
    assert description["kind"] == "ogc"
    assert [(o["kind"], o["count"]) for o in description["offers"]] == [
        ("wms", 24),
        ("wmts", 3),
        ("wfs", 9),
        ("ogcapi_tiles", 6),
    ]
    assert list(description["parts"]) == ["wms", "wmts", "wfs", "ogcapi_tiles"]
    assert len(description["parts"]["wms"]["layers"]) == 24
    # What the browser probes is the first document asked, never a
    # capabilities request of the kind "OGC".
    assert result["probe_url"] == _caps(OWS, "WMS")
    assert all("SERVICE=OGC" not in url for url in upstream.urls())
    # One round of eight documents, one tilesets list: the courier bound
    # holds every document such an entry names.
    assert len(upstream.requests) == 9
    assert len(adapter_for("ogc").documents(OWS, {})) <= _ENTRY_FIRST_ROUND
    assert MAX_DOCUMENTS == _ENTRY_FIRST_ROUND + 2 * TILESET_LISTS_MAX


async def test_entry_server_form_names_no_service_address(
    client: httpx.AsyncClient, store: FakeStore
) -> None:
    """R-T30-1: in server delivery a service's browser form names the entry's
    own address, never the address the service was found at; its legends
    are gateway paths that name the service."""
    store.add(_record(ENTRY, OWS, "ogc", auth=BASIC, config=ENTRY_CONFIG))
    store.stored[ENTRY] = _stored(_read(OWS, "ogc"))
    r = await _inspect(client, VIEWER, url=OWS, connection_id=str(ENTRY))
    assert r.status_code == 200
    result = r.json()
    assert result["fetched_by"] == "stored"
    parts = result["description"]["parts"]
    for kind in ("wms", "wmts", "wfs", "ogcapi_tiles"):
        part = parts[kind]
        assert part["address"] == OWS, kind
        assert part["get_map_base"] is None and part["tile_kvp_base"] is None
        assert part["tile_template"] is None
        for layer in part["layers"]:
            assert layer["browser"] is None and layer["resource_template"] is None
    dumped = str(parts)
    assert GWC not in dumped and "/ogc/tiles/v1" not in dumped
    assert "GetLegendGraphic" not in dumped
    # Legends of the WMS through the gateway, a path per offer.
    legend = parts["wms"]["layers"][0]["styles"][0]["legend_url"]
    assert legend.startswith(f"/connections/{ENTRY}/preview/legend/")
    assert "offer=wms" in legend


async def test_entry_browser_form_keeps_service_addresses(
    client: httpx.AsyncClient,
) -> None:
    r = await _inspect(client, url=OWS, kind="ogc", delivery="browser")
    parts = r.json()["description"]["parts"]
    assert parts["ogcapi_tiles"]["address"] == TILES
    assert parts["wms"]["layers"][0]["browser"]["template"].startswith(OWS)


async def test_offer_of_an_entry_from_its_stored_description(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream
) -> None:
    store.add(_record(ENTRY, OWS, "ogc", auth=BASIC, config=ENTRY_CONFIG))
    store.stored[ENTRY] = _stored(_read(OWS, "ogc"))
    r = await _inspect(client, VIEWER, url=OWS, connection_id=str(ENTRY), offer="wfs")
    assert r.status_code == 200
    result = r.json()
    assert result["fetched_by"] == "stored"
    description = result["description"]
    assert description["kind"] == "wfs"
    assert len(description["layers"]) == 9
    assert description["address"] == OWS
    assert upstream.requests == []


async def test_offer_read_at_its_stored_address_with_the_entry_sign_in(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream
) -> None:
    store.add(_record(ENTRY, OWS, "ogc", auth=BASIC, config=ENTRY_CONFIG))
    r = await _inspect(client, VIEWER, url=OWS, connection_id=str(ENTRY), offer="wfs")
    assert r.status_code == 200
    result = r.json()
    assert result["state"] == "described"
    assert result["fetched_by"] == "server"
    assert result["description"]["kind"] == "wfs"
    assert result["description"]["address"] == OWS
    assert upstream.urls() == [_caps(WFS_ADDRESS, "WFS")]
    assert upstream.requests[0].headers["authorization"] == BASIC_HEADER
    # An offer read is not the entry's description: nothing is stored.
    store.store_description.assert_not_awaited()


async def test_offer_needs_an_entry(
    client: httpx.AsyncClient, store: FakeStore
) -> None:
    store.add(_record(WMS_CONNECTION, OWS, "wms"))
    r = await _inspect(client, url=OWS, connection_id=str(WMS_CONNECTION), offer="wms")
    assert r.status_code == 400
    r = await _inspect(client, url=OWS, offer="wms")
    assert r.status_code == 400
    # An offer the entry does not list.
    store.add(_record(ENTRY, OWS, "ogc", config=ENTRY_CONFIG))
    r = await _inspect(client, url=OWS, connection_id=str(ENTRY), offer="wmts")
    assert r.status_code == 404


async def test_child_on_another_host_is_not_read_with_the_entry_sign_in(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream
) -> None:
    """A service left on another host than its entry (the entry moved, the
    server no longer offers it): its record carries the entry's sign-in
    bound to the entry's host, so browsing it is refused before any read,
    as for any address on another host than the sign-in's."""
    store.add(
        _record(
            WMS_CONNECTION,
            "https://old.example.net/geoserver/ows",
            "wms",
            auth=BASIC,
        )
    )
    r = await _inspect(
        client,
        VIEWER,
        url="https://old.example.net/geoserver/ows",
        connection_id=str(WMS_CONNECTION),
    )
    assert r.status_code == 400
    assert upstream.requests == []


async def test_offer_legend_through_the_gateway(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    store.add(_record(ENTRY, OWS, "ogc", auth=BASIC, config=ENTRY_CONFIG))
    description = _read(OWS, "ogc")
    store.stored[ENTRY] = _stored(description)
    cache.get.return_value = from_storage(
        for_storage(description, secrets=[]), address=OWS
    )
    r = await _inspect(client, VIEWER, url=OWS, connection_id=str(ENTRY))
    legend = r.json()["description"]["parts"]["wms"]["layers"][0]["styles"][0][
        "legend_url"
    ]
    upstream.requests.clear()
    r = await client.get(legend)
    assert r.status_code == 200
    assert r.content == b"\x89PNGlegend"
    (sent,) = upstream.requests
    assert "GetLegendGraphic" in str(sent.url)
    assert sent.headers["authorization"] == BASIC_HEADER
    # The signature names the offer: another offer, or none, is refused.
    for forged in (
        legend.replace("offer=wms", "offer=wmts"),
        legend.replace("&offer=wms", ""),
    ):
        assert (await client.get(forged)).status_code == 403


# --- vector tiles ---------------------------------------------------------------


async def test_pmtiles_read_by_two_ranges(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    r = await _inspect(client, url=PMTILES)
    assert r.status_code == 200
    result = r.json()
    assert result["state"] == "described"
    description = result["description"]
    assert description["kind"] == "vector_tiles"
    assert description["tile_format"] == "pmtiles"
    assert [layer["name"] for layer in description["layers"]] == [
        "buildings",
        "pois",
        "roads",
    ]
    assert [request.headers["range"] for request in upstream.requests] == [
        "bytes=0-16383",
        "bytes=222-1221",
    ]
    assert [request.headers["accept-encoding"] for request in upstream.requests] == [
        "identity",
        "identity",
    ]
    # The fragment never reaches the service, nor the browser.
    assert upstream.urls() == [PMTILES, PMTILES]
    assert RANGE_FRAGMENT not in r.text
    # Forced through GOAT: the server form, no probe for the browser.
    assert all(layer["browser"] is None for layer in description["layers"])
    assert result["probe_url"] is None


async def test_pmtiles_browser_delivery_refused(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    r = await _inspect(client, url=PMTILES, delivery="browser")
    assert r.status_code == 422
    assert PMTILES not in r.text
    assert upstream.requests == []


async def test_pmtiles_stored_browser_delivery_reads_through_goat(
    client: httpx.AsyncClient, store: FakeStore, upstream: Upstream
) -> None:
    store.add(_record(VT_CONNECTION, PMTILES, "vector_tiles", delivery="browser"))
    r = await _inspect(client, url=PMTILES, connection_id=str(VT_CONNECTION))
    assert r.status_code == 200
    assert r.json()["state"] == "described"
    assert len(upstream.requests) == 2


async def test_pmtiles_answer_never_names_a_range(
    client: httpx.AsyncClient, upstream: Upstream
) -> None:
    """The service down: a PMTiles read fails, and the answer names no byte
    range for the browser. (The plan turns the courier off for PMTiles, so
    the posted document is never even looked at; the courier guards
    themselves are the two ``_read_service`` tests below.)"""
    upstream.down = True
    head = f"{PMTILES}{RANGE_FRAGMENT}0-16383"
    posted = {
        "url": head,
        "status": 206,
        "body_base64": base64.b64encode(
            _fixture("vector_tiles/basiskarte.pmtiles.head")
        ).decode(),
    }
    r = await _inspect(client, url=PMTILES, documents=[posted])
    result = r.json()
    assert result["state"] == "failed"
    assert result["need"] == []
    assert RANGE_FRAGMENT not in r.text


async def test_read_service_never_leaves_a_range_to_the_browser() -> None:
    """The fetch loop itself: with no server fetch at all (the bounds
    route's courier) and courier documents posted, a range is neither asked
    of the browser nor taken from it."""
    head = f"{PMTILES}{RANGE_FRAGMENT}0-16383"
    document = CourierDocument(
        url=head,
        status=206,
        body_base64=base64.b64encode(
            _fixture("vector_tiles/basiskarte.pmtiles.head")
        ).decode(),
    )
    read = await gateway._read_service(
        PMTILES,
        "vector_tiles",
        auth=UpstreamAuth(kind="none", host="t.example.org"),
        client=None,
        connection_id=None,
        posted={head: document},
        courier=True,
        count=lambda: None,
        exchange=gateway._Exchange(route="inspect"),
    )
    assert read.need is None
    assert read.description is None
    assert read.refused is not None
    assert read.by_browser is False


async def test_read_service_reads_a_range_on_the_server_only(
    upstream: Upstream,
) -> None:
    """The service does not answer our server and the courier is allowed:
    a byte range still goes to the engine as a failed document, never to
    the browser."""
    upstream.down = True
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )
    try:
        read = await gateway._read_service(
            PMTILES,
            "vector_tiles",
            auth=UpstreamAuth(kind="none", host="t.example.org"),
            client=client,
            connection_id=None,
            posted={},
            courier=True,
            count=lambda: None,
            exchange=gateway._Exchange(route="inspect"),
        )
    finally:
        await client.aclose()
    assert read.need is None
    assert read.description is None
    assert read.refused is not None and read.refused.reason == "unreachable"
    assert len(upstream.requests) == 1


async def test_pmtiles_plan_is_server_delivery(store: FakeStore) -> None:
    """Without a delivery named, a PMTiles address is read for delivery
    through GOAT, whatever the stored connection says, and never by the
    browser."""
    store.add(_record(VT_CONNECTION, PMTILES, "vector_tiles", delivery="browser"))
    exchange = gateway._Exchange(route="inspect")
    for body in (
        InspectRequest(url=PMTILES),
        InspectRequest(url=PMTILES, connection_id=VT_CONNECTION),
    ):
        plan = await gateway._plan(body, EDITOR, exchange)
        assert (plan.delivery, plan.courier) == ("server", False)
    plan = await gateway._plan(InspectRequest(url=TEMPLATE), EDITOR, exchange)
    assert (plan.delivery, plan.courier) == ("browser", True)


async def test_sample_tile_capped(
    client: httpx.AsyncClient, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fetch loop reads the sample tile within ``SAMPLE_TILE_MAX``: the
    cap is the request's, not only the parser's after a whole document."""
    caps: list[int] = []
    get = UpstreamClient.get

    async def spy(self: UpstreamClient, url: str, **kwargs: Any) -> Any:
        caps.append(kwargs["limits"].max_bytes)
        return await get(self, url, **kwargs)

    monkeypatch.setattr(UpstreamClient, "get", spy)
    upstream.sample = b"\x1a" * (SAMPLE_TILE_MAX + 1)
    r = await _inspect(client, url=TEMPLATE)
    result = r.json()
    assert result["state"] == "failed"
    assert result["failure"] == "document_refused"
    assert len(upstream.requests) == 1
    assert caps == [SAMPLE_TILE_MAX]


async def test_sample_tile_read(client: httpx.AsyncClient, upstream: Upstream) -> None:
    upstream.sample = _fixture("vector_tiles/sample-z14.mvt")
    r = await _inspect(client, url=TEMPLATE)
    result = r.json()
    assert result["state"] == "described"
    assert result["description"]["kind"] == "vector_tiles"
    assert upstream.urls() == ["https://t.example.org/basis/14/8192/8192.pbf"]
    # The browser probes the same sample tile.
    assert result["probe_url"] == "https://t.example.org/basis/14/8192/8192.pbf"


def test_inspect_request_pmtiles_rule() -> None:
    assert InspectRequest(url=PMTILES, delivery="server").delivery == "server"
    assert InspectRequest(url=PMTILES).delivery is None
    with pytest.raises(ValueError):
        InspectRequest(url=f"{PMTILES}?x=1", delivery="browser")
    assert InspectRequest(url=TEMPLATE, delivery="browser").delivery == "browser"


async def test_description_cache_reads_pmtiles_by_range(upstream: Upstream) -> None:
    """The description cache's fetch loop (a stored PMTiles connection read
    again) sends the same ranges as the inspect route."""
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(upstream)
    )
    try:
        description = await fetch_description(
            _record(VT_CONNECTION, PMTILES, "vector_tiles"), client
        )
    finally:
        await client.aclose()
    assert description.tile_format == "pmtiles"
    assert [request.headers["range"] for request in upstream.requests] == [
        "bytes=0-16383",
        "bytes=222-1221",
    ]
    assert upstream.urls() == [PMTILES, PMTILES]


def test_range_request_rule() -> None:
    assert range_request(PMTILES) == (PMTILES, None)
    assert range_request(f"{PMTILES}{RANGE_FRAGMENT}0-16383") == (
        PMTILES,
        {"Range": "bytes=0-16383", "Accept-Encoding": "identity"},
    )
    for bad in (
        "9-1",
        "a-b",
        "1",
        "-5",
        "1-",
        "\u0660-\u0663",
        "\u00b2-3",
        "1-2#x",
        "1-" + "9" * 20,
        "9" * 5000 + "-1",
    ):
        with pytest.raises(ServiceRefused):
            range_request(f"{PMTILES}{RANGE_FRAGMENT}{bad}")
