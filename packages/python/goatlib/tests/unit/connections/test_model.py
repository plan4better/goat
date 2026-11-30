"""The description of a service every adapter fills and every caller reads."""

import pytest
from goatlib.connections.model import (
    DETAIL_MAX_CHARS,
    AlsoWfs,
    FetchedDocument,
    LayerStyle,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
    TileGrid,
)
from pydantic import ValidationError

pytestmark = pytest.mark.unit


def _description(**overrides: object) -> ServiceDescription:
    fields: dict[str, object] = {
        "kind": "wms",
        "address": "https://geo.example.org/wms",
        "title": "t",
        "multiple": True,
        "mode": "live",
        "direct": False,
    }
    return ServiceDescription(**(fields | overrides))


def test_description_json_round_trip() -> None:
    d = _description(layers=[ServiceLayer(name="a", title="A", crs=["EPSG:3857"])])
    assert ServiceDescription.model_validate(d.model_dump(mode="json")) == d


def test_json_round_trip_keeps_every_field() -> None:
    layer = ServiceLayer(
        name="ave:Flurstueck",
        title="Flurstück",
        abstract="Land parcels.",
        bbox=(5.8, 50.3, 9.5, 52.6),
        crs=["EPSG:25832", "EPSG:4326"],
        styles=[
            LayerStyle(
                name="s",
                title="S",
                legend_url="https://geo.example.org/l.png",
                is_default=True,
            )
        ],
        formats=["image/png"],
        group_id="g",
        group_title="Group",
        tile_matrix_sets=["GLOBAL_WEBMERCATOR"],
        grid=TileGrid(tile_matrix_set="GLOBAL_WEBMERCATOR", prefix="EPSG:900913:"),
        resource_template="https://geo.example.org/{TileMatrix}/{TileRow}/{TileCol}.png",
        default_crs="urn:ogc:def:crs:EPSG::25832",
        namespace=("ave", "http://example.org/ave"),
        refusal=Refusal(reason="projection", crs=["EPSG:25832"]),
        browser=MapRequest(
            template="https://geo.example.org/{z}/{x}/{y}.png",
            legend_urls=["https://geo.example.org/l.png"],
        ),
    )
    d = _description(
        version="1.3.0",
        provider="P",
        layers=[layer],
        get_map_base="https://geo.example.org/wms",
        tile_kvp_base="https://geo.example.org/wmts",
        output_formats=["application/json"],
        json_format="application/json",
        also_wfs=AlsoWfs(version="2.0.0", count=2),
        paging=True,
        count_default=1000,
        preselect=["ave:Flurstueck"],
    )
    dumped = d.model_dump(mode="json")
    assert dumped["layers"][0]["bbox"] == [5.8, 50.3, 9.5, 52.6]
    assert dumped["layers"][0]["namespace"] == ["ave", "http://example.org/ave"]
    assert ServiceDescription.model_validate(dumped) == d


def test_defaults() -> None:
    layer = ServiceLayer(name="a", title="A")
    d = _description(
        kind="wfs", address="https://geo.example.org/wfs", multiple=False, mode="copy"
    )
    assert (layer.styles, layer.crs, layer.namespace, layer.refusal, layer.browser) == (
        [],
        [],
        None,
        None,
        None,
    )
    assert (layer.group_id, layer.group_title, layer.grid, layer.bbox) == (
        "root",
        None,
        None,
        None,
    )
    assert (d.paging, d.count_default, d.preselect, d.layers, d.also_wfs) == (
        False,
        None,
        [],
        [],
        None,
    )
    assert (d.version, d.provider, d.get_map_base, d.tile_kvp_base, d.json_format) == (
        None,
    ) * 5
    assert LayerStyle(name="s").is_default is False
    assert TileGrid(tile_matrix_set="g").prefix == ""
    assert (
        MapRequest(template="https://geo.example.org/{z}/{x}/{y}.png").legend_urls == []
    )
    assert Refusal(reason="no_tiles").crs == []
    assert AlsoWfs(count=3).version is None


def test_layer_by_name() -> None:
    d = _description(
        layers=[ServiceLayer(name="a", title="A"), ServiceLayer(name="b", title="B")]
    )
    assert d.layer("b") == ServiceLayer(name="b", title="B")
    assert d.layer("c") is None


def test_models_are_frozen() -> None:
    d = _description()
    with pytest.raises(ValidationError):
        setattr(d, "title", "other")
    with pytest.raises(ValidationError):
        setattr(ServiceLayer(name="a", title="A"), "name", "b")


def test_unknown_kind_refused() -> None:
    with pytest.raises(ValidationError):
        _description(kind="wcs")


def test_fetched_document_defaults() -> None:
    doc = FetchedDocument(url="https://geo.example.org/wms?REQUEST=GetCapabilities")
    assert (doc.status, doc.body, doc.failure) == (None, None, None)
    assert (
        FetchedDocument(url="https://geo.example.org/wms", failure="timeout").failure
        == "timeout"
    )


def test_service_refused_detail() -> None:
    e = ServiceRefused("unrecognised", detail="Layer x not found")
    assert (e.reason, e.upstream_status, e.detail) == (
        "unrecognised",
        None,
        "Layer x not found",
    )
    assert ServiceRefused("empty").detail is None
    assert ServiceRefused("unreachable", upstream_status=503).upstream_status == 503


def test_service_refused_names_its_reason() -> None:
    with pytest.raises(ServiceRefused, match="unrecognised"):
        raise ServiceRefused("unrecognised", detail="Layer x not found")


def test_detail_limit() -> None:
    assert DETAIL_MAX_CHARS == 300
