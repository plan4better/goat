"""Queryables of an ``mvt`` layer (vector tiles drawn live from a saved
connection): it has no table in GOAT, so its fields come from the source
layer of its ``connection_layer`` resource in the stored description, and
every field picker of the web reads them as any layer's."""

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.inspect import Described, inspect_step
from goatlib.connections.model import (
    FetchedDocument,
    OgcOffer,
    ServiceDescription,
    ServiceLayer,
)
from goatlib.connections.resources import (
    OgcApiTilesResource,
    VectorTileResource,
    WmsResource,
)

from geoapi.routers import metadata
from geoapi.services.connection_store import (
    ConnectionRecord,
    LayerConnection,
    StoredDescription,
)

FIXTURES = Path(__file__).parents[3] / (
    "packages/python/goatlib/tests/fixtures/connections"
)
TILEJSON = "https://t.example.org/basiskarte/tiles.json"
LAYER = "abc123de-f456-7890-1234-5678901234ab"
CONNECTION = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a21")
ENTRY = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a22")


def _tilejson_description() -> ServiceDescription:
    body = (FIXTURES / "vector_tiles" / "tiles.json").read_bytes()
    step = inspect_step(
        TILEJSON,
        kind="vector_tiles",
        documents={TILEJSON: FetchedDocument(url=TILEJSON, status=200, body=body)},
    )
    assert isinstance(step, Described)
    return step.description


def _record(connection_id: UUID, kind: str, entry_id: UUID) -> ConnectionRecord:
    return ConnectionRecord(
        id=connection_id,
        kind=kind,
        url=TILEJSON,
        delivery="server",
        allow_public=False,
        status="ok",
        organization_id=None,
        deleted=False,
        auth=UpstreamAuth(kind="none", host="t.example.org"),
        config={},
        version=7,
        entry_id=entry_id,
    )


def _stored(description: ServiceDescription) -> StoredDescription:
    return StoredDescription(
        description=description,
        described_at=datetime.now(UTC),
        current=True,
        version=7,
    )


class FakeStore:
    def __init__(self) -> None:
        self.layers: dict[str, LayerConnection] = {}
        self.stored: dict[UUID, StoredDescription] = {}

    async def layer(self, layer_id: str, *, fresh: bool = False) -> Any:
        return self.layers.get(layer_id)

    async def stored_description(self, connection_id: UUID) -> Any:
        return self.stored.get(connection_id)


class _NoDuckLake:
    """Any use of DuckLake fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"DuckLake touched: {name}")


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    monkeypatch.setattr(metadata, "connection_store", fake)
    return fake


@pytest.fixture
def no_ducklake(monkeypatch: pytest.MonkeyPatch) -> None:
    """An mvt layer is answered before any DuckLake lookup: the table
    lookup and the DuckLake pool both fail the test when used."""

    async def table_lookup(collection_id: str, temp: bool = False) -> Any:
        raise AssertionError("the DuckLake table lookup ran")

    monkeypatch.setattr(metadata, "get_layer_info", table_lookup)
    monkeypatch.setattr(metadata, "ducklake_pool", _NoDuckLake())


@pytest.fixture
def no_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """No DuckLake table and no catalog file for the id."""

    async def table_lookup(collection_id: str, temp: bool = False) -> Any:
        raise HTTPException(status_code=404, detail="Collection not found")

    monkeypatch.setattr(metadata, "get_layer_info", table_lookup)


@pytest.fixture
def client(
    mock_ducklake_manager: Any, mock_layer_service: Any
) -> Generator[TestClient, None, None]:
    from geoapi.main import app

    with TestClient(app, raise_server_exceptions=True) as test_client:
        yield test_client


def _linked(resource: Any, connection: ConnectionRecord) -> LayerConnection:
    return LayerConnection(
        layer_id=LAYER,
        deleted=False,
        connection=connection,
        resource=resource,
        state="ok",
    )


def test_mvt_layer_lists_its_source_layer_fields(
    client: TestClient, store: FakeStore, no_ducklake: None
) -> None:
    store.layers[LAYER] = _linked(
        VectorTileResource(source_layer="buildings"),
        _record(CONNECTION, "vector_tiles", CONNECTION),
    )
    store.stored[CONNECTION] = _stored(_tilejson_description())
    r = client.get(f"/collections/{LAYER}/queryables")
    assert r.status_code == 200
    properties = r.json()["properties"]
    assert properties["height"]["type"] == "number"
    assert properties["height"]["kind"] == "number"
    assert properties["height"]["name"] == "height"
    assert set(properties) == {"height"}


def test_ogcapi_tiles_layer_from_its_entry_description(
    client: TestClient, store: FakeStore, no_ducklake: None
) -> None:
    """A service of an OGC services entry read through its entry only: the
    entry's stored description holds the fields in its part."""
    tiles = ServiceDescription(
        kind="ogcapi_tiles",
        address="https://geo.example.org/ogc/tiles/v1",
        title="Tiles",
        multiple=True,
        mode="live",
        direct=False,
        layers=[
            ServiceLayer(
                name="gebaeude/buildings",
                title="buildings",
                group_id="gebaeude",
                tileset="WebMercatorQuad",
                fields={"height": "number", "name": "string", "open": "boolean"},
            )
        ],
    )
    entry = ServiceDescription(
        kind="ogc",
        address="https://geo.example.org/geoserver/ows",
        title="Entry",
        multiple=True,
        mode="live",
        direct=False,
        offers=[
            OgcOffer(kind="ogcapi_tiles", url=tiles.address, version=None, count=1)
        ],
        parts={"ogcapi_tiles": tiles},
    )
    store.layers[LAYER] = _linked(
        OgcApiTilesResource(
            collection="gebaeude", tileset="WebMercatorQuad", source_layer="buildings"
        ),
        _record(CONNECTION, "ogcapi_tiles", ENTRY),
    )
    store.stored[ENTRY] = _stored(entry)
    r = client.get(f"/collections/{LAYER}/queryables")
    assert r.status_code == 200
    properties = r.json()["properties"]
    assert {name: prop["type"] for name, prop in properties.items()} == {
        "height": "number",
        "name": "string",
        "open": "boolean",
    }


def test_other_layers_stay_not_found(
    client: TestClient, store: FakeStore, no_table: None
) -> None:
    # A raster layer drawn from a connection has no table either: 404.
    store.layers[LAYER] = _linked(
        WmsResource(layers=["a"]), _record(CONNECTION, "wms", CONNECTION)
    )
    assert client.get(f"/collections/{LAYER}/queryables").status_code == 404
    # No connection layer at all: the 404 of the table lookup stands.
    store.layers.clear()
    assert client.get(f"/collections/{LAYER}/queryables").status_code == 404
    # A source layer no description lists: no field to give.
    store.layers[LAYER] = _linked(
        VectorTileResource(source_layer="missing"),
        _record(CONNECTION, "vector_tiles", CONNECTION),
    )
    store.stored[CONNECTION] = _stored(_tilejson_description())
    r = client.get(f"/collections/{LAYER}/queryables")
    assert r.status_code == 200
    assert r.json()["properties"] == {}


def test_a_store_failure_falls_back_to_the_table(
    client: TestClient,
    store: FakeStore,
    no_table: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(layer_id: str, *, fresh: bool = False) -> Any:
        raise RuntimeError("no pool")

    monkeypatch.setattr(store, "layer", broken)
    assert client.get(f"/collections/{LAYER}/queryables").status_code == 404


def test_temp_layers_skip_the_store(
    client: TestClient, store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``?temp=true`` (a workflow preview) never asks the connection store
    and reaches the table lookup with ``temp``, as before."""
    asked: list[bool] = []

    async def table_lookup(collection_id: str, temp: bool = False) -> Any:
        asked.append(temp)
        raise HTTPException(status_code=404, detail="Collection not found")

    async def never(layer_id: str, *, fresh: bool = False) -> Any:
        raise AssertionError("the connection store was asked")

    monkeypatch.setattr(metadata, "get_layer_info", table_lookup)
    monkeypatch.setattr(store, "layer", never)
    assert client.get(f"/collections/{LAYER}/queryables?temp=true").status_code == 404
    assert asked == [True]
