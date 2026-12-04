"""Which part of a service a layer shows, and how today's layers say it."""

from typing import Any

import pytest
from goatlib.connections.resources import (
    CONFIG_MAX_BYTES,
    CONNECTION_NAME_MAX,
    HTTP_TOKEN_PATTERN,
    LEGEND_URLS_MAX,
    OFFERED_STYLES_MAX,
    RESOURCE_MODELS,
    SERVICE_KEYS,
    STYLE_LEGEND_URL_MAX,
    STYLE_TEXT_MAX,
    EmptyResource,
    OgcApiTilesResource,
    VectorTileResource,
    WfsResource,
    WmsResource,
    WmtsResource,
    is_plain,
    legacy_connection_name,
    legacy_legend_urls,
    names_one_service_layer,
    parse_resource,
    resource_from_legacy,
    styles_from_legacy,
    valid_connection_config,
    web_legend_url,
    without_service_keys,
)
from pydantic import ValidationError

pytestmark = pytest.mark.unit

WMS_GETMAP = (
    "https://geo.example.org/wms?bbox={bbox-epsg-3857}&service=WMS&REQUEST=GetMap"
    "&layers=a,b&FORMAT=image/png&VERSION=1.3.0&STYLES=default,&CRS=EPSG:3857"
)


def test_every_kind_has_a_resource_model() -> None:
    assert RESOURCE_MODELS == {
        "wms": WmsResource,
        "wmts": WmtsResource,
        "wfs": WfsResource,
        "xyz": EmptyResource,
        "cog": EmptyResource,
        "ogcapi_tiles": OgcApiTilesResource,
        "vector_tiles": VectorTileResource,
    }


def test_resource_models_forbid_extra() -> None:
    with pytest.raises(ValueError):
        parse_resource("wms", {"layers": ["a"], "url": "https://x.example.org"})
    with pytest.raises(ValueError):
        parse_resource("xyz", {"url": "https://x.example.org/{z}/{x}/{y}.png"})


def test_resource_needs_a_layer() -> None:
    with pytest.raises(ValueError):
        parse_resource("wms", {"layers": []})
    with pytest.raises(ValueError):
        parse_resource("wfs", {})


def test_unknown_kind() -> None:
    with pytest.raises(ValueError):
        parse_resource("wcs", {})
    with pytest.raises(ValueError):
        resource_from_legacy("wcs", None, None)


def test_xyz_and_cog_have_empty_resources() -> None:
    assert parse_resource("xyz", {}) == EmptyResource()
    assert parse_resource("cog", {}) == EmptyResource()


def test_parse_resource_round_trip() -> None:
    wms = WmsResource(
        layers=["a", "b"],
        styles=["default", ""],
        format="image/png",
        version="1.3.0",
        crs="EPSG:3857",
    )
    wmts = WmtsResource(layer="a", tile_matrix_set="g", style="", format="image/png")
    wfs = WfsResource(type_name="ave:Flurstueck", srs="urn:ogc:def:crs:EPSG::25832")
    for kind, resource in (
        ("wms", wms),
        ("wmts", wmts),
        ("wfs", wfs),
        ("xyz", EmptyResource()),
    ):
        assert parse_resource(kind, resource.model_dump(mode="json")) == resource


def test_resource_defaults() -> None:
    assert WmsResource(layers=["a"]).model_dump() == {
        "layers": ["a"],
        "styles": [],
        "format": None,
        "version": None,
        "crs": None,
    }
    assert WmtsResource(layer="a").model_dump() == {
        "layer": "a",
        "tile_matrix_set": None,
        "style": None,
        "format": None,
    }
    assert WfsResource(type_name="a").srs is None


def test_legacy_wms_from_getmap() -> None:
    r = resource_from_legacy("wms", WMS_GETMAP, {"layers": ["a", "b"]})
    assert r == WmsResource(
        layers=["a", "b"],
        styles=["default", ""],
        format="image/png",
        version="1.3.0",
        crs="EPSG:3857",
    )


def test_legacy_wms_params_any_case_and_srs() -> None:
    url = "https://geo.example.org/wms?LAYERS=a&styles=&format=image/jpeg&version=1.1.1&srs=EPSG:3857"
    assert resource_from_legacy("wms", url, None) == WmsResource(
        layers=["a"], styles=[""], format="image/jpeg", version="1.1.1", crs="EPSG:3857"
    )


def test_legacy_wms_one_style_per_layer() -> None:
    # A bare STYLES= stands for the default style of every layer.
    bare = resource_from_legacy(
        "wms", "https://geo.example.org/wms?layers=a,b&STYLES=", None
    )
    assert isinstance(bare, WmsResource) and bare.styles == ["", ""]
    absent = resource_from_legacy("wms", "https://geo.example.org/wms?layers=a,b", None)
    assert isinstance(absent, WmsResource) and absent.styles == []


def test_legacy_wms_takes_the_parameters_the_template_ends_with() -> None:
    # Today's template puts the server's own query in front of the GetMap
    # parameters, so a LAYERS a user typed into the address comes first.
    url = "https://geo.example.org/wms?LAYERS=typed&bbox={bbox-epsg-3857}&layers=a"
    assert resource_from_legacy("wms", url, None) == WmsResource(layers=["a"])


def test_legacy_wms_layers_fall_back_to_other_properties() -> None:
    r = resource_from_legacy(
        "wms", "https://geo.example.org/wms?FORMAT=image/png", {"layers": ["a"]}
    )
    assert r == WmsResource(layers=["a"], format="image/png")
    assert resource_from_legacy("wms", None, {"layers": ["a", "b"]}) == WmsResource(
        layers=["a", "b"]
    )


def test_legacy_wms_without_any_layer() -> None:
    with pytest.raises(ValueError):
        resource_from_legacy("wms", "https://geo.example.org/wms?FORMAT=image/png", {})


def test_legacy_wmts_rest_template_has_layer_only() -> None:
    assert resource_from_legacy(
        "wmts",
        "https://t.example.org/wmts/a/default/g/{z}/{y}/{x}.png",
        {"layers": ["a"]},
    ) == WmtsResource(layer="a")


def test_direct_wmts_template_is_empty() -> None:
    assert (
        resource_from_legacy(
            "wmts", "https://t.example.org/wmts/a/default/g/{z}/{y}/{x}.png", {}
        )
        == EmptyResource()
        == parse_resource("wmts", {})
    )
    assert (
        resource_from_legacy(
            "wmts", "https://t.example.org/wmts/a/default/g/{z}/{y}/{x}.png", None
        )
        == EmptyResource()
    )


def test_legacy_wmts_kvp_template() -> None:
    url = (
        "https://geo.example.org/cgi?MAP=/srv/a.qgs&SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=area"
        "&FORMAT=image/png&STYLE=default&TILEMATRIXSET=EPSG:3857&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
    )
    assert resource_from_legacy("wmts", url, {"layers": ["area"]}) == WmtsResource(
        layer="area", tile_matrix_set="EPSG:3857", style="default", format="image/png"
    )


def test_legacy_wmts_kvp_empty_style_kept() -> None:
    url = "https://geo.example.org/wmts?REQUEST=GetTile&LAYER=ws:quad&STYLE=&TILEMATRIXSET=WebMercatorQuad"
    assert resource_from_legacy("wmts", url, {"layers": ["ws:quad"]}) == WmtsResource(
        layer="ws:quad", tile_matrix_set="WebMercatorQuad", style=""
    )


def test_legacy_wmts_placeholder_is_not_a_value() -> None:
    url = "https://geo.example.org/wmts?REQUEST=GetTile&LAYER=a&STYLE={Style}&TILEMATRIXSET={TileMatrixSet}"
    assert resource_from_legacy("wmts", url, {"layers": ["a"]}) == WmtsResource(
        layer="a"
    )


def test_legacy_wfs() -> None:
    assert resource_from_legacy(
        "wfs",
        None,
        {
            "url": "https://geo.example.org/wfs",
            "layers": ["ave:Flurstueck"],
            "srs": "urn:ogc:def:crs:EPSG::25832",
        },
    ) == WfsResource(type_name="ave:Flurstueck", srs="urn:ogc:def:crs:EPSG::25832")
    assert resource_from_legacy("wfs", None, {"layers": ["app:baeume"]}) == WfsResource(
        type_name="app:baeume"
    )


def test_legacy_wfs_without_a_type() -> None:
    with pytest.raises(ValueError):
        resource_from_legacy("wfs", None, {"url": "https://geo.example.org/wfs"})


def test_legacy_xyz_and_cog() -> None:
    assert (
        resource_from_legacy("xyz", "https://tile.example.org/{z}/{x}/{y}.png", {})
        == EmptyResource()
    )
    assert (
        resource_from_legacy("cog", "https://example.org/data/a.tif", None)
        == EmptyResource()
    )


def test_wms_styles_one_per_layer_or_none() -> None:
    none = parse_resource("wms", {"layers": ["a", "b"], "styles": []})
    assert none == WmsResource(layers=["a", "b"])
    two = parse_resource("wms", {"layers": ["a", "b"], "styles": ["", "s"]})
    assert two == WmsResource(layers=["a", "b"], styles=["", "s"])
    for styles in (["s"], ["s", "t", "u"]):
        with pytest.raises(ValidationError):
            parse_resource("wms", {"layers": ["a", "b"], "styles": styles})


def test_legacy_wms_empty_layer_takes_its_style_along() -> None:
    url = "https://geo.example.org/wms?layers=a,,b&STYLES=s1,s2,s3"
    assert resource_from_legacy("wms", url, None) == WmsResource(
        layers=["a", "b"], styles=["s1", "s3"]
    )


def test_legacy_wms_empty_values_are_none() -> None:
    url = "https://geo.example.org/wms?layers=a&FORMAT=&VERSION=&CRS="
    assert resource_from_legacy("wms", url, None) == WmsResource(layers=["a"])


def test_legacy_layers_as_comma_separated_string() -> None:
    assert resource_from_legacy("wms", None, {"layers": "a,b"}) == WmsResource(
        layers=["a", "b"]
    )
    assert resource_from_legacy("wmts", None, {"layers": "abc"}) == WmtsResource(
        layer="abc"
    )
    assert resource_from_legacy("wfs", None, {"layers": "app:baeume"}) == WfsResource(
        type_name="app:baeume"
    )


@pytest.mark.parametrize("layers", [5, {"a": 1}, None, "", [""], [3]])
def test_legacy_layers_of_another_shape_count_as_none(layers: object) -> None:
    assert resource_from_legacy("wmts", None, {"layers": layers}) == EmptyResource()
    with pytest.raises(ValueError):
        resource_from_legacy("wms", None, {"layers": layers})
    with pytest.raises(ValueError):
        resource_from_legacy("wfs", None, {"layers": layers})


def test_legacy_wmts_kvp_reads_format() -> None:
    url = "https://geo.example.org/wmts?REQUEST=GetTile&LAYER=a&FORMAT=image/jpeg&TILEMATRIXSET="
    assert resource_from_legacy("wmts", url, {"layers": ["a"]}) == WmtsResource(
        layer="a", format="image/jpeg"
    )
    empty = "https://geo.example.org/wmts?REQUEST=GetTile&LAYER=a&FORMAT=&STYLE="
    assert resource_from_legacy("wmts", empty, {"layers": ["a"]}) == WmtsResource(
        layer="a", style=""
    )


def test_service_keys() -> None:
    # The keys that leave a connection layer's other_properties; tile_size is
    # a rendering hint and stays.
    assert SERVICE_KEYS == (
        "url",
        "layers",
        "srs",
        "width",
        "height",
        "legend_urls",
        "service_styles",
    )
    assert "tile_size" not in SERVICE_KEYS


def test_styles_from_legacy() -> None:
    other_properties = {
        "layers": ["a"],
        "service_styles": [
            {
                "name": "default",
                "title": "Default",
                "legendUrl": "https://l.example.org/1.png",
            },
            {"name": "grey", "title": "Grey"},
        ],
    }
    assert styles_from_legacy(other_properties) == [
        {
            "name": "default",
            "title": "Default",
            "legend_url": "https://l.example.org/1.png",
        },
        {"name": "grey", "title": "Grey", "legend_url": None},
    ]


@pytest.mark.parametrize(
    "other_properties",
    [None, {}, {"layers": ["a"]}, {"service_styles": None}, {"service_styles": "a,b"}],
)
def test_styles_from_legacy_without_styles(other_properties: Any) -> None:
    assert styles_from_legacy(other_properties) is None


def test_styles_from_legacy_skips_malformed_entries() -> None:
    entries: list[Any] = [
        "default",
        None,
        {"title": "No name"},
        {"name": 3, "title": "Number"},
        {"name": "", "title": "Empty name"},
        {"name": "kept", "title": 5, "legendUrl": ["https://l.example.org/1.png"]},
        {"name": "also", "legend_url": "https://l.example.org/2.png"},
    ]
    # A title or legend URL that is no text is None; only legendUrl is read.
    assert styles_from_legacy({"service_styles": entries}) == [
        {"name": "kept", "title": None, "legend_url": None},
        {"name": "also", "title": None, "legend_url": None},
    ]
    assert styles_from_legacy({"service_styles": ["a", {"title": "x"}]}) is None
    assert styles_from_legacy({"service_styles": []}) is None


def test_styles_from_legacy_keeps_the_limits() -> None:
    long_text = "x" * (STYLE_TEXT_MAX + 1)
    long_url = "https://l.example.org/" + "x" * STYLE_LEGEND_URL_MAX
    entries = [
        {"name": long_text},
        {"name": "long title", "title": long_text},
        {"name": "long legend", "legendUrl": long_url},
        {"name": "x" * STYLE_TEXT_MAX, "title": "y" * STYLE_TEXT_MAX},
    ]
    assert styles_from_legacy({"service_styles": entries}) == [
        {
            "name": "x" * STYLE_TEXT_MAX,
            "title": "y" * STYLE_TEXT_MAX,
            "legend_url": None,
        }
    ]
    many = [{"name": f"s{index}"} for index in range(OFFERED_STYLES_MAX + 5)]
    kept = styles_from_legacy({"service_styles": many})
    assert kept is not None and len(kept) == OFFERED_STYLES_MAX
    assert [style["name"] for style in kept] == [
        f"s{index}" for index in range(OFFERED_STYLES_MAX)
    ]


def test_offered_style_limits() -> None:
    assert (STYLE_TEXT_MAX, STYLE_LEGEND_URL_MAX, OFFERED_STYLES_MAX) == (255, 4096, 50)


# --- tile templates stored as WMTS (ruling T14-1) -----------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://t.example.org/tiles/{z}/{x}/{y}.png",
        "https://t.example.org/tiles/{z}/{x}/{-y}.png",
        "https://t.example.org/{z}/{x}/{y}?style=dark&layer=a",
    ],
)
def test_wmts_tile_template_is_direct_whatever_the_layers(url: str) -> None:
    """A z/x/y template in the path is a direct address: its resource is
    empty even when `other_properties.layers` names a layer."""
    assert resource_from_legacy("wmts", url, {"layers": ["a"]}) == EmptyResource()
    assert resource_from_legacy("wmts", url, {}) == EmptyResource()


def test_wmts_template_in_the_query_or_in_rest_order_keeps_its_layer() -> None:
    """Only the path counts, and a WMTS REST template ({z}/{y}/{x}, the tile
    matrix, row and column) keeps its layer (ruling T14-2)."""
    rest = "https://t.example.org/wmts/a/default/g/{z}/{y}/{x}.png"
    assert resource_from_legacy("wmts", rest, {"layers": ["a"]}) == WmtsResource(
        layer="a"
    )
    query = "https://t.example.org/wmts?LAYER=a&next={z}/{x}/{y}"
    assert resource_from_legacy("wmts", query, {"layers": ["a"]}) == WmtsResource(
        layer="a"
    )


# --- the shared rules (core and the project import use these) -----------------


def test_is_plain_looks_at_every_nested_string() -> None:
    assert is_plain("a", None, 3, {"k": ["v", {"w": "x"}]}, ("t",))
    for value in (
        "a\u0000b",
        {"k\u0001": "v"},
        {"k": ["v", {"w": "x\u007f"}]},
        ["\n"],
        ("ok", "\t"),
    ):
        assert not is_plain("fine", value), value


def test_names_one_service_layer() -> None:
    assert names_one_service_layer(WmsResource(layers=["a"]))
    assert names_one_service_layer(WmtsResource(layer="a"))
    assert not names_one_service_layer(WmsResource(layers=["a", "b"]))
    assert not names_one_service_layer(EmptyResource())
    assert not names_one_service_layer(WfsResource(type_name="a"))


def test_without_service_keys() -> None:
    props = {key: 1 for key in SERVICE_KEYS} | {"tile_size": 512, "note": "kept"}
    assert without_service_keys(props) == {"tile_size": 512, "note": "kept"}
    assert props["layers"] == 1  # the input is left as it was
    assert without_service_keys({}) == {}
    # One contract for "no properties": None stays None.
    assert without_service_keys(None) is None


def test_web_legend_url() -> None:
    longest = "https://legend.example.org/" + "x" * (STYLE_LEGEND_URL_MAX - 27)
    for url in (
        "https://Legend.example.org/wms?REQUEST=GetLegendGraphic&LAYER=a b&x={y}",
        "http://legend.example.org:8080/a.png",
        longest,
    ):
        assert web_legend_url(url) == url
    for url in (
        None,
        7,
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "ftp://legend.example.org/a.png",
        "https:///a.png",
        "/relative.png",
        "https://legend.example.org:port/a.png",
        "https://[::1/a.png",
        "https://legend.example.org/a\u0000.png",
        longest + "x",
    ):
        assert web_legend_url(url) is None, url


def test_legacy_legend_urls() -> None:
    good = [f"https://legend.example.org/{index}.png" for index in range(60)]
    assert legacy_legend_urls({"legend_urls": good}) == good[:LEGEND_URLS_MAX]
    assert legacy_legend_urls(
        {
            "legend_urls": [
                "javascript:alert(1)",
                good[0],
                3,
                None,
                "ftp://x.example.org",
            ]
        }
    ) == [good[0]]
    assert legacy_legend_urls({"legend_urls": ["javascript:alert(1)"]}) == []
    for props in (None, {}, {"legend_urls": None}, {"legend_urls": good[0]}):
        assert legacy_legend_urls(props) is None, props


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"api_key_in": "query", "api_key_name": "apikey"},
        {"api_key_in": "header", "api_key_name": "X-Api-Key"},
        {"api_key_name": "a" * 64},
        {"version": "1.3.0", "title": "Geodata", "layer_count": 12},
        {"backfilled": True, "anything": {"nested": ["kept"]}},
    ],
)
def test_valid_connection_config(config: dict[str, Any]) -> None:
    assert valid_connection_config(config)


@pytest.mark.parametrize(
    "config",
    [
        None,
        [],
        "apikey",
        {"api_key_in": "body"},
        {"api_key_in": None},
        {"api_key_name": ""},
        {"api_key_name": "a" * 65},
        {"api_key_name": "x key"},
        {"api_key_name": "k\u0000"},
        {"api_key_name": 7},
        {"title": "a\u0000b"},
        {"note\u0001": "x"},
        {"title": 7},
        {"version": ["1.3.0"]},
        {"layer_count": "many"},
        {"layer_count": True},
        {"title": "x" * CONFIG_MAX_BYTES},
    ],
)
def test_invalid_connection_config(config: Any) -> None:
    assert not valid_connection_config(config)


def test_config_bounds() -> None:
    assert CONFIG_MAX_BYTES == 4096
    assert LEGEND_URLS_MAX == 50
    assert HTTP_TOKEN_PATTERN == r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$"


def test_legacy_connection_name() -> None:
    assert legacy_connection_name("geo.example.org", "wms") == "geo.example.org (WMS)"
    long_host = "a" * 300 + ".example.org"
    name = legacy_connection_name(long_host, "wmts")
    assert len(name) == CONNECTION_NAME_MAX == 255
    assert name.endswith(" (WMTS)") and name.startswith("aaaa")
