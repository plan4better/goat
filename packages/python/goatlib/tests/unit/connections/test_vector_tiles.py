"""Vector tiles: a TileJSON, a PMTiles file read by two byte ranges, or a
bare ``{z}/{x}/{y}.pbf`` template read from one sample tile."""

import gzip
import json
import struct
from pathlib import Path
from typing import Any

import pytest
from goatlib.connections.base import Adapter
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.inspect import (
    MAX_ROUNDS,
    Described,
    NeedDocuments,
    for_browser,
    for_storage,
    inspect_step,
    resolve,
)
from goatlib.connections.limits import INSPECT_MAX_BYTES
from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.registry import adapter_for, detect_direct, kind_of_address
from goatlib.connections.resources import VectorTileResource, parse_resource
from goatlib.connections.vector_tiles import (
    ADAPTER,
    PMTILES_HEADER_BYTES,
    PMTILES_METADATA_JSON_MAX,
    PMTILES_METADATA_MAX,
    RANGE_FRAGMENT,
    SAMPLE_TILE_MAX,
    TILE_MAX,
    VectorTilesAdapter,
    tile_of,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections" / "vector_tiles"

TILEJSON = "https://t.example.org/basiskarte/tiles.json"
PMTILES = "https://t.example.org/basiskarte.pmtiles"
HEAD_URL = f"{PMTILES}#range=0-16383"
META_URL = f"{PMTILES}#range=222-1221"
TEMPLATE = "https://t.example.org/basis/{z}/{x}/{y}.pbf"
SAMPLE_URL = "https://t.example.org/basis/14/8192/8192.pbf"

# Checked by mypy against the protocol, parameter names and keywords included.
ADAPTERS: tuple[Adapter, ...] = (VectorTilesAdapter(),)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def doc(url: str, body: bytes | None, status: int | None = 200) -> FetchedDocument:
    return FetchedDocument(url=url, status=status, body=body)


def tilejson() -> dict[str, Any]:
    value: dict[str, Any] = json.loads(fixture("tiles.json"))
    return value


def parse_tilejson(value: dict[str, Any] | None = None) -> ServiceDescription:
    body = json.dumps(value if value is not None else tilejson()).encode()
    return ADAPTER.parse(TILEJSON, {TILEJSON: doc(TILEJSON, body)})


def pmtiles_documents(head: bytes | None = None) -> dict[str, FetchedDocument]:
    return {
        HEAD_URL: doc(HEAD_URL, head or fixture("basiskarte.pmtiles.head"), 206),
        META_URL: doc(META_URL, fixture("metadata.json.gz"), 206),
    }


def head_with(**changes: tuple[str, int, Any]) -> bytes:
    data = bytearray(fixture("basiskarte.pmtiles.head"))
    for fmt, offset, value in changes.values():
        struct.pack_into(fmt, data, offset, value)
    return bytes(data)


def run(address: str, served: dict[str, FetchedDocument]) -> tuple[Described, int]:
    """``inspect_step`` in rounds as geoapi drives it, the documents served
    from ``served``."""
    have: dict[str, FetchedDocument] = {}
    for rounds in range(MAX_ROUNDS + 1):
        step = inspect_step(address, kind=None, documents=have)
        if isinstance(step, Described):
            return step, rounds
        for url in step.urls:
            have[url] = served[url]
    raise AssertionError("more rounds than MAX_ROUNDS")


# --- which addresses are vector tiles ---------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://t.example.org/basis/{z}/{x}/{y}.pbf",
        "https://t.example.org/basis/{z}/{x}/{y}.mvt?key=a",
        "https://t.example.org/basiskarte.pmtiles",
        "https://t.example.org/basiskarte/tiles.json",
    ],
)
def test_vector_not_xyz(url: str) -> None:
    assert kind_of_address(url) == "vector_tiles"
    step = inspect_step(url, kind=None, documents={})
    # Never described as xyz: the vector tiles adapter asks for its document.
    assert isinstance(step, NeedDocuments) and step.urls


def test_png_template_still_xyz() -> None:
    assert kind_of_address("https://t.example.org/{z}/{x}/{y}.png") is None
    direct = detect_direct("https://t.example.org/{z}/{x}/{y}.png")
    assert direct is not None and direct.kind == "xyz"


@pytest.mark.parametrize(
    "url",
    [
        "https://t.example.org/{z}/{x}/{y}",
        "https://t.example.org/basiskarte.json",
        "https://t.example.org/tiles/style.json",
        "https://t.example.org/tiles.json.png",
        "https://geo.example.org/dem.tif",
        "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities",
        "ftp://t.example.org/basiskarte.pmtiles",
        "basiskarte.pmtiles",
        "https://[::1/tiles.json",
        "",
    ],
)
def test_other_addresses(url: str) -> None:
    assert kind_of_address(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://t.example.org/BASISKARTE.PMTiles?sig=abc",
        "https://t.example.org/data/tilejson.json",
        "https://t.example.org/a/{z}/{x}/{y}.MVT",
        "  https://t.example.org/basiskarte.pmtiles  ",
    ],
)
def test_more_vector_addresses(url: str) -> None:
    assert kind_of_address(url) == "vector_tiles"


def test_explicit_kind_wins() -> None:
    # A client that sends kind xyz for a .pbf template keeps phase 1's answer.
    step = inspect_step(TEMPLATE, kind="xyz", documents={})
    assert isinstance(step, Described) and step.description.kind == "xyz"


def test_registry() -> None:
    assert adapter_for("vector_tiles") is ADAPTER
    assert ADAPTER.kind == "vector_tiles"
    assert ADAPTER.detect(TEMPLATE) is None


def test_constants() -> None:
    assert RANGE_FRAGMENT == "#range="
    assert PMTILES_HEADER_BYTES == 16384
    assert PMTILES_METADATA_MAX == 2**20
    assert SAMPLE_TILE_MAX == 2 * 2**20
    assert TILE_MAX == 10 * 2**20


# --- TileJSON ----------------------------------------------------------------


def test_tilejson() -> None:
    d = parse_tilejson()
    assert d.kind == "vector_tiles" and d.address == TILEJSON
    assert [layer.name for layer in d.layers] == ["buildings", "roads", "pois"]
    assert d.layers[0].fields == {"height": "Number"}
    assert d.layers[1].fields == {"class": "String", "name": "String"}
    assert [layer.geometry_type for layer in d.layers] == ["polygon", "line", "point"]
    assert all(layer.fields_known and layer.refusal is None for layer in d.layers)
    assert d.tile_template is not None
    assert d.tile_template.endswith("{z}/{x}/{y}.pbf")
    assert d.tile_template == "https://t.example.org/basiskarte/{z}/{x}/{y}.pbf"
    assert d.tile_format == "mvt"
    assert (d.minzoom, d.maxzoom) == (0, 14)
    assert (d.layers[0].minzoom, d.layers[0].maxzoom) == (0, 14)
    assert d.attribution == "Fixture data"
    assert d.title == "Basiskarte"
    assert d.version == "3.0.0"
    assert d.multiple and d.mode == "live" and not d.direct
    assert d.layers[0].bbox == tuple(tilejson()["bounds"])


def test_tilejson_documents() -> None:
    assert ADAPTER.documents(TILEJSON, {}) == [TILEJSON]
    described, rounds = run(TILEJSON, {TILEJSON: doc(TILEJSON, fixture("tiles.json"))})
    assert rounds == 1
    assert [layer.name for layer in described.description.layers] == [
        "buildings",
        "roads",
        "pois",
    ]


def test_tilejson_explicit_kind_any_address() -> None:
    # Any address read as vector tiles that is neither PMTiles nor a template
    # is read as a TileJSON.
    url = "https://t.example.org/api/tilejson?layer=basis"
    step = inspect_step(url, kind="vector_tiles", documents={})
    assert isinstance(step, NeedDocuments) and step.urls == [url]


def test_tilejson_relative_template_and_layer_zooms() -> None:
    value = tilejson()
    value["tiles"] = ["../tiles/{z}/{x}/{y}.mvt?key=a"]
    value["vector_layers"][2]["minzoom"] = 12
    d = parse_tilejson(value)
    assert d.tile_template == "https://t.example.org/tiles/{z}/{x}/{y}.mvt?key=a"
    assert (d.layers[2].minzoom, d.layers[2].maxzoom) == (12, 14)


def test_tilejson_without_tilestats() -> None:
    value = tilejson()
    del value["tilestats"]
    d = parse_tilejson(value)
    assert [layer.geometry_type for layer in d.layers] == [None, None, None]


@pytest.mark.parametrize(
    ("tiles", "reason"),
    [
        ([], "no_tiles"),
        (["https://t.example.org/{z}/{x}.pbf"], "format"),
        (["https://t.example.org/{z}/{x}/{y}/{key}.pbf"], "format"),
        (["ftp://t.example.org/{z}/{x}/{y}.pbf"], "format"),
        (["https://t.example.org/" + "a" * 5000 + "/{z}/{x}/{y}.pbf"], "format"),
        ([42], "format"),
    ],
)
def test_tilejson_bad_tiles(tiles: list[Any], reason: str) -> None:
    value = tilejson()
    value["tiles"] = tiles
    d = parse_tilejson(value)
    assert {layer.refusal.reason for layer in d.layers if layer.refusal} == {reason}
    assert len(d.layers) == 3 and d.tile_template is None


def test_tilejson_tms_scheme_refused() -> None:
    value = tilejson()
    value["scheme"] = "tms"
    d = parse_tilejson(value)
    assert all(
        layer.refusal is not None and layer.refusal.reason == "grid"
        for layer in d.layers
    )


def test_tilejson_without_vector_layers() -> None:
    # A raster TileJSON: listed once, refused as a format GOAT cannot draw.
    value = tilejson()
    del value["vector_layers"]
    value["tiles"] = ["https://t.example.org/{z}/{x}/{y}.png"]
    d = parse_tilejson(value)
    assert len(d.layers) == 1
    assert d.layers[0].refusal is not None and d.layers[0].refusal.reason == "format"


@pytest.mark.parametrize(
    "body",
    [b"<html></html>", b"[1, 2]", b'{"name": "no tiles"}', b'{"tiles": "x"}'],
)
def test_not_a_tilejson(body: bytes) -> None:
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(TILEJSON, {TILEJSON: doc(TILEJSON, body)})
    assert refused.value.reason == "unrecognised"


def test_tilejson_field_and_layer_bounds() -> None:
    value = tilejson()
    value["vector_layers"] = [
        {"id": "x" * 256, "fields": {}},
        {"id": "", "fields": {}},
        {"id": 7},
        "not an object",
        {"id": "ok", "fields": {f"f{n}": "String" for n in range(300)}},
        {"id": "ok", "fields": {}},
        {"id": "typed", "fields": {"a": 5, "y" * 256: "String", "b": "z" * 300}},
    ]
    d = parse_tilejson(value)
    assert [layer.name for layer in d.layers] == ["ok", "typed"]
    assert len(d.layers[0].fields) == 256
    assert d.layers[1].fields == {"a": "unknown", "b": "z" * 255}


def test_tilejson_no_usable_layer() -> None:
    value = tilejson()
    value["vector_layers"] = [{"id": ""}]
    with pytest.raises(ServiceRefused) as refused:
        parse_tilejson(value)
    assert refused.value.reason == "empty"


def test_tilejson_bad_bounds_and_zooms() -> None:
    value = tilejson()
    value["bounds"] = [0, 0, 200, 10]
    value["minzoom"] = "zero"
    value["maxzoom"] = 31
    value["attribution"] = "a" * 2000
    d = parse_tilejson(value)
    assert d.layers[0].bbox is None
    assert (d.minzoom, d.maxzoom) == (None, None)
    assert d.attribution is not None and len(d.attribution) == 1024


@pytest.mark.parametrize(
    ("fetched", "reason"),
    [
        (FetchedDocument(url=TILEJSON, failure="refused"), "refused_address"),
        (FetchedDocument(url=TILEJSON, status=401), "refused_sign_in"),
        (FetchedDocument(url=TILEJSON, status=403), "refused_sign_in"),
        (FetchedDocument(url=TILEJSON, status=500), "unreachable"),
        (FetchedDocument(url=TILEJSON, failure="timeout"), "unreachable"),
    ],
)
def test_tilejson_first_document_reasons(fetched: FetchedDocument, reason: str) -> None:
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(TILEJSON, {TILEJSON: fetched})
    assert refused.value.reason == reason


# --- PMTiles -----------------------------------------------------------------


def test_pmtiles_documents() -> None:
    assert ADAPTER.documents("https://t.example.org/basiskarte.pmtiles", {}) == [
        "https://t.example.org/basiskarte.pmtiles#range=0-16383"
    ]
    head = {HEAD_URL: pmtiles_documents()[HEAD_URL]}
    assert ADAPTER.documents(PMTILES, head) == [META_URL]
    assert ADAPTER.documents(PMTILES, pmtiles_documents()) == []


def test_pmtiles_fragment_of_the_address_replaced() -> None:
    assert ADAPTER.documents(f"{PMTILES}#anything", {}) == [HEAD_URL]
    signed = "https://t.example.org/basiskarte.pmtiles?sig=a%2Fb"
    assert ADAPTER.documents(signed, {}) == [f"{signed}#range=0-16383"]


def test_pmtiles_parse() -> None:
    d = ADAPTER.parse(PMTILES, pmtiles_documents())
    assert d.kind == "vector_tiles" and d.address == PMTILES
    assert sorted(
        (layer.name, layer.geometry_type, tuple(layer.fields)) for layer in d.layers
    ) == [
        ("buildings", "polygon", ("height",)),
        ("pois", "point", ("name",)),
        ("roads", "line", ("class", "name")),
    ]
    assert d.tile_format == "pmtiles" and d.tile_template is None
    assert (d.minzoom, d.maxzoom) == (0, 14)
    assert d.version == "3"
    assert d.title == "Basiskarte"
    assert d.attribution == "Fixture data"
    assert all(layer.bbox is not None for layer in d.layers)


def test_pmtiles_through_inspect_step() -> None:
    described, rounds = run(PMTILES, pmtiles_documents())
    assert rounds == 2
    assert len(described.description.layers) == 3


def test_pmtiles_server_ignoring_range() -> None:
    # A 200 carries the file from its first byte: each range is cut from it.
    whole = fixture("basiskarte.pmtiles.head")
    served = {HEAD_URL: doc(HEAD_URL, whole), META_URL: doc(META_URL, whole)}
    d = ADAPTER.parse(PMTILES, served)
    assert len(d.layers) == 3


def test_pmtiles_short_metadata_refused() -> None:
    served = pmtiles_documents()
    served[META_URL] = doc(META_URL, fixture("metadata.json.gz")[:500], 206)
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(PMTILES, served)
    assert refused.value.reason == "unrecognised"


def test_pmtiles_not_mvt() -> None:
    head = head_with(tile_type=("<B", 99, 2))
    assert ADAPTER.documents(PMTILES, {HEAD_URL: doc(HEAD_URL, head, 206)}) == []
    d = ADAPTER.parse(PMTILES, {HEAD_URL: doc(HEAD_URL, head, 206)})
    assert len(d.layers) == 1
    assert d.layers[0].name == "basiskarte"
    assert d.layers[0].refusal is not None and d.layers[0].refusal.reason == "format"


def test_pmtiles_v2_refused_through_inspect() -> None:
    head = b"PMTiles\x02" + bytes(119)
    with pytest.raises(ServiceRefused) as refused:
        inspect_step(PMTILES, kind=None, documents={HEAD_URL: doc(HEAD_URL, head)})
    assert refused.value.reason == "unrecognised"


def test_pmtiles_metadata_too_large() -> None:
    head = head_with(length=("<Q", 32, PMTILES_METADATA_MAX + 1))
    have = {HEAD_URL: doc(HEAD_URL, head, 206)}
    # The range is never asked for.
    assert ADAPTER.documents(PMTILES, have) == []
    with pytest.raises(DocumentRefused):
        ADAPTER.parse(PMTILES, have)
    with pytest.raises(ServiceRefused) as refused:
        inspect_step(PMTILES, kind=None, documents=have)
    assert refused.value.reason == "document_refused"


def test_pmtiles_without_metadata() -> None:
    head = head_with(length=("<Q", 32, 0))
    have = {HEAD_URL: doc(HEAD_URL, head, 206)}
    assert ADAPTER.documents(PMTILES, have) == []
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(PMTILES, have)
    assert refused.value.reason == "empty"


def test_pmtiles_uncompressed_and_unknown_metadata() -> None:
    metadata = gzip.decompress(fixture("metadata.json.gz"))
    head = head_with(compression=("<B", 97, 1), length=("<Q", 32, len(metadata)))
    url = f"{PMTILES}#range=222-{222 + len(metadata) - 1}"
    d = ADAPTER.parse(
        PMTILES, {HEAD_URL: doc(HEAD_URL, head, 206), url: doc(url, metadata, 206)}
    )
    assert len(d.layers) == 3
    # Brotli or zstd metadata cannot be read with the standard library.
    head = head_with(compression=("<B", 97, 3))
    d = ADAPTER.parse(
        PMTILES,
        {HEAD_URL: doc(HEAD_URL, head, 206), META_URL: pmtiles_documents()[META_URL]},
    )
    assert [layer.refusal.reason for layer in d.layers if layer.refusal] == ["format"]


def test_pmtiles_metadata_json_string() -> None:
    # Metadata converted from MBTiles keeps vector_layers in a "json" string.
    inner = json.loads(gzip.decompress(fixture("metadata.json.gz")))
    metadata = gzip.compress(
        json.dumps(
            {
                "name": "Old",
                "json": json.dumps(
                    {
                        "vector_layers": inner["vector_layers"],
                        "tilestats": inner["tilestats"],
                    }
                ),
            }
        ).encode()
    )
    head = head_with(length=("<Q", 32, len(metadata)))
    url = f"{PMTILES}#range=222-{222 + len(metadata) - 1}"
    d = ADAPTER.parse(
        PMTILES, {HEAD_URL: doc(HEAD_URL, head, 206), url: doc(url, metadata, 206)}
    )
    assert d.title == "Old" and len(d.layers) == 3
    assert {layer.geometry_type for layer in d.layers} == {"point", "line", "polygon"}


@pytest.mark.parametrize(
    ("fetched", "reason"),
    [
        (FetchedDocument(url=HEAD_URL, failure="refused"), "refused_address"),
        (FetchedDocument(url=HEAD_URL, status=401), "refused_sign_in"),
        (FetchedDocument(url=HEAD_URL, status=404), "unreachable"),
    ],
)
def test_pmtiles_first_document_reasons(fetched: FetchedDocument, reason: str) -> None:
    assert ADAPTER.documents(PMTILES, {HEAD_URL: fetched}) == []
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(PMTILES, {HEAD_URL: fetched})
    assert refused.value.reason == reason


# --- a bare template ---------------------------------------------------------


def test_tile_of() -> None:
    assert tile_of(0.0, 0.0, 14) == (8192, 8192)
    assert tile_of(11.5761, 48.1374, 14) == (8718, 5685)
    assert tile_of(-180.0, 85.06, 2) == (0, 0)
    # The poles and the antimeridian stay inside the grid.
    assert tile_of(180.0, -90.0, 14) == (16383, 16383)
    assert tile_of(-180.0, 90.0, 14) == (0, 0)


def test_template_sample_tile() -> None:
    assert ADAPTER.documents(TEMPLATE, {}) == [SAMPLE_URL]
    sample = {SAMPLE_URL: doc(SAMPLE_URL, fixture("sample-z14.mvt"))}
    d = ADAPTER.parse(TEMPLATE, sample)
    assert sorted((layer.name, layer.geometry_type) for layer in d.layers) == [
        ("buildings", "polygon"),
        ("pois", "point"),
        ("roads", "line"),
    ]
    assert all(not layer.fields_known and layer.fields == {} for layer in d.layers)
    assert d.tile_template == TEMPLATE and d.tile_format == "mvt"
    assert d.title == "t.example.org" and d.address == TEMPLATE
    described, rounds = run(TEMPLATE, sample)
    assert rounds == 1 and len(described.description.layers) == 3


def test_template_with_subdomains_and_query() -> None:
    template = "https://{s}.t.example.org/v/{z}/{x}/{y}.mvt?key=a"
    assert ADAPTER.documents(template, {}) == [
        "https://a.t.example.org/v/14/8192/8192.mvt?key=a"
    ]


@pytest.mark.parametrize(
    "template",
    [
        "https://t.example.org/{z}/{x}/{y}/{style}.pbf",
        "https://t.example.org/" + "a" * 5000 + "/{z}/{x}/{y}.pbf",
    ],
)
def test_template_unusable(template: str) -> None:
    assert ADAPTER.documents(template, {}) == []
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(template, {})
    assert refused.value.reason == "unrecognised"


@pytest.mark.parametrize(
    ("fetched", "reason"),
    [
        (doc(SAMPLE_URL, None, 404), "empty"),
        (doc(SAMPLE_URL, b"", 204), "empty"),
        (doc(SAMPLE_URL, b"", 200), "empty"),
        (doc(SAMPLE_URL, gzip.compress(b"")), "empty"),
        (doc(SAMPLE_URL, None, 401), "refused_sign_in"),
        (FetchedDocument(url=SAMPLE_URL, failure="refused"), "refused_address"),
        (doc(SAMPLE_URL, None, 500), "unreachable"),
        (doc(SAMPLE_URL, b"\x89PNG\r\n\x1a\n" + bytes(32)), "unrecognised"),
    ],
)
def test_template_sample_refusals(fetched: FetchedDocument, reason: str) -> None:
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(TEMPLATE, {SAMPLE_URL: fetched})
    assert refused.value.reason == reason


def test_template_sample_too_large() -> None:
    bomb = gzip.compress(bytes(3 * 2**20))
    with pytest.raises(ServiceRefused) as refused:
        inspect_step(TEMPLATE, kind=None, documents={SAMPLE_URL: doc(SAMPLE_URL, bomb)})
    assert refused.value.reason == "document_refused"


# --- the read budget ---------------------------------------------------------


def test_read_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    assert INSPECT_MAX_BYTES == 64 * 2**20
    monkeypatch.setattr("goatlib.connections.vector_tiles.INSPECT_MAX_BYTES", 1000)
    big = doc(HEAD_URL, fixture("basiskarte.pmtiles.head"))
    # Past the budget nothing more is asked, and the read cut short is refused.
    assert ADAPTER.documents(PMTILES, {HEAD_URL: big}) == []
    with pytest.raises(DocumentRefused) as refused:
        ADAPTER.parse(PMTILES, {HEAD_URL: big})
    assert refused.value.reason == "too_large"


# --- resources and map requests ----------------------------------------------


def test_resource() -> None:
    resource = parse_resource("vector_tiles", {"source_layer": "roads"})
    assert resource == VectorTileResource(source_layer="roads")
    with pytest.raises(ValueError):
        parse_resource("vector_tiles", {"source_layer": "roads", "url": "x"})
    d = parse_tilejson()
    assert ADAPTER.default_resource(d, ["roads"]) == resource
    with pytest.raises(ValueError):
        ADAPTER.default_resource(d, ["nothing"])
    with pytest.raises(ValueError):
        ADAPTER.default_resource(d, [])


def test_map_request() -> None:
    d = parse_tilejson()
    roads = VectorTileResource(source_layer="roads")
    browser = resolve(d, roads, delivery="browser", connection_host=None)
    assert browser is not None and browser.template == d.tile_template
    server = resolve(d, roads, delivery="server", connection_host="t.example.org")
    assert server is not None and server.template == d.tile_template
    assert (
        resolve(d, roads, delivery="server", connection_host="geo.example.org") is None
    )
    assert resolve(d, roads, delivery="server", connection_host=None) is None
    missing = VectorTileResource(source_layer="nothing")
    assert resolve(d, missing, delivery="browser", connection_host=None) is None


def test_map_request_subdomains() -> None:
    template = "https://{s}.t.example.org/v/{z}/{x}/{y}.pbf"
    sample = "https://a.t.example.org/v/14/8192/8192.pbf"
    d = ADAPTER.parse(template, {sample: doc(sample, fixture("sample-z14.mvt"))})
    roads = VectorTileResource(source_layer="roads")
    browser = resolve(d, roads, delivery="browser", connection_host=None)
    assert browser is not None and browser.template == template
    server = resolve(d, roads, delivery="server", connection_host="a.t.example.org")
    assert server is not None
    assert server.template == "https://a.t.example.org/v/{z}/{x}/{y}.pbf"


def test_map_request_refused_layer_and_pmtiles() -> None:
    value = tilejson()
    value["scheme"] = "tms"
    roads = VectorTileResource(source_layer="roads")
    refused = parse_tilejson(value)
    assert resolve(refused, roads, delivery="browser", connection_host=None) is None
    pmtiles = ADAPTER.parse(PMTILES, pmtiles_documents())
    deliveries: tuple[Delivery, ...] = ("browser", "server")
    for delivery in deliveries:
        assert (
            resolve(pmtiles, roads, delivery=delivery, connection_host="t.example.org")
            is None
        )


def test_browser_form_of_pmtiles_server_delivery() -> None:
    # PMTiles are drawn through the gateway: no layer is refused as being on
    # another host for lacking a template.
    d = ADAPTER.parse(PMTILES, pmtiles_documents())
    form = for_browser(
        d,
        delivery="server",
        address=PMTILES,
        secrets=[],
        key_param=None,
        legend_path=None,
    )
    assert [layer.refusal for layer in form.layers] == [None, None, None]


def test_browser_form_of_a_template() -> None:
    d = parse_tilejson()
    server = for_browser(
        d,
        delivery="server",
        address=TILEJSON,
        secrets=[],
        key_param=None,
        legend_path=None,
    )
    # No upstream address but the connection's own reaches the browser.
    assert server.tile_template is None
    assert [layer.refusal for layer in server.layers] == [None, None, None]
    browser = for_browser(
        d,
        delivery="browser",
        address=TILEJSON,
        secrets=[],
        key_param=None,
        legend_path=None,
    )
    assert browser.tile_template == d.tile_template
    assert browser.layers[0].browser is not None
    assert browser.layers[0].browser.template == d.tile_template


def test_storage_strips_keys_from_the_template() -> None:
    value = tilejson()
    value["tiles"] = ["https://t.example.org/v/{z}/{x}/{y}.pbf?apikey=s3cret"]
    stored = for_storage(parse_tilejson(value), secrets=["s3cret"])
    assert stored.tile_template == "https://t.example.org/v/{z}/{x}/{y}.pbf"
    assert ServiceDescription.model_validate(stored.model_dump(mode="json")) == stored


# --- a TMS template ({-y}), as the XYZ adapter reads one ----------------------


def test_tms_template_is_vector_tiles() -> None:
    template = "https://t.example.org/tms/{z}/{x}/{-y}.pbf"
    assert kind_of_address(template) == "vector_tiles"
    assert kind_of_address("https://t.example.org/tms/{z}/{x}/{-y}.MVT") == (
        "vector_tiles"
    )
    step = inspect_step(template, kind=None, documents={})
    # The row counted from the south: 2^14 - 1 - 8192.
    sample = "https://t.example.org/tms/14/8192/8191.pbf"
    assert isinstance(step, NeedDocuments) and step.urls == [sample]
    d = ADAPTER.parse(template, {sample: doc(sample, fixture("sample-z14.mvt"))})
    assert d.tile_template == template and len(d.layers) == 3
    roads = VectorTileResource(source_layer="roads")
    # {-y} stays for whoever fills the template, as for an XYZ raster.
    for request in (
        resolve(d, roads, delivery="browser", connection_host=None),
        resolve(d, roads, delivery="server", connection_host="t.example.org"),
    ):
        assert request is not None and request.template == template


def test_tms_png_template_stays_xyz() -> None:
    template = "https://t.example.org/tms/{z}/{x}/{-y}.png"
    assert kind_of_address(template) is None
    step = inspect_step(template, kind=None, documents={})
    assert isinstance(step, Described) and step.description.kind == "xyz"
    assert step.description.address == template


# --- RANGE_FRAGMENT belongs to the two PMTiles range reads alone -------------


def _urls_of(d: ServiceDescription) -> list[str]:
    """Every URL a description, its browser form and its stored form hold."""
    browser = for_browser(
        d,
        delivery="browser",
        address=d.address,
        secrets=[],
        key_param=None,
        legend_path=None,
    )
    stored = for_storage(d, secrets=[])
    urls = [d.address]
    for form in (d, browser, stored):
        urls += [form.tile_template or ""]
        urls += [layer.browser.template for layer in form.layers if layer.browser]
    return urls


@pytest.mark.parametrize(
    "typed",
    [
        "https://t.example.org/b/{z}/{x}/{y}.pbf#range=0-9",
        "https://t.example.org/b/{z}/{x}/{y}.pbf#tiles",
        "https://t.example.org/b/{z}/{x}/{-y}.mvt?key=a#range=0-9",
    ],
)
def test_typed_template_with_a_fragment_refused(typed: str) -> None:
    # Nothing is asked for: the inspection ends at once, in plain words.
    assert ADAPTER.documents(typed, {}) == []
    with pytest.raises(ServiceRefused) as refused:
        inspect_step(typed, kind=None, documents={})
    assert refused.value.reason == "invalid"
    assert refused.value.detail is not None and "#" in refused.value.detail


@pytest.mark.parametrize(
    "tiles",
    [
        "https://t.example.org/basiskarte/{z}/{x}/{y}.pbf#range=0-99",
        "../v/{z}/{x}/{y}.pbf?key=a#range=0-99",
        "https://t.example.org/v/{z}/{x}/{y}.pbf#",
    ],
)
def test_tilejson_template_fragment_dropped(tiles: str) -> None:
    value = tilejson()
    value["tiles"] = [tiles]
    d = parse_tilejson(value)
    assert d.tile_template is not None and "#" not in d.tile_template
    assert all(layer.refusal is None for layer in d.layers)
    assert not any(RANGE_FRAGMENT in url for url in _urls_of(d))


def test_only_pmtiles_ranges_carry_the_fragment() -> None:
    emitted: list[str] = []
    for address, served in (
        (TILEJSON, {TILEJSON: doc(TILEJSON, fixture("tiles.json"))}),
        (TEMPLATE, {SAMPLE_URL: doc(SAMPLE_URL, fixture("sample-z14.mvt"))}),
        (PMTILES, pmtiles_documents()),
    ):
        have: dict[str, FetchedDocument] = {}
        while urls := ADAPTER.documents(address, have):
            emitted += urls
            have.update({url: served[url] for url in urls})
        d = ADAPTER.parse(address, have)
        assert not any(RANGE_FRAGMENT in url for url in _urls_of(d))
    assert [url for url in emitted if RANGE_FRAGMENT in url] == [HEAD_URL, META_URL]


# --- the metadata range is placed and bounded --------------------------------


@pytest.mark.parametrize(
    "offset",
    [0, 126, 2**64 - 1, 2**63 - 500],
)
def test_pmtiles_bogus_metadata_offset(offset: int) -> None:
    head = head_with(offset=("<Q", 24, offset))
    have = {HEAD_URL: doc(HEAD_URL, head, 206)}
    # No bogus range reaches a request.
    assert ADAPTER.documents(PMTILES, have) == []
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(PMTILES, have)
    assert refused.value.reason == "unrecognised"


def test_pmtiles_decompressed_metadata_cap() -> None:
    assert PMTILES_METADATA_JSON_MAX == 8 * PMTILES_METADATA_MAX
    bomb = gzip.compress(b" " * (PMTILES_METADATA_JSON_MAX + 1))
    assert len(bomb) <= PMTILES_METADATA_MAX
    head = head_with(length=("<Q", 32, len(bomb)))
    url = f"{PMTILES}#range=222-{222 + len(bomb) - 1}"
    with pytest.raises(DocumentRefused) as refused:
        ADAPTER.parse(
            PMTILES, {HEAD_URL: doc(HEAD_URL, head, 206), url: doc(url, bomb, 206)}
        )
    assert refused.value.reason == "too_large"


def test_tilejson_bounds_across_the_antimeridian() -> None:
    value = tilejson()
    value["bounds"] = [170.0, -10.0, -170.0, 10.0]
    assert parse_tilejson(value).layers[0].bbox == (170.0, -10.0, -170.0, 10.0)
    value["bounds"] = [0.0, 10.0, 5.0, 10.0]
    assert parse_tilejson(value).layers[0].bbox is None
