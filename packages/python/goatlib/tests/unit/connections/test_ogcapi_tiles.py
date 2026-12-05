"""OGC API Tiles: the vector tilesets of an OGC API's collections, one layer
per source layer, drawn in WebMercatorQuad only."""

import json
from pathlib import Path
from typing import Any

import pytest
from goatlib.connections.base import Adapter
from goatlib.connections.documents import DOCUMENT_MAX_BYTES, DocumentRefused
from goatlib.connections.model import (
    FetchedDocument,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.ogcapi_tiles import ADAPTER, OgcApiTilesAdapter
from goatlib.connections.registry import adapter_for
from goatlib.connections.resources import OgcApiTilesResource, parse_resource

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections" / "ogc"

API = "https://geo.example.org/ogc/v1"
LANDING = f"{API}?f=json"
CONFORMANCE = f"{API}/conformance?f=json"
COLLECTIONS = f"{API}/collections?f=json"
GEBAEUDE_TILES = f"{API}/collections/gebaeude/tiles?f=json"
GEBAEUDE_WMQ = f"{API}/collections/gebaeude/tiles/WebMercatorQuad?f=json"
TEMPLATE = f"{API}/collections/gebaeude/tiles/WebMercatorQuad/{{z}}/{{y}}/{{x}}?f=mvt"

# Checked by mypy against the protocol, parameter names and keywords included.
ADAPTERS: tuple[Adapter, ...] = (OgcApiTilesAdapter(),)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def doc(url: str, body: bytes, status: int = 200) -> FetchedDocument:
    return FetchedDocument(url=url, status=status, body=body)


def documents(tiles: bytes | None = None) -> dict[str, FetchedDocument]:
    return {
        LANDING: doc(LANDING, fixture("ogcapi-landing.json")),
        CONFORMANCE: doc(CONFORMANCE, fixture("ogcapi-conformance.json")),
        COLLECTIONS: doc(COLLECTIONS, fixture("ogcapi-collections.json")),
        GEBAEUDE_TILES: doc(
            GEBAEUDE_TILES, tiles or fixture("ogcapi-tiles-vector.json")
        ),
    }


def parse(tiles: bytes | None = None) -> ServiceDescription:
    return ADAPTER.parse(API, documents(tiles))


def vector_tilesets() -> dict[str, Any]:
    value: dict[str, Any] = json.loads(fixture("ogcapi-tiles-vector.json"))
    return value


def test_registry() -> None:
    assert adapter_for("ogcapi_tiles") is ADAPTER
    assert ADAPTER.kind == "ogcapi_tiles"
    assert ADAPTER.detect(API) is None


def test_documents_in_rounds() -> None:
    assert ADAPTER.documents(API, {}) == [LANDING, CONFORMANCE, COLLECTIONS]
    have = documents()
    del have[GEBAEUDE_TILES]
    # Only collections that link vector or map tilesets are asked for theirs.
    assert ADAPTER.documents(API, have) == [GEBAEUDE_TILES]
    assert ADAPTER.documents(API, documents()) == []


def test_collections_address() -> None:
    for typed in (f"{API}/collections", f"{API}/collections/", f"{API}/"):
        assert ADAPTER.documents(typed, {}) == [LANDING, CONFORMANCE, COLLECTIONS]
        assert parse_at(typed).address == API


def parse_at(address: str) -> ServiceDescription:
    return ADAPTER.parse(address, documents())


def test_server_parameters_kept() -> None:
    keyed = f"{API}?apikey=abc&f=html"
    assert ADAPTER.documents(keyed, {}) == [
        f"{API}?apikey=abc&f=json",
        f"{API}/conformance?apikey=abc&f=json",
        f"{API}/collections?apikey=abc&f=json",
    ]


def test_vector_tileset_layers() -> None:
    d = parse()
    assert (d.kind, d.address, d.title, d.mode, d.multiple, d.direct) == (
        "ogcapi_tiles",
        API,
        "Musterstadt OGC API",
        "live",
        True,
        False,
    )
    assert d.tile_format == "mvt"
    # The WebMercatorQuad tileset is read; the WorldCRS84Quad one beside it
    # lists the same source layers and adds none.
    assert [layer.name for layer in d.layers] == [
        "gebaeude/buildings",
        "gebaeude/building_parts",
        "gebaeude/roof_lines",
        "gebaeude/entrances",
        "gebaeude/addresses",
        "gebaeude/construction_sites",
    ]
    buildings = d.layer("gebaeude/buildings")
    assert buildings is not None
    assert buildings.geometry_type == "polygon"
    assert buildings.fields == {"height": "number"}
    assert buildings.fields_known is True
    assert (buildings.title, buildings.tileset) == ("Gebäude", "WebMercatorQuad")
    assert (buildings.group_id, buildings.group_title) == ("gebaeude", "Gebäude")
    assert (buildings.minzoom, buildings.maxzoom) == (12, 18)
    assert buildings.bbox == (11.36, 48.06, 11.72, 48.25)
    assert buildings.refusal is None
    parts = d.layer("gebaeude/building_parts")
    assert parts is not None
    assert parts.fields == {"height": "number", "levels": "integer"}
    # Without zooms of its own a layer takes the tileset's limits.
    assert (parts.minzoom, parts.maxzoom) == (10, 11)
    kinds = [layer.geometry_type for layer in d.layers]
    assert kinds == ["polygon", "polygon", "line", "point", "point", "polygon"]


def test_raster_tileset_refused() -> None:
    d = parse(fixture("ogcapi-tiles-raster.json"))
    [layer] = d.layers
    assert layer.refusal is not None and layer.refusal.reason == "format"
    assert (layer.name, layer.tileset) == ("gebaeude", "WebMercatorQuad")


def test_other_tms_refused() -> None:
    d = parse(fixture("ogcapi-tiles-other-tms.json"))
    assert [layer.name for layer in d.layers] == [
        "gebaeude/buildings",
        "gebaeude/building_parts",
    ]
    for layer in d.layers:
        assert layer.refusal is not None and layer.refusal.reason == "projection"
        assert layer.tileset == "WorldCRS84Quad"


def test_tiles_template() -> None:
    d = parse()
    resource = OgcApiTilesResource(
        collection="gebaeude", tileset="WebMercatorQuad", source_layer="buildings"
    )
    request = ADAPTER.map_request(d, resource, delivery="browser", connection_host=None)
    assert request is not None
    assert request.template == TEMPLATE
    assert request.legend_urls == []
    served = ADAPTER.map_request(
        d, resource, delivery="server", connection_host="geo.example.org"
    )
    assert served is not None and served.template == TEMPLATE
    for host in (None, "other.example.org"):
        assert (
            ADAPTER.map_request(d, resource, delivery="server", connection_host=host)
            is None
        )
    for missing in (
        resource.model_copy(update={"source_layer": "nothing"}),
        resource.model_copy(update={"tileset": "WorldCRS84Quad"}),
    ):
        assert (
            ADAPTER.map_request(d, missing, delivery="browser", connection_host=None)
            is None
        )
    refused = parse(fixture("ogcapi-tiles-raster.json"))
    raster = OgcApiTilesResource(
        collection="gebaeude", tileset="WebMercatorQuad", source_layer=""
    )
    assert (
        ADAPTER.map_request(refused, raster, delivery="browser", connection_host=None)
        is None
    )


def test_default_resource() -> None:
    d = parse()
    assert ADAPTER.default_resource(d, ["gebaeude/roof_lines"]) == OgcApiTilesResource(
        collection="gebaeude", tileset="WebMercatorQuad", source_layer="roof_lines"
    )
    with pytest.raises(ValueError):
        ADAPTER.default_resource(d, [])
    with pytest.raises(ValueError):
        ADAPTER.default_resource(d, ["gebaeude/nothing"])


def test_resource_model() -> None:
    resource = parse_resource(
        "ogcapi_tiles",
        {"collection": None, "tileset": "WebMercatorQuad", "source_layer": "b"},
    )
    assert resource == OgcApiTilesResource(
        collection=None, tileset="WebMercatorQuad", source_layer="b"
    )
    with pytest.raises(ValueError):
        parse_resource("ogcapi_tiles", {"tileset": "x", "source_layer": "b", "url": ""})


def test_layers_from_tileset_metadata() -> None:
    # A tilesets list without layers: the WebMercatorQuad tileset's own
    # metadata is read for them, one round later.
    listing = vector_tilesets()
    metadata = dict(listing["tilesets"][0])
    for tileset in listing["tilesets"]:
        del tileset["layers"]
    have = documents(json.dumps(listing).encode())
    assert ADAPTER.documents(API, have) == [GEBAEUDE_WMQ]
    have[GEBAEUDE_WMQ] = doc(GEBAEUDE_WMQ, json.dumps(metadata).encode())
    assert ADAPTER.documents(API, have) == []
    d = ADAPTER.parse(API, have)
    assert len(d.layers) == 6
    assert d.layers[0].fields == {"height": "number"}


def test_tileset_without_layers_anywhere() -> None:
    listing = vector_tilesets()
    for tileset in listing["tilesets"]:
        del tileset["layers"]
    have = documents(json.dumps(listing).encode())
    have[GEBAEUDE_WMQ] = doc(GEBAEUDE_WMQ, b"not json", status=404)
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(API, have)
    assert refused.value.reason == "empty"


def test_layer_without_schema_has_unknown_fields() -> None:
    listing = vector_tilesets()
    del listing["tilesets"][0]["layers"][0]["propertiesSchema"]
    d = parse(json.dumps(listing).encode())
    assert (d.layers[0].fields, d.layers[0].fields_known) == ({}, False)


def test_template_on_another_host_kept_for_the_browser() -> None:
    listing = vector_tilesets()
    for link in listing["tilesets"][0]["links"]:
        link["href"] = link["href"].replace("geo.example.org", "tiles.example.org")
    d = parse(json.dumps(listing).encode())
    resource = ADAPTER.default_resource(d, ["gebaeude/buildings"])
    browser = ADAPTER.map_request(d, resource, delivery="browser", connection_host=None)
    assert browser is not None and browser.template.startswith(
        "https://tiles.example.org/"
    )
    assert (
        ADAPTER.map_request(
            d, resource, delivery="server", connection_host="geo.example.org"
        )
        is None
    )


def test_tileset_without_tiles_link() -> None:
    listing = vector_tilesets()
    listing["tilesets"][0]["links"] = [
        link for link in listing["tilesets"][0]["links"] if link["rel"] != "item"
    ]
    d = parse(json.dumps(listing).encode())
    assert {layer.refusal.reason for layer in d.layers if layer.refusal} == {"no_tiles"}
    assert all(layer.refusal for layer in d.layers)


def test_other_placeholder_refused() -> None:
    listing = vector_tilesets()
    for link in listing["tilesets"][0]["links"]:
        if link["rel"] == "item":
            link["href"] = link["href"].replace("?f=mvt", "?f=mvt&style={styleId}")
    d = parse(json.dumps(listing).encode())
    assert all(
        layer.refusal is not None and layer.refusal.reason == "format"
        for layer in d.layers
    )


def test_not_json_unrecognised() -> None:
    have = documents()
    have[COLLECTIONS] = doc(COLLECTIONS, b"<!DOCTYPE html><html></html>")
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(API, have)
    assert refused.value.reason == "unrecognised"
    assert ADAPTER.documents(API, have) == []


def test_collections_failed_unreachable() -> None:
    have = documents()
    have[COLLECTIONS] = doc(COLLECTIONS, b"", status=503)
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(API, have)
    assert (refused.value.reason, refused.value.upstream_status) == (
        "unreachable",
        503,
    )


def test_no_tiled_collection_empty() -> None:
    collections = json.loads(fixture("ogcapi-collections.json"))
    collections["collections"] = collections["collections"][1:]
    have = documents()
    have[COLLECTIONS] = doc(COLLECTIONS, json.dumps(collections).encode())
    del have[GEBAEUDE_TILES]
    assert ADAPTER.documents(API, have) == []
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(API, have)
    assert refused.value.reason == "empty"


def test_document_size_cap() -> None:
    have = documents()
    have[GEBAEUDE_TILES] = doc(GEBAEUDE_TILES, b" " * (DOCUMENT_MAX_BYTES + 1))
    with pytest.raises(DocumentRefused) as refused:
        ADAPTER.parse(API, have)
    assert refused.value.reason == "too_large"


def test_too_many_tiled_collections() -> None:
    from goatlib.connections.ogcapi_tiles import TILESET_LISTS_MAX

    collections = json.loads(fixture("ogcapi-collections.json"))
    first = collections["collections"][0]
    collections["collections"] = [
        {**first, "id": f"c{n}"} for n in range(TILESET_LISTS_MAX + 1)
    ]
    have = documents()
    have[COLLECTIONS] = doc(COLLECTIONS, json.dumps(collections).encode())
    assert ADAPTER.documents(API, have) == []
    with pytest.raises(DocumentRefused):
        ADAPTER.parse(API, have)


def test_long_names_skipped_and_titles_cut() -> None:
    from goatlib.connections.limits import NAME_MAX_CHARS

    listing = vector_tilesets()
    layers = listing["tilesets"][0]["layers"]
    layers[0]["id"] = "x" * NAME_MAX_CHARS
    layers[1]["title"] = "T" * (NAME_MAX_CHARS + 10)
    layers[1]["propertiesSchema"]["properties"]["y" * (NAME_MAX_CHARS + 1)] = {
        "type": "string"
    }
    d = parse(json.dumps(listing).encode())
    assert [layer.name for layer in d.layers][0] == "gebaeude/building_parts"
    assert len(d.layers[0].title) == NAME_MAX_CHARS
    assert set(d.layers[0].fields) == {"height", "levels"}


def _metadata_only_listing() -> tuple[bytes, bytes]:
    """The vector fixture as real servers send it: the tilesets list names no
    source layers, the WebMercatorQuad tileset's metadata does."""
    listing = vector_tilesets()
    metadata = dict(listing["tilesets"][0])
    for tileset in listing["tilesets"]:
        del tileset["layers"]
    return json.dumps(listing).encode(), json.dumps(metadata).encode()


def test_bad_tilesets_list_skips_its_collection_only() -> None:
    collections = json.loads(fixture("ogcapi-collections.json"))
    first = collections["collections"][0]
    collections["collections"].insert(
        0,
        {
            **first,
            "id": "aaa",
            "links": [
                {**link, "href": link["href"].replace("gebaeude", "aaa")}
                for link in first["links"]
            ],
        },
    )
    listing, metadata = _metadata_only_listing()
    have = documents(listing)
    have[COLLECTIONS] = doc(COLLECTIONS, json.dumps(collections).encode())
    aaa = f"{API}/collections/aaa/tiles?f=json"
    have[aaa] = doc(aaa, b"<html>oops</html>")
    assert ADAPTER.documents(API, have) == [GEBAEUDE_WMQ]
    have[GEBAEUDE_WMQ] = doc(GEBAEUDE_WMQ, metadata)
    d = ADAPTER.parse(API, have)
    assert [layer.group_id for layer in d.layers] == ["gebaeude"] * 6


@pytest.mark.parametrize(
    ("answer", "reason", "status"),
    [
        (FetchedDocument(url=COLLECTIONS, failure="refused"), "refused_address", None),
        (
            FetchedDocument(url=COLLECTIONS, status=401, body=b""),
            "refused_sign_in",
            401,
        ),
        (
            FetchedDocument(url=COLLECTIONS, status=403, body=b""),
            "refused_sign_in",
            403,
        ),
        (FetchedDocument(url=COLLECTIONS, failure="timeout"), "unreachable", None),
    ],
)
def test_first_document_reasons(
    answer: FetchedDocument, reason: str, status: int | None
) -> None:
    have = documents()
    have[COLLECTIONS] = answer
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(API, have)
    assert (refused.value.reason, refused.value.upstream_status) == (reason, status)


def test_read_budget_stops_and_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    from goatlib.connections import inspect, ogcapi_tiles

    listing, _ = _metadata_only_listing()
    have = documents(listing)
    used = sum(len(document.body or b"") for document in have.values())
    for module in (inspect, ogcapi_tiles):
        monkeypatch.setattr(module, "INSPECT_MAX_BYTES", used - 1)
    # Past the budget nothing more is asked, and a read cut short is refused.
    assert ADAPTER.documents(API, have) == []
    with pytest.raises(DocumentRefused) as refused:
        ADAPTER.parse(API, have)
    assert refused.value.reason == "too_large"
    with pytest.raises(ServiceRefused) as stopped:
        inspect.inspect_step(API, kind="ogcapi_tiles", documents=have)
    assert stopped.value.reason == "document_refused"
    # A read that had everything it needs is kept.
    complete = documents()
    for module in (inspect, ogcapi_tiles):
        monkeypatch.setattr(module, "INSPECT_MAX_BYTES", 1)
    assert len(ADAPTER.parse(API, complete).layers) == 6


def test_read_budget_constants() -> None:
    from goatlib.connections.limits import INSPECT_MAX_BYTES
    from goatlib.connections.ogcapi_tiles import TILESET_LISTS_MAX

    assert (INSPECT_MAX_BYTES, TILESET_LISTS_MAX) == (64 * 2**20, 40)


def test_map_only_collection_listed_without_request() -> None:
    collections = json.loads(fixture("ogcapi-collections.json"))
    collections["collections"][1]["links"].append(
        {
            "rel": "http://www.opengis.net/def/rel/ogc/1.0/tilesets-map",
            "type": "application/json",
            "href": f"{API}/collections/schulen/map/tiles?f=json",
        }
    )
    have = documents()
    have[COLLECTIONS] = doc(COLLECTIONS, json.dumps(collections).encode())
    del have[GEBAEUDE_TILES]
    assert ADAPTER.documents(API, have) == [GEBAEUDE_TILES]
    have = documents()
    have[COLLECTIONS] = doc(COLLECTIONS, json.dumps(collections).encode())
    d = ADAPTER.parse(API, have)
    schulen = d.layer("schulen")
    assert schulen is not None and schulen.refusal is not None
    assert (schulen.refusal.reason, schulen.tileset) == ("format", None)
    assert len(d.layers) == 7


def test_workspace_collection_ids() -> None:
    # GeoServer names collections workspace:layer.
    collections = json.loads(fixture("ogcapi-collections.json"))
    collections["collections"] = collections["collections"][:1]
    collections["collections"][0]["id"] = "stadt:gebaeude"
    tiles = f"{API}/collections/stadt:gebaeude/tiles?f=json"
    have = documents()
    have[COLLECTIONS] = doc(COLLECTIONS, json.dumps(collections).encode())
    del have[GEBAEUDE_TILES]
    assert ADAPTER.documents(API, have) == [tiles]
    have[tiles] = doc(tiles, fixture("ogcapi-tiles-vector.json"))
    d = ADAPTER.parse(API, have)
    assert d.layers[0].name == "stadt:gebaeude/buildings"
    assert ADAPTER.default_resource(d, ["stadt:gebaeude/buildings"]) == (
        OgcApiTilesResource(
            collection="stadt:gebaeude",
            tileset="WebMercatorQuad",
            source_layer="buildings",
        )
    )
