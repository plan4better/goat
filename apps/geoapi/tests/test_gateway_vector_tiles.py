"""The gateway's tiles of vector tile layers: a PMTiles file read by byte
range, a TileJSON or template tile passed on, and the content checks per
kind.

The connection store and the description cache are fakes; the file host
answers through an ``httpx.MockTransport`` behind the gateway's real client,
with range slices of the real PMTiles file ``fixtures/vector_tiles`` holds,
except in the private address test, which runs the real pinned transport on
fake sockets.
"""

import asyncio
import base64
import gzip
import socket
from collections.abc import AsyncIterator, Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from uuid import UUID

import httpcore
import httpx
import pytest
from fastapi import HTTPException, Request
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient
from goatlib.connections.inspect import Described, inspect_step
from goatlib.connections.model import FetchedDocument, Kind, ServiceDescription
from goatlib.connections.resources import parse_resource
from goatlib.connections.vector_tiles import RANGE_FRAGMENT
from pmtiles.reader import MemorySource, Reader
from pmtiles.tile import Compression
from pydantic import SecretStr
from test_remote_pmtiles import archive

from geoapi.config import settings
from geoapi.deps.auth import get_optional_user_id, get_user_id
from geoapi.main import app
from geoapi.middleware import credit_metering
from geoapi.routers import gateway
from geoapi.services import gateway_state, remote_pmtiles
from geoapi.services.connection_store import ConnectionRecord, LayerConnection

FIXTURE = Path(__file__).parent / "fixtures/vector_tiles/basiskarte.pmtiles"
GOATLIB_FIXTURES = Path(__file__).parents[3] / (
    "packages/python/goatlib/tests/fixtures/connections"
)
HOST = "t.example.org"
PMTILES = f"https://{HOST}/basiskarte.pmtiles"
CDN = "https://cdn.example.net/basiskarte.pmtiles"
TILEJSON = f"https://{HOST}/basiskarte/tiles.json"
TEMPLATE_TILE = f"https://{HOST}/basiskarte/"
WMS = "https://geo.example.org/wms"
# An OGC API Tiles service of goatlib's GeoServer fixtures; its tiles are on
# the same host.
OGCAPI_TILES = "https://geo.example.org/geoserver/ogc/tiles/v1"
OGCAPI_TILE = "https://geo.example.org/ogc/v1/collections/gebaeude/tiles/"
OGCAPI_DOCUMENTS = {
    f"{OGCAPI_TILES}?f=json": "ogc/ogcapi-landing.json",
    f"{OGCAPI_TILES}/conformance?f=json": "ogc/ogcapi-conformance.json",
    f"{OGCAPI_TILES}/collections?f=json": "ogc/ogcapi-collections.json",
    f"{OGCAPI_TILES}/collections/gebaeude/tiles?f=json": "ogc/ogcapi-tiles-vector.json",
}
TILE = (14, 8530, 5539)

LAYER = "8d2e4f6a-1b3c-4d5e-8f90-a1b2c3d4e5f6"
CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a31")
ORG = UUID("0b6f2f5e-8d4c-4f7a-9a51-5d1f4a0c2b10")
OWNER = UUID("44444444-4444-4444-4444-444444444444")
MEMBER = UUID("11111111-1111-1111-1111-111111111111")
SECRETS_KEY = base64.urlsafe_b64encode(b"0" * 32).decode()
EPOCH = 1_800_000_000
KEY = "k3y-s3cr3t"
API_KEY = UpstreamAuth(
    kind="api_key", host=HOST, key=KEY, key_in="header", key_name="X-Api-Key"
)
MVT = b"\x1a\x0bvector tile"
WMS_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Maps</Title></Service>
  <Capability>
    <Request>
      <GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="https://geo.example.org/wms?"/></Get></HTTP></DCPType></GetMap>
    </Request>
    <Layer>
      <Title>Maps</Title>
      <CRS>EPSG:3857</CRS>
      <Layer><Name>roads</Name><Title>Roads</Title></Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
"""


def _expected(data: bytes, z: int, x: int, y: int) -> bytes | None:
    return Reader(MemorySource(data)).get(z, x, y)


class Upstream:
    """The PMTiles host answering byte ranges (206) of ``archive`` with
    ``etag`` and only with the key, redirecting the tile reads to the CDN
    host when ``to_cdn``; the template host's tiles; a WMS. Every request
    recorded."""

    def __init__(self) -> None:
        self.archive = FIXTURE.read_bytes()
        self.etag = '"v1"'
        self.to_cdn = False
        # Another ETag on every answer.
        self.churn = False
        self.tile: httpx.Response | None = None
        self.requests: list[httpx.Request] = []

    def _range(self, request: httpx.Request) -> httpx.Response:
        if self.churn:
            self.etag = f'"v{len(self.requests)}"'
        start, _, end = request.headers["range"].removeprefix("bytes=").partition("-")
        if int(start) >= len(self.archive):
            return httpx.Response(416, headers={"ETag": self.etag})
        return httpx.Response(
            206,
            headers={"Content-Type": "application/octet-stream", "ETag": self.etag},
            content=self.archive[int(start) : int(end) + 1],
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == PMTILES:
            if request.headers.get("x-api-key") != KEY:
                return httpx.Response(401)
            start = int(request.headers["range"].removeprefix("bytes=").split("-")[0])
            if self.to_cdn and start > 0:
                return httpx.Response(302, headers={"Location": CDN})
            return self._range(request)
        if url == CDN:
            return self._range(request)
        if (url.startswith(TEMPLATE_TILE) and url.endswith(".pbf")) or url.startswith(
            OGCAPI_TILE
        ):
            if self.tile is not None:
                return self.tile
            return httpx.Response(
                200, headers={"Content-Type": "application/x-protobuf"}, content=MVT
            )
        if url.startswith(WMS):
            return httpx.Response(
                200,
                headers={"Content-Type": "application/vnd.mapbox-vector-tile"},
                content=MVT,
            )
        return httpx.Response(404)

    def to(self, host: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == host]


def _description(address: str, kind: Kind, upstream: Upstream) -> ServiceDescription:
    """What the engine reads of the address from the double, a range read as
    the gateway sends it."""
    documents: dict[str, FetchedDocument] = {}
    for _ in range(4):
        step = inspect_step(address, kind=kind, documents=documents)
        if isinstance(step, Described):
            return step.description
        for url in step.urls:
            base, _, span = url.partition(RANGE_FRAGMENT)
            if span:
                start, end = span.split("-")
                body = upstream.archive[int(start) : int(end) + 1]
                documents[url] = FetchedDocument(url=url, status=206, body=body)
                continue
            elif base in OGCAPI_DOCUMENTS:
                body = (GOATLIB_FIXTURES / OGCAPI_DOCUMENTS[base]).read_bytes()
            elif base.endswith("/tiles.json"):
                body = (GOATLIB_FIXTURES / "vector_tiles/tiles.json").read_bytes()
            elif "GetCapabilities" in base and "SERVICE=WFS" not in base.upper():
                body = WMS_CAPS
            else:
                documents[url] = FetchedDocument(url=url, status=404)
                continue
            documents[url] = FetchedDocument(url=url, status=200, body=body)
    raise AssertionError("no description")


def _record(
    url: str = PMTILES,
    kind: str = "vector_tiles",
    *,
    auth: UpstreamAuth | None = None,
    version: int = 1,
) -> ConnectionRecord:
    return ConnectionRecord(
        id=CONN,
        kind=kind,
        url=url,
        delivery="server",
        allow_public=False,
        status="ok",
        organization_id=ORG,
        deleted=False,
        auth=auth or UpstreamAuth(kind="none", host=urlsplit(url).hostname or ""),
        config={},
        version=version,
    )


class FakeStore:
    """The connection rows, and access answers: MEMBER of ORG reads it all."""

    def __init__(self) -> None:
        self.rows: dict[str, LayerConnection] = {}
        self.connections: dict[UUID, ConnectionRecord] = {}
        self.report = AsyncMock()
        self.record_layer_state = AsyncMock()

    async def layer(
        self, layer_id: str, *, fresh: bool = False
    ) -> LayerConnection | None:
        return self.rows.get(layer_id)

    async def connection(
        self, connection_id: UUID, *, fresh: bool = False
    ) -> ConnectionRecord | None:
        return self.connections.get(connection_id)

    async def user_organization(self, user_id: UUID) -> UUID | None:
        return ORG if user_id == MEMBER else None

    async def can_layer(self, layer_id: str, user_id: UUID | None, action: str) -> bool:
        return user_id == MEMBER and action == "read"

    async def can(self, connection_id: UUID, user_id: UUID | None, action: str) -> bool:
        return user_id == MEMBER and action == "read"

    async def in_published_project(self, layer_id: str) -> bool:
        return False


class FakeCache:
    def __init__(self) -> None:
        self.descriptions: dict[tuple[UUID, int], ServiceDescription] = {}

    async def get(self, connection: ConnectionRecord) -> ServiceDescription:
        return self.descriptions[(connection.id, connection.version)]


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStore]:
    fake = FakeStore()
    monkeypatch.setattr(gateway, "connection_store", fake)
    gateway._preview_requests.clear()
    monkeypatch.setattr(remote_pmtiles, "_readers", remote_pmtiles.OrderedDict())
    yield fake
    gateway._preview_requests.clear()


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    fake = FakeCache()
    monkeypatch.setattr(gateway_state, "description_cache", fake)
    return fake


async def _optional_user(request: Request) -> UUID | None:
    value = request.headers.get("X-Test-User")
    return UUID(value) if value else None


async def _user(request: Request) -> UUID:
    value = request.headers.get("X-Test-User")
    if not value:
        raise HTTPException(401, "Not signed in")
    return UUID(value)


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
    overrides: dict[Any, Any] = app.dependency_overrides
    monkeypatch.setitem(overrides, get_optional_user_id, _optional_user)
    monkeypatch.setitem(overrides, get_user_id, _user)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await upstream_client.aclose()


@pytest.fixture
def charged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    counts: list[tuple[Any, ...]] = []
    monkeypatch.setattr(credit_metering.settings, "BILLING_ENABLED", True)
    monkeypatch.setattr(credit_metering, "_record", lambda *args: counts.append(args))
    return counts


def _add(
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    record: ConnectionRecord,
    resource: dict[str, Any],
) -> LayerConnection:
    cache.descriptions[(record.id, record.version)] = _description(
        record.url, record.kind, upstream
    )
    layer = LayerConnection(
        layer_id=LAYER,
        deleted=False,
        connection=record,
        resource=parse_resource(record.kind, resource),
        state="ok",
        owner_id=OWNER,
        owner_organization_id=ORG,
    )
    store.rows[LAYER] = layer
    store.connections[record.id] = record
    return layer


def _pmtiles_layer(
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    source_layer: str = "buildings",
) -> LayerConnection:
    return _add(
        store,
        cache,
        upstream,
        _record(auth=API_KEY),
        {"source_layer": source_layer},
    )


async def _access(client: httpx.AsyncClient, **params: str) -> httpx.Response:
    return await client.get(
        f"/layers/{LAYER}/access", params=params, headers={"X-Test-User": str(MEMBER)}
    )


async def _follow(
    client: httpx.AsyncClient,
    path: str,
    tile: tuple[int, int, int] = TILE,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    z, x, y = tile
    filled = path.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
    return await client.get(filled, headers=headers)


async def _tile(
    client: httpx.AsyncClient,
    tile: tuple[int, int, int] = TILE,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    access = await _access(client)
    assert access.status_code == 200, access.text
    return await _follow(client, access.json()["tiles"], tile, headers)


# --- PMTiles ------------------------------------------------------------------------


async def test_pmtiles_tile_by_range_with_the_key_on_its_own_host_only(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _pmtiles_layer(store, cache, upstream)
    upstream.to_cdn = True
    access = await _access(client)
    assert access.status_code == 200
    paths = access.json()
    assert paths["tiles"].startswith(f"/layers/{LAYER}/proxy/tiles/{{z}}/{{x}}/{{y}}?")
    assert paths["legends"] == [] and paths["tile_size"] is None
    # Nothing of the file's address reaches the answer.
    assert HOST not in access.text and "pmtiles" not in access.text
    r = await _follow(client, paths["tiles"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.mapbox-vector-tile"
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["cache-control"] == "private, max-age=300"
    # httpx decodes the coding; the bytes went as stored.
    stored = _expected(upstream.archive, *TILE)
    assert stored is not None and stored[:2] == b"\x1f\x8b"
    assert r.content == gzip.decompress(stored)
    # A cold tile: the header range, then the tile (redirected to the CDN).
    ranges = [request.headers["range"] for request in upstream.requests]
    assert len(ranges) <= 3
    assert ranges[0] == "bytes=0-16383"
    assert all(r.headers["accept-encoding"] == "identity" for r in upstream.requests)
    assert upstream.to(HOST) and upstream.to("cdn.example.net")
    assert all(r.headers.get("x-api-key") == KEY for r in upstream.to(HOST))
    assert all("x-api-key" not in r.headers for r in upstream.to("cdn.example.net"))
    store.report.assert_awaited_with(CONN, outcome="ok", upstream_status=None)


async def test_a_tile_outside_the_file_is_204(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    charged: list[tuple[Any, ...]],
) -> None:
    _pmtiles_layer(store, cache, upstream)
    for tile in ((14, 0, 0), (3, 2, 5)):
        r = await _tile(client, tile)
        assert r.status_code == 204
        assert r.content == b""
    # Only 200 counts: the access answers, not the empty tiles.
    assert [count[2] for count in charged] == [LAYER, LAYER]
    assert all(count[4] != 0 for count in charged)


async def test_a_replaced_file_is_read_again(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _pmtiles_layer(store, cache, upstream)
    first = await _tile(client)
    assert first.status_code == 200
    # Same tile, other bytes: the file was rebuilt.
    upstream.archive = archive(
        {TILE: b"\x1a\x03new"}, tile_compression=Compression.NONE
    )
    upstream.etag = '"v2"'
    upstream.requests.clear()
    # Stored without a coding, so sent without one (GOAT's own compression
    # aside).
    second = await _tile(client, headers={"Accept-Encoding": "identity"})
    assert second.status_code == 200
    assert second.content == b"\x1a\x03new"
    assert "content-encoding" not in second.headers
    assert [r.headers["range"] for r in upstream.requests][1] == "bytes=0-16383"


async def test_a_file_that_keeps_changing_is_answered_from_memory(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    """A host naming another ETag on every answer: one set of reads, then
    the same 502 without a read for ``KEEPS_CHANGING_SECONDS``."""
    _pmtiles_layer(store, cache, upstream)
    upstream.churn = True
    first = await _tile(client)
    assert first.status_code == 502
    reads = len(upstream.requests)
    assert reads == 4
    for _ in range(3):
        again = await _tile(client)
        assert again.status_code == 502
        assert again.json() == {"detail": "The service did not answer"}
    assert len(upstream.requests) == reads


async def test_pmtiles_tiles_are_metered_under_connections(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    charged: list[tuple[Any, ...]],
) -> None:
    _pmtiles_layer(store, cache, upstream)
    access = await _access(client)
    r = await _follow(client, access.json()["tiles"])
    assert r.status_code == 200
    stored = _expected(upstream.archive, *TILE)
    assert stored is not None
    to_owner = (str(ORG), str(OWNER), LAYER, "connections")
    assert charged == [
        (*to_owner, len(access.content), True),
        (*to_owner, len(stored), True),
    ]


async def test_a_source_layer_the_file_no_longer_lists(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _pmtiles_layer(store, cache, upstream, source_layer="rivers")
    r = await _access(client)
    assert r.status_code == 404
    assert r.json()["detail"] == "no_longer_offered"
    store.record_layer_state.assert_awaited_with(LAYER, "no_longer_offered")


async def test_a_vector_tile_layer_takes_no_style(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _pmtiles_layer(store, cache, upstream)
    r = await _access(client, style="default")
    assert r.status_code == 400
    assert r.json()["detail"] == "unknown_style"


async def test_a_wrong_key_counts_against_the_connection(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _add(
        store,
        cache,
        upstream,
        _record(auth=replace(API_KEY, key="wrong")),
        {"source_layer": "buildings"},
    )
    r = await _tile(client)
    assert r.status_code == 502
    assert r.json() == {"detail": "The service did not answer"}
    store.report.assert_awaited_with(
        CONN, outcome="upstream_error", upstream_status=401
    )


@pytest.mark.parametrize(
    ("accept", "status"),
    [("gzip, deflate, br, zstd", 200), ("gzip, deflate", 406), ("br;q=0", 406)],
)
async def test_brotli_tiles_go_to_a_browser_that_takes_them(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    accept: str,
    status: int,
) -> None:
    upstream.archive = archive(
        {TILE: b"brotli bytes"}, tile_compression=Compression.BROTLI
    )
    _pmtiles_layer(store, cache, upstream)
    access = await _access(client)
    r = await client.get(
        access.json()["tiles"].replace("{z}/{x}/{y}", "/".join(map(str, TILE))),
        headers={"Accept-Encoding": accept},
    )
    assert r.status_code == status
    assert "Accept-Encoding" in r.headers["vary"]
    if status == 200:
        assert r.headers["content-encoding"] == "br"


async def test_preview_of_a_source_layer_draws_from_the_file(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    record = _record(auth=API_KEY)
    cache.descriptions[(record.id, record.version)] = _description(
        record.url, record.kind, upstream
    )
    store.connections[record.id] = record
    member = {"X-Test-User": str(MEMBER)}
    access = await client.get(
        f"/connections/{CONN}/access", params={"layers": "roads"}, headers=member
    )
    assert access.status_code == 200, access.text
    assert access.json()["legends"] == []
    r = await _follow(client, access.json()["tiles"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.mapbox-vector-tile"
    stored = _expected(upstream.archive, *TILE)
    assert stored is not None and r.content == gzip.decompress(stored)
    missing = await client.get(
        f"/connections/{CONN}/access", params={"layers": "rivers"}, headers=member
    )
    assert missing.status_code == 400


# --- templates ----------------------------------------------------------------------


def _template_layer(
    store: FakeStore, cache: FakeCache, upstream: Upstream
) -> LayerConnection:
    return _add(store, cache, upstream, _record(TILEJSON), {"source_layer": "roads"})


async def test_a_template_tile_is_passed_on_as_a_vector_tile(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    charged: list[tuple[Any, ...]],
) -> None:
    _template_layer(store, cache, upstream)
    r = await _tile(client)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.mapbox-vector-tile"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.content == MVT
    tile_url = str(upstream.requests[-1].url)
    assert tile_url == f"{TEMPLATE_TILE}14/8530/5539.pbf"
    assert (
        "application/vnd.mapbox-vector-tile" in upstream.requests[-1].headers["accept"]
    )
    assert charged[-1] == (str(ORG), str(OWNER), LAYER, "connections", len(MVT), True)


@pytest.mark.parametrize(
    "media_type",
    ["application/vnd.mapbox-vector-tile", "application/octet-stream"],
)
async def test_vector_tile_types_are_taken(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    media_type: str,
) -> None:
    _template_layer(store, cache, upstream)
    upstream.tile = httpx.Response(
        200, headers={"Content-Type": media_type}, content=MVT
    )
    r = await _tile(client)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.mapbox-vector-tile"


async def test_a_gzip_tile_sent_without_its_coding_is_named_gzip(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _template_layer(store, cache, upstream)
    upstream.tile = httpx.Response(
        200,
        headers={"Content-Type": "application/x-protobuf"},
        content=gzip.compress(MVT),
    )
    r = await _tile(client)
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert r.content == MVT


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, headers={"Content-Type": "image/png"}, content=b"png"),
        httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"<html>"),
        httpx.Response(
            200,
            headers={"Content-Type": "application/x-protobuf"},
            content=bytes(12 * 2**20),
        ),
    ],
    ids=["image", "html", "12 MiB"],
)
async def test_a_template_answer_that_is_no_vector_tile_is_502(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    answer: httpx.Response,
) -> None:
    _template_layer(store, cache, upstream)
    upstream.tile = answer
    r = await _tile(client)
    assert r.status_code == 502
    assert r.json() == {"detail": "The service did not answer"}


async def test_an_ogcapi_tiles_layer_draws_its_vector_tiles(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _add(
        store,
        cache,
        upstream,
        _record(OGCAPI_TILES, "ogcapi_tiles"),
        {
            "collection": "gebaeude",
            "tileset": "WebMercatorQuad",
            "source_layer": "buildings",
        },
    )
    r = await _tile(client)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.mapbox-vector-tile"
    assert str(upstream.requests[-1].url) == (
        f"{OGCAPI_TILE}WebMercatorQuad/14/5539/8530?f=mvt"
    )
    upstream.tile = httpx.Response(
        200, headers={"Content-Type": "image/png"}, content=b"png"
    )
    assert (await _tile(client)).status_code == 502


async def test_a_vector_tile_for_a_wms_layer_is_502(
    client: httpx.AsyncClient, store: FakeStore, cache: FakeCache, upstream: Upstream
) -> None:
    _add(store, cache, upstream, _record(WMS, "wms"), {"layers": ["roads"]})
    r = await _tile(client, (3, 2, 5))
    assert r.status_code == 502
    assert r.json() == {"detail": "The service did not answer"}


# --- private addresses --------------------------------------------------------------


class _FakeStream(httpcore.AsyncNetworkStream):
    """One plain http connection: a range of the file at ``/basiskarte.pmtiles``
    (a read past the header redirected to ``redirect`` when set, unless asked
    on its host), a vector tile at any ``.pbf`` path."""

    def __init__(self, archive: bytes, redirect: str | None) -> None:
        self._pending: list[bytes] = []
        self._archive = archive
        self._redirect = redirect

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._pending.pop(0) if self._pending else b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if not buffer.startswith(b"GET "):
            return
        path = buffer.split(b" ", 2)[1]
        if path.endswith(b".pbf"):
            self._answer(b"200 OK", b"application/x-protobuf", MVT)
            return
        span = buffer.lower().split(b"range: bytes=", 1)[1].split(b"\r\n", 1)[0]
        start, end = (int(part) for part in span.split(b"-"))
        redirect = self._redirect
        if redirect and start > 0 and urlsplit(redirect).netloc.encode() not in buffer:
            self._pending.append(
                b"HTTP/1.1 302 Found\r\nLocation: %s\r\nContent-Length: 0\r\n\r\n"
                % redirect.encode()
            )
            return
        self._answer(
            b"206 Partial Content",
            b"application/octet-stream",
            self._archive[start : end + 1],
        )

    def _answer(self, status: bytes, media_type: bytes, body: bytes) -> None:
        self._pending.append(
            b"HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n%s"
            % (status, media_type, len(body), body)
        )

    async def aclose(self) -> None:
        pass


class _FakeNetwork(httpcore.AsyncNetworkBackend):
    """The sockets behind the pinned transport: records every address a
    connection is opened to."""

    def __init__(self, archive: bytes, redirect: str | None = None) -> None:
        self.opened: list[tuple[str, int]] = []
        self._archive = archive
        self._redirect = redirect

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.opened.append((host, port))
        return _FakeStream(self._archive, self._redirect)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise AssertionError("no unix sockets")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


PUBLIC = "tiles.example.org"
INTRANET = "intranet.example.org"


@pytest.fixture
def addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    """PUBLIC resolves to a public address, INTRANET to a private one."""
    real = socket.getaddrinfo

    def getaddrinfo(name: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        ip = {PUBLIC: "93.184.216.34", INTRANET: "10.0.0.5"}.get(name)
        if ip is not None:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
        return real(name, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


async def _on_sockets(
    client: httpx.AsyncClient,
    network: _FakeNetwork,
    monkeypatch: pytest.MonkeyPatch,
    private_hosts: frozenset[str] = frozenset(),
) -> httpx.Response:
    pinned = UpstreamClient(private_hosts=private_hosts, network_backend=network)
    monkeypatch.setattr(gateway_state, "upstream_client", pinned)
    monkeypatch.setattr(remote_pmtiles, "_readers", remote_pmtiles.OrderedDict())
    try:
        return await _tile(client)
    finally:
        await pinned.aclose()


@pytest.mark.usefixtures("addresses")
async def test_private_addresses_are_refused_before_any_byte(
    client: httpx.AsyncClient,
    store: FakeStore,
    cache: FakeCache,
    upstream: Upstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = FIXTURE.read_bytes()
    # A PMTiles file and a template on a host that resolves to a private
    # address: no socket opens, RASTER_PRIVATE_HOSTS alone allows nothing.
    monkeypatch.setattr(settings, "RASTER_PRIVATE_HOSTS", INTRANET)
    for url, resource in (
        (f"http://{INTRANET}/basiskarte.pmtiles", {"source_layer": "buildings"}),
        (f"http://{INTRANET}/b/tiles.json", {"source_layer": "roads"}),
    ):
        _add(store, cache, upstream, _record(url), resource)
        if url.endswith("tiles.json"):
            description = cache.descriptions[(CONN, 1)]
            cache.descriptions[(CONN, 1)] = description.model_copy(
                update={"tile_template": f"http://{INTRANET}/b/{{z}}/{{x}}/{{y}}.pbf"}
            )
        network = _FakeNetwork(archive)
        r = await _on_sockets(client, network, monkeypatch)
        assert r.status_code == 502
        assert r.json() == {"detail": "The service did not answer"}
        assert network.opened == []

    # A range read redirected to such a host: the header comes from the
    # public host, the redirect hop is refused before it connects.
    _add(
        store,
        cache,
        upstream,
        _record(f"http://{PUBLIC}/basiskarte.pmtiles"),
        {"source_layer": "buildings"},
    )
    network = _FakeNetwork(archive, redirect=f"http://{INTRANET}/basiskarte.pmtiles")
    r = await _on_sockets(client, network, monkeypatch)
    assert r.status_code == 502
    assert network.opened == [("93.184.216.34", 80)]

    # Listed in CONNECTION_PRIVATE_HOSTS, the host is reached.
    network = _FakeNetwork(archive, redirect=f"http://{INTRANET}/basiskarte.pmtiles")
    r = await _on_sockets(client, network, monkeypatch, frozenset({INTRANET}))
    assert r.status_code == 200
    assert ("10.0.0.5", 80) in network.opened
