"""The OGC services entry: one address, every service the server offers
(WMS, WMTS, WFS, OGC API Tiles), each described by its own adapter."""

import json
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from goatlib.connections.address import normalize_address
from goatlib.connections.base import Adapter
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.inspect import (
    MAX_ROUNDS,
    Described,
    for_browser,
    for_storage,
    from_storage,
    inspect_step,
    part_for_browser,
)
from goatlib.connections.model import (
    FetchedDocument,
    OgcOffer,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.ogc_server import ADAPTER, OFFER_LABEL_KEYS, OgcServerAdapter
from goatlib.connections.registry import adapter_for

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections" / "ogc"

ROOT = "https://geo.example.org/geoserver"
OWS = f"{ROOT}/ows"
GWC = f"{ROOT}/gwc/service/wmts"
TILES = f"{ROOT}/ogc/tiles/v1"
API = "https://geo.example.org/ogc/v1"

# Checked by mypy against the protocol, parameter names and keywords included.
ADAPTERS: tuple[Adapter, ...] = (OgcServerAdapter(),)


def caps(base: str, service: str) -> str:
    return f"{base}?SERVICE={service}&REQUEST=GetCapabilities"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def ogcapi_routes(api: str) -> dict[str, str]:
    """The OGC API documents under ``api``, by URL, as fixture names."""
    return {
        f"{api}?f=json": "ogcapi-landing.json",
        f"{api}/conformance?f=json": "ogcapi-conformance.json",
        f"{api}/collections?f=json": "ogcapi-collections.json",
        f"{api}/collections/gebaeude/tiles?f=json": "ogcapi-tiles-vector.json",
    }


def geoserver_routes() -> dict[str, str | int]:
    return {
        caps(OWS, "WMS"): "wms-1.3.0.xml",
        caps(OWS, "WMTS"): "gwc-wmts-1.0.0.xml",
        caps(OWS, "WFS"): "wfs-2.0.0.xml",
        caps(GWC, "WMTS"): "gwc-wmts-1.0.0.xml",
        f"{ROOT}/ogc/features/v1?f=json": 404,
        **ogcapi_routes(TILES),
    }


def fetch(url: str, routes: Mapping[str, str | int]) -> FetchedDocument:
    """The document the routes give for the URL: a fixture with status 200,
    a bare status, or 404 for any URL they do not name."""
    found = routes.get(url, 404)
    if isinstance(found, int):
        return FetchedDocument(url=url, status=found, body=b"<html>no</html>")
    return FetchedDocument(url=url, status=200, body=fixture(found))


def run(
    address: str, routes: Mapping[str, str | int], kind: str = "ogc"
) -> tuple[ServiceDescription, list[list[str]]]:
    """The description and the rounds of URLs asked, through ``inspect_step``
    as geoapi drives it: at most ``MAX_ROUNDS`` rounds."""
    documents: dict[str, FetchedDocument] = {}
    rounds: list[list[str]] = []
    for _ in range(MAX_ROUNDS + 1):
        step = inspect_step(address, kind=kind, documents=documents)  # type: ignore[arg-type]
        if isinstance(step, Described):
            return step.description, rounds
        rounds.append(step.urls)
        assert len(rounds) <= MAX_ROUNDS, rounds
        documents |= {url: fetch(url, routes) for url in step.urls}
    raise AssertionError("no description")


def parse_all(address: str, routes: Mapping[str, str | int]) -> ServiceDescription:
    return run(address, routes)[0]


def test_geoserver_offers() -> None:
    d = parse_all(OWS, geoserver_routes())
    assert d.kind == "ogc"
    assert [(o.kind, o.count) for o in d.offers] == [
        ("wms", 24),
        ("wmts", 3),
        ("wfs", 9),
        ("ogcapi_tiles", 6),
    ]
    assert d.offers[2].protocol == "wfs"
    assert [o.protocol for o in d.offers] == [None, None, "wfs", None]
    assert [o.version for o in d.offers] == ["1.3.0", "1.0.0", "2.0.0", None]
    # Found both at the KVP base and under /gwc: the KVP one is kept.
    assert [o.url for o in d.offers] == [OWS, OWS, OWS, TILES]
    assert list(d.parts) == ["wms", "wmts", "wfs", "ogcapi_tiles"]
    assert [part.kind for part in d.parts.values()] == list(d.parts)
    assert d.layers == []
    assert (d.title, d.provider, d.mode, d.multiple, d.direct) == (
        "Musterstadt Geodienste",
        "Stadt Musterstadt",
        "live",
        True,
        False,
    )
    # The WMS part read the same WFS capabilities the WFS offer was found in.
    wms = d.parts["wms"]
    assert wms.also_wfs is not None and wms.also_wfs.count == 9


def test_geoserver_rounds() -> None:
    _, rounds = run(OWS, geoserver_routes())
    first = set(rounds[0])
    assert {caps(OWS, "WMS"), caps(OWS, "WMTS"), caps(OWS, "WFS")} <= first
    assert {caps(GWC, "WMTS"), f"{TILES}?f=json"} <= first
    assert f"{ROOT}/ogc/features/v1?f=json" in first
    assert rounds[1:] == [[f"{TILES}/collections/gebaeude/tiles?f=json"]]


def test_wmts_found_at_gwc() -> None:
    routes = geoserver_routes() | {caps(OWS, "WMTS"): 400}
    d = parse_all(OWS, routes)
    wmts = next(o for o in d.offers if o.kind == "wmts")
    assert wmts.url == GWC
    assert wmts.count == 3
    assert d.parts["wmts"].address == GWC


def test_failed_probe_with_capabilities_body_left_out() -> None:
    # A status of 400 or more fails the probe whatever the body holds.
    routes = geoserver_routes() | {caps(GWC, "WMTS"): 404}
    documents = {url: fetch(url, routes) for url in routes}
    documents[caps(OWS, "WMTS")] = FetchedDocument(
        url=caps(OWS, "WMTS"), status=500, body=fixture("gwc-wmts-1.0.0.xml")
    )
    d = ADAPTER.parse(OWS, documents)
    assert [o.kind for o in d.offers] == ["wms", "wfs", "ogcapi_tiles"]


def test_pasted_capabilities_request() -> None:
    pasted = f"{ROOT}/ows?service=WMS&version=1.3.0&request=GetCapabilities"
    assert set(ADAPTER.documents(pasted, {})) == set(ADAPTER.documents(OWS, {}))
    d = parse_all(pasted, geoserver_routes())
    assert [o.kind for o in d.offers] == ["wms", "wmts", "wfs", "ogcapi_tiles"]


def test_geoserver_root_reads_ows() -> None:
    for typed in (ROOT, f"{ROOT}/", f"{ROOT}/web/"):
        assert caps(OWS, "WMS") in ADAPTER.documents(typed, {}), typed


def test_workspace_service_keeps_its_path() -> None:
    urls = ADAPTER.documents(f"{ROOT}/stadt/wms", {})
    assert caps(f"{ROOT}/stadt/wms", "WFS") in urls
    assert caps(GWC, "WMTS") in urls
    assert f"{TILES}?f=json" in urls


def test_ogcapi_address_no_kvp() -> None:
    urls = ADAPTER.documents(API, {})
    assert not any("SERVICE=" in url for url in urls)
    assert urls == [
        f"{API}?f=json",
        f"{API}/conformance?f=json",
        f"{API}/collections?f=json",
    ]
    assert ADAPTER.documents(f"{API}/collections", {}) == urls


def test_geoserver_ogc_api_address_no_kvp() -> None:
    d, rounds = run(TILES, ogcapi_routes(TILES))
    assert rounds[0] == [
        f"{TILES}?f=json",
        f"{TILES}/conformance?f=json",
        f"{TILES}/collections?f=json",
    ]
    assert not any("SERVICE=" in url for urls in rounds for url in urls)
    assert [(o.kind, o.url, o.count) for o in d.offers] == [("ogcapi_tiles", TILES, 6)]


def test_ogcapi_address_whole_read() -> None:
    d, rounds = run(API, ogcapi_routes(API))
    assert not any("SERVICE=" in url for urls in rounds for url in urls)
    assert [(o.kind, o.url, o.count) for o in d.offers] == [("ogcapi_tiles", API, 6)]
    assert d.title == "Musterstadt OGC API"
    d, rounds = run(f"{API}/collections", ogcapi_routes(API))
    assert not any("SERVICE=" in url for urls in rounds for url in urls)
    assert [o.kind for o in d.offers] == ["ogcapi_tiles"]


def test_plain_address_without_landing_reads_kvp() -> None:
    plain = "https://geo.example.org/dienste/stadt"
    routes: dict[str, str | int] = {caps(plain, "WMS"): "wms-1.3.0.xml"}
    d, rounds = run(plain, routes)
    assert rounds[0] == [
        f"{plain}?f=json",
        f"{plain}/conformance?f=json",
        f"{plain}/collections?f=json",
    ]
    assert set(rounds[1]) == {
        caps(plain, "WMS"),
        caps(plain, "WMTS"),
        caps(plain, "WFS"),
    }
    assert [(o.kind, o.url, o.count) for o in d.offers] == [("wms", plain, 24)]
    assert d.parts["wms"].also_wfs is None


def test_static_capabilities_file() -> None:
    static = "https://geo.example.org/caps/stadt-wfs.xml"
    d = parse_all(static, {static: "wfs-2.0.0.xml"})
    assert [(o.kind, o.count) for o in d.offers] == [("wfs", 9)]


@pytest.mark.parametrize("status", [404, 400, 500])
def test_no_offer(status: int) -> None:
    routes = {url: status for url in geoserver_routes()}
    with pytest.raises(ServiceRefused) as refused:
        parse_all(OWS, routes)
    assert refused.value.reason == "unrecognised"


def test_no_offer_network_failure() -> None:
    documents = {
        url: FetchedDocument(url=url, failure="network")
        for url in ADAPTER.documents(OWS, {})
    }
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(OWS, documents)
    assert refused.value.reason == "unrecognised"


def test_no_offer_sign_in_refused() -> None:
    routes = {url: 401 for url in geoserver_routes()}
    with pytest.raises(ServiceRefused) as refused:
        parse_all(OWS, routes)
    assert (refused.value.reason, refused.value.upstream_status) == (
        "refused_sign_in",
        401,
    )


def test_invalid_address() -> None:
    with pytest.raises(ServiceRefused) as refused:
        inspect_step("ftp://geo.example.org/ows", kind="ogc", documents={})
    assert refused.value.reason == "invalid"


def test_parts_round_trip() -> None:
    d = parse_all(OWS, geoserver_routes())
    dumped = d.model_dump(mode="json")
    assert dumped["offers"][0] == {
        "kind": "wms",
        "url": OWS,
        "version": "1.3.0",
        "count": 24,
        "protocol": None,
    }
    assert ServiceDescription.model_validate(dumped) == d


def test_entry_draws_nothing() -> None:
    d = parse_all(OWS, geoserver_routes())
    with pytest.raises(ValueError):
        ADAPTER.default_resource(d, ["stadt:gebaeude"])
    assert ADAPTER.detect(OWS) is None
    assert adapter_for("ogc") is ADAPTER


def test_offer_label_keys() -> None:
    assert OFFER_LABEL_KEYS == {
        "wms": "connection_offer_wms",
        "wmts": "connection_offer_wmts",
        "wfs": "connection_offer_features",
        "ogcapi_tiles": "connection_offer_vector_tiles",
    }


def test_offer_model() -> None:
    offer = OgcOffer(kind="wms", url=OWS, version="1.3.0", count=24)
    assert offer.protocol is None
    with pytest.raises(ValueError):
        OgcOffer(kind="xyz", url=OWS, version=None, count=1)  # type: ignore[arg-type]


def test_parts_too_large_together(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each part passes its own cap; together they are measured once more.
    from goatlib.connections import limits

    d = parse_all(OWS, geoserver_routes())
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", len(d.model_dump_json()) - 1)
    routes = geoserver_routes()
    documents = {url: fetch(url, routes) for url in routes}
    with pytest.raises(DocumentRefused):
        ADAPTER.parse(OWS, documents)


def test_storage_and_browser_forms_reach_the_parts() -> None:
    keyed = f"{OWS}?apikey=s3cret"
    routes = {
        f"{url.split('?')[0]}?apikey=s3cret&{url.split('?')[1]}": name
        for url, name in geoserver_routes().items()
        if url.startswith(OWS)
    }
    d = parse_all(keyed, routes)
    assert d.parts["wms"].address == keyed
    assert d.offers[0].url == keyed
    stored = for_storage(d, secrets=["s3cret"])
    dumped = stored.model_dump_json()
    assert "s3cret" not in dumped and "apikey" not in dumped
    assert stored.parts["wms"].address == OWS
    back = from_storage(stored, address=keyed)
    assert back.parts["wms"].address == keyed
    assert back.offers[0].url == keyed
    shown = for_browser(
        d,
        delivery="server",
        address=OWS,
        secrets=["s3cret"],
        key_param="apikey",
        legend_path=None,
    )
    assert "s3cret" not in shown.model_dump_json()
    assert shown.parts["wms"].get_map_base is None
    browser = for_browser(
        d,
        delivery="browser",
        address=keyed,
        secrets=[],
        key_param="apikey",
        legend_path=None,
    )
    layer = browser.parts["wms"].layers[0]
    assert layer.browser is not None and "apikey" not in layer.browser.template


def test_server_form_of_a_part_names_the_entry_address() -> None:
    """In server delivery no part's form names the address its service was
    found at: it names the entry's own address, as the entry's form does.
    Browser delivery keeps each part's address, which the browser reads."""
    d = parse_all(OWS, geoserver_routes())
    asked: list[str] = []

    def per_offer(kind: str) -> Callable[[str, int], str]:
        asked.append(kind)
        return lambda layer, n: f"/legend/{kind}/{layer}/{n}"

    shown = for_browser(
        d,
        delivery="server",
        address=OWS,
        secrets=[],
        key_param=None,
        legend_path=None,
        part_legend_path=per_offer,
    )
    assert asked == ["wms", "wmts", "wfs", "ogcapi_tiles"]
    assert {kind: part.address for kind, part in shown.parts.items()} == {
        kind: OWS for kind in d.parts
    }
    dumped = shown.model_dump_json(exclude={"offers"})
    assert GWC not in dumped and TILES not in dumped
    wms = shown.parts["wms"].layers[0]
    assert wms.styles[0].legend_url == f"/legend/wms/{wms.name}/0"
    # The host check still reads the part's own address: no layer of a
    # part on the entry's host is refused for it.
    assert all(
        layer.refusal is None or layer.refusal.reason != "other_host"
        for part in shown.parts.values()
        for layer in part.layers
    )
    alone = part_for_browser(
        d.parts["ogcapi_tiles"],
        delivery="server",
        address=OWS,
        secrets=[],
        key_param=None,
        legend_path=None,
    )
    assert alone == shown.parts["ogcapi_tiles"].model_copy()

    browser = for_browser(
        d,
        delivery="browser",
        address=OWS,
        secrets=[],
        key_param=None,
        legend_path=None,
        part_legend_path=per_offer,
    )
    assert browser.parts["ogcapi_tiles"].address == TILES
    assert browser.parts["wmts"].address == OWS


def test_normalize_address_of_an_entry() -> None:
    typed = f"{OWS}?service=WMS&request=GetCapabilities&map=stadt"
    assert normalize_address("ogc", typed) == f"{OWS}?map=stadt"


def test_geoserver_layers_from_tileset_metadata(tmp_path: Path) -> None:
    # The common real shape: the tilesets list names no source layers, the
    # WebMercatorQuad tileset's metadata does. Three rounds, the last one.
    listing = json.loads(fixture("ogcapi-tiles-vector.json"))
    metadata = dict(listing["tilesets"][0])
    for tileset in listing["tilesets"]:
        del tileset["layers"]
    (tmp_path / "list.json").write_text(json.dumps(listing))
    (tmp_path / "meta.json").write_text(json.dumps(metadata))
    meta_url = f"{TILES}/collections/gebaeude/tiles/WebMercatorQuad?f=json"
    routes = geoserver_routes() | {
        f"{TILES}/collections/gebaeude/tiles?f=json": str(tmp_path / "list.json"),
        meta_url: str(tmp_path / "meta.json"),
    }
    d, rounds = run(OWS, routes)
    assert len(rounds) == MAX_ROUNDS
    assert rounds[2] == [meta_url]
    assert [(o.kind, o.count) for o in d.offers][-1] == ("ogcapi_tiles", 6)
    buildings = d.parts["ogcapi_tiles"].layer("gebaeude/buildings")
    assert buildings is not None and buildings.fields == {"height": "number"}


def test_no_offer_address_refused() -> None:
    documents = {
        url: FetchedDocument(url=url, failure="refused")
        for url in ADAPTER.documents(OWS, {})
    }
    with pytest.raises(ServiceRefused) as refused:
        ADAPTER.parse(OWS, documents)
    assert refused.value.reason == "refused_address"


def test_read_budget_drops_the_offer_being_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goatlib.connections import inspect, ogcapi_tiles

    for module in (inspect, ogcapi_tiles):
        monkeypatch.setattr(module, "INSPECT_MAX_BYTES", 1)
    d, rounds = run(OWS, geoserver_routes())
    # Round 1 is read whole; past the budget nothing more is asked, the
    # tiles offer that still needed its tilesets is left out.
    assert len(rounds) == 1
    assert [o.kind for o in d.offers] == ["wms", "wmts", "wfs"]


def test_normalize_drops_f_of_an_ogc_api() -> None:
    assert normalize_address("ogc", f"{API}?f=json&key=a") == f"{API}?key=a"
    assert normalize_address("ogcapi_tiles", f"{API}?F=html") == API
    assert normalize_address("wms", f"{OWS}?f=x") == f"{OWS}?f=x"


class _Greedy:
    """An adapter that always asks for one more document."""

    kind = "ogc"

    def __init__(self) -> None:
        self.parsed = False

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        return [f"{address}?n={len(have)}"]

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        self.parsed = True
        return ServiceDescription(
            kind="ogc",
            address=address,
            title="t",
            multiple=True,
            mode="live",
            direct=False,
        )


def test_documents_step_stops_asking_past_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goatlib.connections import inspect

    greedy = _Greedy()
    monkeypatch.setattr(inspect, "adapter_for", lambda kind: greedy)
    monkeypatch.setattr(inspect, "INSPECT_MAX_BYTES", 10)
    have = {OWS: FetchedDocument(url=OWS, status=200, body=b"x" * 10)}
    step = inspect_step(OWS, kind="ogc", documents=have)
    assert not isinstance(step, Described) and not greedy.parsed
    have[f"{OWS}?n=1"] = FetchedDocument(url=OWS, status=200, body=b"x")
    step = inspect_step(OWS, kind="ogc", documents=have)
    assert isinstance(step, Described) and greedy.parsed
