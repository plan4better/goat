"""The WMTS adapter: the web's three parseCapabilities blocks for WMTS (BKG,
GeoWebCache, QGIS Server) and the styles the style branch reads from WMTS
documents, plus the dialects and rules the web lacked."""

import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from goatlib.connections import limits, ogc, wmts
from goatlib.connections.base import Adapter
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.limits import (
    CRS_CODE_MAX_CHARS,
    CRS_LIST_MAX,
    MAX_LAYERS,
    NAME_MAX_CHARS,
    STYLES_MAX,
    URL_MAX_CHARS,
)
from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    LayerStyle,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
    TileGrid,
)
from goatlib.connections.ogc import capabilities_request_url
from goatlib.connections.resources import EmptyResource, LayerResource, WmtsResource
from goatlib.connections.wmts import (
    OGC_PIXEL_SIZE,
    WEB_MERCATOR_EXTENT,
    TileMatrix,
    TileMatrixSet,
    WmtsAdapter,
    convert_wmts_to_xyz,
    default_style,
    drawable_format,
    zoom_matrix_prefix,
)

from .timing import within

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"

# Checked by mypy against the protocol, parameter names and keywords included.
ADAPTER: Adapter = WmtsAdapter()

BKG = "https://sgx.example.org/wmts_basemapde/1.0.0/WMTSCapabilities.xml"
GWC = "https://example.org/geoserver/gwc/service/wmts?REQUEST=GetCapabilities"
QGIS = "https://example.org/cgi-bin/qgis_mapserv.fcgi?MAP=/srv/projects/area.qgs&SERVICE=WMTS&REQUEST=GetCapabilities"
ADDRESS = "https://geo.example.org/wmts"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def parse(address: str, body: bytes) -> ServiceDescription:
    url = capabilities_request_url(address, "wmts")
    return ADAPTER.parse(
        address, {url: FetchedDocument(url=url, status=200, body=body)}
    )


def request(
    description: ServiceDescription,
    resource: LayerResource,
    delivery: Delivery = "browser",
    connection_host: str | None = None,
) -> MapRequest | None:
    return ADAPTER.map_request(
        description, resource, delivery=delivery, connection_host=connection_host
    )


def default_request(description: ServiceDescription, name: str) -> MapRequest:
    built = request(description, ADAPTER.default_resource(description, [name]))
    assert built is not None
    return built


def quad(
    identifier: str = "WebMercatorQuad",
    *,
    crs: str = "urn:ogc:def:crs:EPSG::3857",
    prefix: str = "",
) -> str:
    """A tile matrix set with matrices 0 and 1 (named after ``prefix``); in
    Web Mercator unless ``crs`` names another projection."""
    return f"""
<TileMatrixSet>
  <ows:Identifier>{identifier}</ows:Identifier>
  <ows:SupportedCRS>{crs}</ows:SupportedCRS>
  <TileMatrix><ows:Identifier>{prefix}0</ows:Identifier><ScaleDenominator>559082264.0287178</ScaleDenominator><TileWidth>256</TileWidth></TileMatrix>
  <TileMatrix><ows:Identifier>{prefix}1</ows:Identifier><ScaleDenominator>279541132.0143589</ScaleDenominator><TileWidth>256</TileWidth></TileMatrix>
</TileMatrixSet>"""


# A Web Mercator set with matrices 0 and 1, for the documents written here.
QUAD = quad()


def document(layers: str, *, sets: str = QUAD, operations: str = "") -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Capabilities version="1.0.0" xmlns="http://www.opengis.net/wmts/1.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
  <ows:ServiceIdentification><ows:Title>Tiles</ows:Title></ows:ServiceIdentification>
  {operations}
  <Contents>{layers}{sets}</Contents>
</Capabilities>""".encode()


def layer(
    name: str,
    *,
    template: str | None = None,
    styles: str = '<Style isDefault="true"><ows:Identifier>default</ows:Identifier></Style>',
    extra: str = "",
    title: str | None = None,
    links: tuple[str, ...] = ("WebMercatorQuad",),
) -> str:
    if template is None:
        template = f"https://geo.example.org/wmts/{name}/{{Style}}/{{TileMatrixSet}}/{{TileMatrix}}/{{TileRow}}/{{TileCol}}.png"
    resource = (
        f'<ResourceURL format="image/png" resourceType="tile" template="{template}"/>'
        if template
        else ""
    )
    linked = "".join(
        f"<TileMatrixSetLink><TileMatrixSet>{link}</TileMatrixSet></TileMatrixSetLink>"
        for link in links
    )
    return f"""<Layer>
  <ows:Title>{name if title is None else title}</ows:Title><ows:Identifier>{name}</ows:Identifier>
  {styles}<Format>image/png</Format>
  {linked}
  {extra}{resource}
</Layer>"""


def kvp_operations(*hrefs: str) -> str:
    """GetTile by KVP on each address, in this order, naming no encoding."""
    gets = "".join(f'<ows:Get xlink:href="{href}"/>' for href in hrefs)
    return (
        '<ows:OperationsMetadata><ows:Operation name="GetTile"><ows:DCP><ows:HTTP>'
        f"{gets}</ows:HTTP></ows:DCP></ows:Operation></ows:OperationsMetadata>"
    )


def timed_parse(body: bytes) -> tuple[ServiceDescription, float]:
    start = time.monotonic()
    description = parse(ADDRESS, body)
    return description, time.monotonic() - start


def json_size(description: ServiceDescription) -> int:
    return len(description.model_dump_json().encode())


def found(description: ServiceDescription, name: str) -> ServiceLayer:
    entry = description.layer(name)
    assert entry is not None, name
    return entry


# The web's parseCapabilities block for WMTS (BKG)


def test_lists_one_entry_per_layer() -> None:
    d = parse(BKG, fixture("wmts-1.0.0.xml"))
    assert (d.kind, d.title, d.provider, d.multiple, d.mode, d.direct) == (
        "wmts",
        "basemap.de WMTS",
        "BKG",
        False,
        "live",
        False,
    )
    assert (d.version, d.address, d.tile_kvp_base) == ("1.0.0", BKG, None)
    assert [entry.name for entry in d.layers] == [
        "de_basemapde_web_raster_farbe",
        "de_basemapde_utm",
    ]


def test_projection_refusal() -> None:
    d = parse(BKG, fixture("wmts-1.0.0.xml"))
    assert d.layer("de_basemapde_web_raster_farbe").refusal is None  # type: ignore[union-attr]
    assert d.layer("de_basemapde_utm").refusal == Refusal(  # type: ignore[union-attr]
        reason="projection", crs=["EPSG:25832"]
    )


def test_basemap_template() -> None:
    d = parse(BKG, fixture("wmts-1.0.0.xml"))
    assert default_request(d, "de_basemapde_web_raster_farbe").template == (
        "https://sgx.example.org/wmts_basemapde/tile/1.0.0/de_basemapde_web_raster_farbe/default/GLOBAL_WEBMERCATOR/{z}/{y}/{x}.png"
    )
    colour = d.layer("de_basemapde_web_raster_farbe")
    assert colour is not None
    assert colour.bbox == (5.5, 47.2, 15.5, 55.1)
    assert colour.grid == TileGrid(tile_matrix_set="GLOBAL_WEBMERCATOR")
    assert colour.crs == ["EPSG:3857"]
    # The formats of its tile resource URLs; its Format elements list PNG only.
    assert colour.formats == ["image/png", "image/jpeg"]
    assert colour.tile_matrix_sets == ["GLOBAL_WEBMERCATOR"]


def test_default_resource() -> None:
    d = parse(BKG, fixture("wmts-1.0.0.xml"))
    assert ADAPTER.default_resource(d, ["de_basemapde_web_raster_farbe"]) == (
        WmtsResource(
            layer="de_basemapde_web_raster_farbe",
            tile_matrix_set="GLOBAL_WEBMERCATOR",
            style="default",
            format="image/png",
        )
    )


# The web's parseCapabilities block for WMTS from GeoWebCache

REST = "https://example.org/geoserver/gwc/service/wmts/rest"


def gwc() -> ServiceDescription:
    return parse(GWC, fixture("wmts-geowebcache.xml"))


def tpl(name: str) -> str:
    return default_request(gwc(), name).template


def refusal(name: str) -> Refusal | None:
    found = gwc().layer(name)
    assert found is not None
    return found.refusal


def test_gwc_placeholders_any_case_empty_style() -> None:
    assert (
        tpl("ws:quad")
        == f"{REST}/ws:quad//WebMercatorQuad/{{z}}/{{y}}/{{x}}?format=image/png"
    )


def test_gwc_empty_style_and_prefix() -> None:
    assert refusal("ws:gridset") is None
    assert tpl("ws:gridset") == (
        f"{REST}/ws:gridset//EPSG:900913/EPSG:900913:{{z}}/{{y}}/{{x}}?format=image/png"
    )
    assert gwc().layer("ws:gridset").grid == TileGrid(  # type: ignore[union-attr]
        tile_matrix_set="EPSG:900913", prefix="EPSG:900913:"
    )


def test_gwc_hidpi_grid() -> None:
    # 512 px tiles at twice the resolution cover what 256 px tiles do.
    assert tpl("ws:hidpi") == (
        f"{REST}/ws:hidpi//EPSG:900913x2/EPSG:900913x2:{{z}}/{{y}}/{{x}}?format=image/png"
    )


def test_gwc_refusals() -> None:
    assert refusal("ws:quad") is None
    assert refusal("ws:kvp") == Refusal(reason="no_tiles")
    assert refusal("ws:vector") == Refusal(reason="format")
    assert refusal("ws:offset") == Refusal(reason="grid")
    assert refusal("ws:national") == Refusal(
        reason="projection", crs=["EPSG:6870", "EPSG:4326"]
    )


def test_refused_layer_not_offered() -> None:
    d = gwc()
    for name in ("ws:kvp", "ws:vector", "ws:offset", "ws:national"):
        assert request(d, WmtsResource(layer=name)) is None, name
    assert request(d, WmtsResource(layer="gone")) is None
    # A description read from capabilities names its layers; no empty resource.
    assert request(d, EmptyResource()) is None


# The web's parseCapabilities block for WMTS from QGIS Server


def test_qgis_kvp() -> None:
    d = parse(QGIS, fixture("wmts-qgis-server.xml"))
    assert d.tile_kvp_base == (
        "https://example.org/cgi-bin/qgis_mapserv.fcgi?MAP=%2Fsrv%2Fprojects%2Farea.qgs"
    )
    area = d.layer("area")
    assert area is not None and area.refusal is None
    template = default_request(d, "area").template
    tile = urlsplit(
        template.replace("{z}", "5").replace("{y}", "10").replace("{x}", "16")
    )
    assert dict(parse_qsl(tile.query)) == {
        "MAP": "/srv/projects/area.qgs",
        "SERVICE": "WMTS",
        "REQUEST": "GetTile",
        "VERSION": "1.0.0",
        "LAYER": "area",
        "STYLE": "default",
        "FORMAT": "image/png",
        "TILEMATRIXSET": "EPSG:3857",
        "TILEMATRIX": "5",
        "TILEROW": "10",
        "TILECOL": "16",
    }
    assert tile.path == "/cgi-bin/qgis_mapserv.fcgi"
    # Byte-equal to the web's template for the same layer.
    assert template == (
        "https://example.org/cgi-bin/qgis_mapserv.fcgi?MAP=%2Fsrv%2Fprojects%2Farea.qgs"
        "&SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=area&FORMAT=image%2Fpng"
        "&STYLE=default&TILEMATRIXSET=EPSG:3857&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
    )


def test_qgis_rest_only_no_tiles() -> None:
    rest_only = fixture("wmts-qgis-server.xml").replace(
        b"<ows:Value>KVP</ows:Value>", b"<ows:Value>RESTful</ows:Value>"
    )
    d = parse(QGIS, rest_only)
    assert d.tile_kvp_base is None
    assert d.layer("area").refusal == Refusal(reason="no_tiles")  # type: ignore[union-attr]


def test_kvp_without_encoding_constraint() -> None:
    # A service that names no encoding is taken to accept KVP.
    operations = """<ows:OperationsMetadata><ows:Operation name="GetTile"><ows:DCP><ows:HTTP>
      <ows:Get xlink:href="https://geo.example.org/wmts?"/>
    </ows:HTTP></ows:DCP></ows:Operation></ows:OperationsMetadata>"""
    kvp_layer = """<Layer><ows:Identifier>a</ows:Identifier><Format>image/jpeg</Format>
      <TileMatrixSetLink><TileMatrixSet>WebMercatorQuad</TileMatrixSet></TileMatrixSetLink></Layer>"""
    d = parse(ADDRESS, document(kvp_layer, operations=operations))
    assert d.tile_kvp_base == "https://geo.example.org/wmts"
    assert default_request(d, "a").template == (
        "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=a"
        "&FORMAT=image%2Fjpeg&STYLE=default&TILEMATRIXSET=WebMercatorQuad"
        "&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
    )


def test_kvp_href_not_http_skipped() -> None:
    operations = """<ows:OperationsMetadata><ows:Operation name="GetTile"><ows:DCP><ows:HTTP>
      <ows:Get xlink:href="ftp://geo.example.org/wmts?"/>
      <ows:Get xlink:href="https://geo.example.org:x/wmts?"/>
      <ows:Get xlink:href="https://geo.example.org/kvp?map=a"/>
    </ows:HTTP></ows:DCP></ows:Operation></ows:OperationsMetadata>"""
    d = parse(ADDRESS, document(layer("a"), operations=operations))
    assert d.tile_kvp_base == "https://geo.example.org/kvp?map=a"


# Resources stored before the description


def test_stored_tms_without_style_resolves() -> None:
    qgis = parse(QGIS, fixture("wmts-qgis-server.xml"))
    assert request(qgis, WmtsResource(layer="area")) == default_request(qgis, "area")
    bkg = parse(BKG, fixture("wmts-1.0.0.xml"))
    name = "de_basemapde_web_raster_farbe"
    built = request(bkg, WmtsResource(layer=name))
    assert built is not None and built.template == default_request(bkg, name).template
    assert "/default/GLOBAL_WEBMERCATOR/" in built.template
    # A stored grid and style are used as they are.
    stored = WmtsResource(layer="area", tile_matrix_set="EPSG:3857", style="grey")
    built = request(qgis, stored)
    assert built is not None and "STYLE=grey&TILEMATRIXSET=EPSG:3857&" in built.template


def test_stored_tms_no_longer_drawable() -> None:
    qgis = parse(QGIS, fixture("wmts-qgis-server.xml"))
    area = found(qgis, "area")
    # Linked, but not on the map's zoom levels: not one of the layer's grids.
    assert area.tile_matrix_sets == ["EPSG:3857", "EPSG:4326"]
    assert area.grids == [TileGrid(tile_matrix_set="EPSG:3857")]
    assert (
        request(qgis, WmtsResource(layer="area", tile_matrix_set="EPSG:4326")) is None
    )
    assert request(qgis, WmtsResource(layer="area", tile_matrix_set="gone")) is None


def test_stored_second_drawable_tms_resolves() -> None:
    # ArcGIS links default028mm and GoogleMapsCompatible, both
    # drawable; a resource stored on the second one is still offered.
    address = "https://maps.example.org/arcgis/rest/services/World/MapServer/WMTS?SERVICE=WMTS&REQUEST=GetCapabilities"
    d = parse(address, fixture("wmts-arcgis.xml"))
    world = found(d, "World")
    assert world.grids == [
        TileGrid(tile_matrix_set="default028mm"),
        TileGrid(tile_matrix_set="GoogleMapsCompatible"),
    ]
    assert world.grid == world.grids[0]
    built = request(
        d, WmtsResource(layer="World", tile_matrix_set="GoogleMapsCompatible")
    )
    assert built is not None
    assert built.template == (
        "https://maps.example.org/arcgis/rest/services/World/MapServer/WMTS"
        "?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=World&FORMAT=image%2Fpng"
        "&STYLE=default&TILEMATRIXSET=GoogleMapsCompatible&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
    )
    # The default resource keeps the first drawable set.
    assert ADAPTER.default_resource(d, ["World"]).tile_matrix_set == "default028mm"  # type: ignore[union-attr]
    # The grids survive the JSON form a description is stored in.
    assert ServiceDescription.model_validate(d.model_dump(mode="json")) == d


def test_grids_in_link_order_with_prefixes() -> None:
    sets = quad("A", prefix="a:") + quad("B", crs="EPSG:25832") + quad("C")
    d = parse(ADDRESS, document(layer("x", links=("C", "B", "A")), sets=sets))
    x = found(d, "x")
    assert x.grids == [
        TileGrid(tile_matrix_set="C"),
        TileGrid(tile_matrix_set="A", prefix="a:"),
    ]
    assert x.grid == x.grids[0]
    built = request(d, WmtsResource(layer="x", tile_matrix_set="A"))
    assert built is not None
    assert (
        built.template == "https://geo.example.org/wmts/x/default/A/a:{z}/{y}/{x}.png"
    )


# Server delivery: another host


def test_resource_url_on_other_host_server_delivery() -> None:
    cdn = "https://cdn.example.com/tiles/a/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    d = parse(ADDRESS, document(layer("a", template=cdn)))
    resource = ADAPTER.default_resource(d, ["a"])
    assert request(d, resource, "server", "geo.example.org") is None
    browser = request(d, resource)
    assert browser == MapRequest(
        template="https://cdn.example.com/tiles/a/default/WebMercatorQuad/{z}/{y}/{x}.png"
    )
    assert request(d, resource, "server", "cdn.example.com") == browser


def test_foreign_wmts_legend_dropped_for_server() -> None:
    styles = """<Style isDefault="true"><ows:Identifier>default</ows:Identifier>
      <LegendURL format="image/png" xlink:href="https://cdn.example.com/legend.png"/></Style>
      <Style><ows:Identifier>own</ows:Identifier>
      <LegendURL format="image/png" xlink:href="https://geo.example.org/legend-own.png"/></Style>"""
    d = parse(ADDRESS, document(layer("a", styles=styles)))
    resource = ADAPTER.default_resource(d, ["a"])
    server = request(d, resource, "server", "geo.example.org")
    assert server is not None and server.legend_urls == []
    assert server.template.startswith("https://geo.example.org/wmts/a/default/")
    browser = request(d, resource)
    assert browser is not None
    assert browser.legend_urls == ["https://cdn.example.com/legend.png"]
    own = request(d, WmtsResource(layer="a", style="own"), "server", "geo.example.org")
    assert own is not None
    assert own.legend_urls == ["https://geo.example.org/legend-own.png"]


# Server dialects


def test_mapproxy_dialect() -> None:
    address = "https://maps.example.org/mapproxy/wmts/1.0.0/WMTSCapabilities.xml"
    d = parse(address, fixture("wmts-mapproxy.xml"))
    assert (d.title, d.provider, d.tile_kvp_base) == (
        "City map tiles",
        "City of Example",
        None,
    )
    citymap = d.layer("citymap")
    assert citymap is not None and citymap.refusal is None
    # Matrices named 00, 01, 02 are zoom levels 0, 1, 2 without a prefix.
    assert citymap.grid == TileGrid(tile_matrix_set="GLOBAL_WEBMERCATOR")
    assert citymap.abstract is None
    assert citymap.bbox == (-180.0, -85.0511287798, 180.0, 85.0511287798)
    assert default_request(d, "citymap").template == (
        "https://maps.example.org/mapproxy/wmts/citymap/GLOBAL_WEBMERCATOR/{z}/{x}/{y}.png"
    )
    assert d.layer("citymap_utm").refusal == Refusal(  # type: ignore[union-attr]
        reason="projection", crs=["EPSG:25832"]
    )


def test_arcgis_server_dialect() -> None:
    address = "https://maps.example.org/arcgis/rest/services/World/MapServer/WMTS?SERVICE=WMTS&REQUEST=GetCapabilities"
    d = parse(address, fixture("wmts-arcgis.xml"))
    # The KVP endpoint, not the RESTful one listed before it.
    assert d.tile_kvp_base == (
        "https://maps.example.org/arcgis/rest/services/World/MapServer/WMTS"
    )
    world = d.layer("World")
    assert world is not None and world.refusal is None
    assert world.grid == TileGrid(tile_matrix_set="default028mm", prefix="")
    assert world.tile_matrix_sets == ["default028mm", "GoogleMapsCompatible"]
    assert world.crs == ["EPSG:3857"]
    assert world.styles == [
        LayerStyle(name="default", title="Default Style", is_default=True)
    ]
    assert default_request(d, "World").template == (
        "https://maps.example.org/arcgis/rest/services/World/MapServer/WMTS"
        "?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=World&FORMAT=image%2Fpng"
        "&STYLE=default&TILEMATRIXSET=default028mm&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
    )


# Styles


def test_wmts_default_style_preferred() -> None:
    # QGIS, with a first style that is not the default one.
    body = fixture("wmts-qgis-server.xml").replace(
        b'<Style isDefault="true">',
        b'<Style><ows:Identifier>grey</ows:Identifier></Style><Style isDefault="true">',
        1,
    )
    qgis = parse(QGIS, body)
    area = qgis.layer("area")
    assert area is not None and [style.name for style in area.styles] == [
        "grey",
        "default",
    ]
    assert default_style(area) == "default"
    assert ADAPTER.default_resource(qgis, ["area"]).style == "default"  # type: ignore[union-attr]
    built = request(qgis, WmtsResource(layer="area"))
    assert built is not None and "&STYLE=default&" in built.template

    no_default = "<Style><ows:Identifier>first</ows:Identifier></Style><Style><ows:Identifier>second</ows:Identifier></Style>"
    empty = '<Style isDefault="true"><ows:Identifier/></Style>'
    d = parse(
        ADDRESS,
        document(
            layer("a", styles=no_default)
            + layer("b", styles="")
            + layer("c", styles=empty)
        ),
    )
    assert [default_style(d.layer(name)) for name in "abc"] == [  # type: ignore[arg-type]
        "first",
        "default",
        "",
    ]
    assert default_request(d, "a").template.startswith(
        "https://geo.example.org/wmts/a/first/"
    )
    assert default_request(d, "b").template.startswith(
        "https://geo.example.org/wmts/b/default/"
    )
    assert default_request(d, "c").template.startswith(
        "https://geo.example.org/wmts/c//"
    )


def test_wmts_styles_ported_from_style() -> None:
    styles = """<Style isDefault="true"><ows:Identifier>default</ows:Identifier><ows:Title>Colors</ows:Title>
      <LegendURL format="image/png" xlink:href="https://geo.example.org/legend-default.png"/></Style>
      <Style><ows:Identifier>grey</ows:Identifier><ows:Title>Grey</ows:Title>
      <LegendURL format="image/png" xlink:href="https://geo.example.org/legend-grey.png"/></Style>
      <Style><ows:Identifier>plain</ows:Identifier></Style>"""
    d = parse(ADDRESS, document(layer("a", styles=styles)))
    assert d.layer("a").styles == [  # type: ignore[union-attr]
        LayerStyle(
            name="default",
            title="Colors",
            legend_url="https://geo.example.org/legend-default.png",
            is_default=True,
        ),
        LayerStyle(
            name="grey",
            title="Grey",
            legend_url="https://geo.example.org/legend-grey.png",
        ),
        # As the web: a style without a title is titled with its identifier.
        LayerStyle(name="plain", title="plain"),
    ]
    # GeoWebCache's style without an identifier is kept, as it names it.
    assert gwc().layer("ws:quad").styles == [  # type: ignore[union-attr]
        LayerStyle(name="", is_default=True)
    ]
    built = request(d, WmtsResource(layer="a", style="grey"))
    assert built is not None
    assert built.legend_urls == ["https://geo.example.org/legend-grey.png"]
    assert request(d, WmtsResource(layer="a", style="plain")).legend_urls == []  # type: ignore[union-attr]


# Placeholders


def test_wmts_dimension_default_filled() -> None:
    template = "https://geo.example.org/wmts/a/{Time}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    dimension = "<Dimension><ows:Identifier>time</ows:Identifier><Default>2024</Default><Value>2023</Value><Value>2024</Value></Dimension>"
    d = parse(ADDRESS, document(layer("a", template=template, extra=dimension)))
    a = d.layer("a")
    assert a is not None and a.refusal is None
    assert a.resource_template == (
        "https://geo.example.org/wmts/a/2024/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    built = default_request(d, "a").template
    assert (
        built == "https://geo.example.org/wmts/a/2024/WebMercatorQuad/{z}/{y}/{x}.png"
    )
    assert "{Time}" not in built


def test_wmts_unknown_placeholder_refused() -> None:
    unknown = "https://geo.example.org/wmts/a/{Elevation}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    # A dimension without a default fills nothing.
    no_default = "<Dimension><ows:Identifier>Elevation</ows:Identifier><Value>0</Value></Dimension>"
    d = parse(
        ADDRESS,
        document(
            layer("a", template=unknown)
            + layer("b", template=unknown.replace("/a/", "/b/"), extra=no_default)
        ),
    )
    for name in ("a", "b"):
        found = d.layer(name)
        assert found is not None
        assert found.refusal == Refusal(reason="format")
        assert found.resource_template is None
        assert request(d, WmtsResource(layer=name)) is None


def test_convert_wmts_to_xyz() -> None:
    template = "https://geo.example.org/{style}/{TILEMATRIXSET}/{TileMatrix}/{tilerow}/{TileCol}/{Time}.png"
    assert convert_wmts_to_xyz(template, "", "EPSG:900913", "EPSG:900913:") == (
        "https://geo.example.org//EPSG:900913/EPSG:900913:{z}/{y}/{x}/{Time}.png"
    )
    # Without a style or grid, their placeholders stay.
    assert convert_wmts_to_xyz(template) == (
        "https://geo.example.org/{style}/{TILEMATRIXSET}/{z}/{y}/{x}/{Time}.png"
    )


def test_drawable_format() -> None:
    assert drawable_format(["image/jpeg", "image/png"]) == "image/png"
    assert drawable_format(["application/vnd.mapbox-vector-tile", "image/jpeg"]) == (
        "image/jpeg"
    )
    # As the web: a format containing a preferred one counts as it.
    assert drawable_format(["image/png8"]) == "image/png8"
    assert drawable_format(["image/png; mode=8bit"]) == "image/png; mode=8bit"
    assert drawable_format(["image/jpgpng"]) is None
    assert drawable_format([]) is None


def test_zoom_matrix_prefix() -> None:
    def matrix_set(crs: str, *matrices: TileMatrix) -> TileMatrixSet:
        return TileMatrixSet(identifier="s", supported_crs=crs, matrices=matrices)

    z0 = TileMatrix(identifier="g:0", scale_denominator=559082264.0287178)
    z1 = TileMatrix(identifier="g:1", scale_denominator=279541132.0143589)
    assert zoom_matrix_prefix(matrix_set("EPSG:3857", z0, z1)) == "g:"
    assert zoom_matrix_prefix(matrix_set("EPSG:25832", z0, z1)) is None
    assert zoom_matrix_prefix(matrix_set("EPSG:3857")) is None
    other = TileMatrix(identifier="h:1", scale_denominator=279541132.0143589)
    assert zoom_matrix_prefix(matrix_set("EPSG:3857", z0, other)) is None
    for broken in (
        TileMatrix(identifier="0", scale_denominator=None),
        TileMatrix(identifier="0", scale_denominator=0.0),
        TileMatrix(identifier="0", scale_denominator=-1.0),
        TileMatrix(identifier="0", scale_denominator=559082264.0, tile_width=0),
        TileMatrix(identifier="top", scale_denominator=559082264.0),
    ):
        assert zoom_matrix_prefix(matrix_set("EPSG:3857", broken)) is None, broken
    hidpi = TileMatrix(identifier="0", scale_denominator=279541132.0, tile_width=512)
    assert zoom_matrix_prefix(matrix_set("EPSG:3857", hidpi)) == ""


def test_long_matrix_identifier_is_linear() -> None:
    # A served identifier of many digits ending in a letter must not cost
    # time quadratic in its length.
    sets = QUAD.replace(
        "<ows:Identifier>1</ows:Identifier>",
        f"<ows:Identifier>{'1' * 200_000}x</ows:Identifier>",
    )
    start = time.monotonic()
    d = parse(ADDRESS, document(layer("a"), sets=sets))
    assert time.monotonic() - start < within(5)
    assert d.layer("a").refusal == Refusal(reason="grid")  # type: ignore[union-attr]


# Documents and refusals


def test_documents_step() -> None:
    url = "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetCapabilities"
    assert ADAPTER.documents(ADDRESS, {}) == [url]
    have = {url: FetchedDocument(url=url, status=200, body=document(layer("a")))}
    assert ADAPTER.documents(ADDRESS, have) == []


def test_not_a_wmts_document() -> None:
    for body in (
        b"<html><body>Geoportal</body></html>",
        fixture("wms-1.3.0.xml"),
        b"not xml",
    ):
        with pytest.raises(ServiceRefused, match="unrecognised"):
            parse(ADDRESS, body)


def test_nothing_to_add() -> None:
    nameless = "<Layer><ows:Title>No name</ows:Title><Format>image/png</Format></Layer>"
    for body in (document(""), document(nameless)):
        with pytest.raises(ServiceRefused, match="empty"):
            parse(ADDRESS, body)


def test_title_falls_back_to_host() -> None:
    body = document(layer("a")).replace(
        b"<ows:ServiceIdentification><ows:Title>Tiles</ows:Title></ows:ServiceIdentification>",
        b"",
    )
    d = parse(ADDRESS, body)
    assert (d.title, d.provider) == ("geo.example.org", None)
    assert d.layer("a").title == "a"  # type: ignore[union-attr]


def test_missing_document_unreachable() -> None:
    with pytest.raises(ServiceRefused, match="unreachable"):
        ADAPTER.parse(ADDRESS, {})


def test_resource_model() -> None:
    assert ADAPTER.kind == "wmts"
    assert ADAPTER.resource_model is WmtsResource


# Resource URLs


def test_feature_info_resource_url_is_no_tile_template() -> None:
    # A FeatureInfo template in a drawable format, listed first, is never the
    # tile template; its {J} and {I} would refuse the layer if it were.
    info = '<ResourceURL format="image/png" resourceType="FeatureInfo" template="https://geo.example.org/info/{TileMatrix}/{TileRow}/{TileCol}/{J}/{I}.png"/>'
    only_info = layer("b", template="", extra=info)
    d = parse(ADDRESS, document(layer("a", extra=info) + only_info))
    assert found(d, "a").resource_template == (
        "https://geo.example.org/wmts/a/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    assert found(d, "a").refusal is None
    # Without a tile template and without KVP, the tiles cannot be asked for.
    assert found(d, "b").refusal == Refusal(reason="no_tiles")
    with_kvp = parse(
        ADDRESS,
        document(only_info, operations=kvp_operations("https://geo.example.org/kvp")),
    )
    assert found(with_kvp, "b").resource_template == (
        "https://geo.example.org/kvp?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=b"
        "&FORMAT=image%2Fpng&STYLE={Style}&TILEMATRIXSET={TileMatrixSet}"
        "&TILEMATRIX={TileMatrix}&TILEROW={TileRow}&TILECOL={TileCol}"
    )


def test_resource_url_must_be_an_http_address() -> None:
    # Skipped as a candidate, as a KVP address that is no http address is.
    tail = "{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    relative = layer("a", template=f"/wmts/a/{tail}")
    other_scheme = layer("b", template=f"ftp://geo.example.org/wmts/b/{tail}")
    second = '<ResourceURL format="image/jpeg" resourceType="tile" template="https://geo.example.org/wmts/c/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpg"/>'
    then_valid = layer("c", template=f"/wmts/c/{tail}", extra=second)
    layers = relative + other_scheme + then_valid
    d = parse(ADDRESS, document(layers))
    assert found(d, "a").refusal == Refusal(reason="no_tiles")
    assert found(d, "a").resource_template is None
    assert found(d, "b").refusal == Refusal(reason="no_tiles")
    assert found(d, "c").resource_template == (
        f"https://geo.example.org/wmts/c/{tail[:-4]}.jpg"
    )
    # With KVP, such a layer is drawn through it.
    with_kvp = parse(
        ADDRESS,
        document(layers, operations=kvp_operations("https://geo.example.org/kvp")),
    )
    a = found(with_kvp, "a")
    assert a.refusal is None and a.resource_template is not None
    assert a.resource_template.startswith("https://geo.example.org/kvp?")
    # A layer whose only template is relative is never drawn from the page's
    # own host in server delivery, even without a connection host.
    assert request(d, WmtsResource(layer="a"), "server", None) is None


def test_default_format_is_the_chosen_resource_urls() -> None:
    # The layer lists PNG and JPEG, but only JPEG tiles have a template.
    jpeg = '<ResourceURL format="image/jpeg" resourceType="tile" template="https://geo.example.org/wmts/a/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpg"/>'
    rest = layer("a", template="", extra="<Format>image/jpeg</Format>" + jpeg)
    kvp = layer("b", template="", extra="<Format>image/jpeg</Format>")
    d = parse(
        ADDRESS,
        document(rest + kvp, operations=kvp_operations("https://geo.example.org/kvp")),
    )
    a = found(d, "a")
    assert a.formats == ["image/jpeg"]
    assert ADAPTER.default_resource(d, ["a"]).format == "image/jpeg"  # type: ignore[union-attr]
    assert default_request(d, "a").template.endswith(".jpg")
    # A layer drawn through KVP keeps its Format elements and the first
    # drawable one of them, which its template carries.
    b = found(d, "b")
    assert b.formats == ["image/png", "image/jpeg"]
    assert ADAPTER.default_resource(d, ["b"]).format == "image/png"  # type: ignore[union-attr]
    assert "&FORMAT=image%2Fpng&" in default_request(d, "b").template


# Server delivery without a connection host


def test_server_delivery_without_connection_host_refused() -> None:
    d = parse(ADDRESS, document(layer("a")))
    assert request(d, WmtsResource(layer="a"), "server", None) is None
    # A template without a host does not match a missing connection host.
    hostless = ServiceDescription(
        kind="wmts",
        address=ADDRESS,
        title="t",
        multiple=False,
        mode="live",
        direct=False,
        layers=[
            ServiceLayer(
                name="a",
                title="a",
                grid=TileGrid(tile_matrix_set="q"),
                grids=[TileGrid(tile_matrix_set="q")],
                resource_template="/tiles/{TileMatrix}/{TileRow}/{TileCol}.png",
            )
        ],
    )
    assert request(hostless, WmtsResource(layer="a")) is not None
    assert request(hostless, WmtsResource(layer="a"), "server", None) is None


# Edges: zoom tolerance, CRS order, dimension names


def test_zoom_tolerance_edges() -> None:
    def scale(level: int, offset: float) -> float:
        # The scale whose tiles span the zoom level plus offset.
        return WEB_MERCATOR_EXTENT / (256 * OGC_PIXEL_SIZE * 2 ** (level + offset))

    for offset, drawable in (
        (0.0, True),
        (0.0099, True),
        (-0.0099, True),
        (0.0101, False),
        (-0.0101, False),
    ):
        tms = TileMatrixSet(
            identifier="s",
            supported_crs="EPSG:3857",
            matrices=(
                TileMatrix(identifier="0", scale_denominator=scale(0, offset)),
                TileMatrix(identifier="1", scale_denominator=scale(1, offset)),
            ),
        )
        assert (zoom_matrix_prefix(tms) is not None) is drawable, offset


def test_crs_in_document_order_not_link_order() -> None:
    sets = quad("utm", crs="EPSG:25832") + quad("gk", crs="EPSG:31467") + QUAD
    links = ("WebMercatorQuad", "gk", "utm")
    d = parse(ADDRESS, document(layer("a", links=links), sets=sets))
    assert found(d, "a").crs == ["EPSG:25832", "EPSG:31467", "EPSG:3857"]


def test_dimension_matched_in_any_case() -> None:
    template = "https://geo.example.org/wmts/a/{time}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    dimension = "<Dimension><ows:Identifier>TIME</ows:Identifier><Default>2024</Default></Dimension>"
    d = parse(ADDRESS, document(layer("a", template=template, extra=dimension)))
    assert found(d, "a").resource_template == (
        "https://geo.example.org/wmts/a/2024/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    )


def test_dimension_named_like_a_known_placeholder_ignored() -> None:
    dimension = "<Dimension><ows:Identifier>TileMatrix</ows:Identifier><Default>5</Default></Dimension>"
    d = parse(ADDRESS, document(layer("a", extra=dimension)))
    assert found(d, "a").refusal is None
    assert default_request(d, "a").template == (
        "https://geo.example.org/wmts/a/default/WebMercatorQuad/{z}/{y}/{x}.png"
    )


# Limits: inputs that would amplify a small document, each bounded in size,
# time or refused, and each limit on its own.


def test_dimension_default_in_many_placeholders_refused() -> None:
    # A dimension default filled into thousands of placeholders.
    template = (
        "https://geo.example.org/"
        + "{t}" * 3_333
        + "/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    dimension = f"<Dimension><ows:Identifier>t</ows:Identifier><Default>{'a' * 30_000}</Default></Dimension>"
    d, seconds = timed_parse(document(layer("a", template=template, extra=dimension)))
    a = found(d, "a")
    assert (a.refusal, a.resource_template) == (Refusal(reason="format"), None)
    assert json_size(d) < 4_000
    assert seconds < within(5)


def test_placeholder_cap() -> None:
    def template(count: int) -> str:
        # count placeholders: the dimension's and the five known ones.
        return (
            "https://geo.example.org/"
            + "{t}/" * (count - 5)
            + "{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
        )

    dimension = (
        "<Dimension><ows:Identifier>t</ows:Identifier><Default>a</Default></Dimension>"
    )
    d = parse(
        ADDRESS,
        document(
            layer("a", template=template(16), extra=dimension)
            + layer("b", template=template(17), extra=dimension)
        ),
    )
    assert found(d, "a").refusal is None
    b = found(d, "b")
    assert (b.refusal, b.resource_template) == (Refusal(reason="format"), None)


def test_filled_template_length_cap() -> None:
    template = "https://geo.example.org/{t}/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    # What the default request fills in besides the dimension.
    rest = convert_wmts_to_xyz(
        template.replace("{t}", ""), "default", "WebMercatorQuad"
    )
    room = URL_MAX_CHARS - len(rest)

    def dimension(length: int) -> str:
        return f"<Dimension><ows:Identifier>t</ows:Identifier><Default>{'a' * length}</Default></Dimension>"

    d = parse(
        ADDRESS,
        document(
            layer("a", template=template, extra=dimension(room))
            + layer("b", template=template, extra=dimension(room + 1))
        ),
    )
    assert len(default_request(d, "a").template) == URL_MAX_CHARS
    b = found(d, "b")
    assert (b.refusal, b.resource_template) == (Refusal(reason="format"), None)


def test_long_style_in_many_placeholders_refused() -> None:
    # A long style name in thousands of {Style} placeholders.
    template = (
        "https://geo.example.org/"
        + "{Style}" * 3_000
        + "/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    styles = f'<Style isDefault="true"><ows:Identifier>{"s" * 33_333}</ows:Identifier></Style>'
    d, seconds = timed_parse(document(layer("a", template=template, styles=styles)))
    a = found(d, "a")
    assert (a.refusal, a.resource_template, a.styles) == (
        Refusal(reason="format"),
        None,
        [],
    )
    resource = WmtsResource(layer="a")
    assert request(d, resource, "server", "geo.example.org") is None
    assert json_size(d) < 4_000
    assert seconds < within(5)


def test_long_stored_style_not_built() -> None:
    # A stored style can be of any length; the template is measured before
    # it is filled.
    d = parse(ADDRESS, document(layer("a")))
    room = URL_MAX_CHARS - (len(default_request(d, "a").template) - len("default"))
    at_cap = request(d, WmtsResource(layer="a", style="s" * room))
    assert at_cap is not None and len(at_cap.template) == URL_MAX_CHARS
    assert request(d, WmtsResource(layer="a", style="s" * (room + 1))) is None
    assert request(d, WmtsResource(layer="a", style="s" * 10_000_000)) is None


def test_map_request_bounds_a_description_it_did_not_parse() -> None:
    def described(template: str, prefix: str = "") -> ServiceDescription:
        grid = TileGrid(tile_matrix_set="q", prefix=prefix)
        entry = ServiceLayer(
            name="a", title="a", grid=grid, grids=[grid], resource_template=template
        )
        return ServiceDescription(
            kind="wmts",
            address=ADDRESS,
            title="t",
            multiple=False,
            mode="live",
            direct=False,
            layers=[entry],
        )

    resource = WmtsResource(layer="a")
    template = "https://geo.example.org/{TileMatrix}/{TileRow}/{TileCol}.png"
    assert request(described(template, "p" * 100), resource) is not None
    assert request(described(template, "p" * URL_MAX_CHARS), resource) is None
    many = "https://geo.example.org/" + "{TileRow}/" * 15 + "{TileMatrix}/{TileCol}.png"
    assert request(described(many), resource) is None
    assert request(described(many.replace("{TileRow}/", "", 1)), resource) is not None


def test_long_prefix_in_many_placeholders_refused() -> None:
    # A long matrix prefix in thousands of {TileMatrix}.
    template = (
        "https://geo.example.org/"
        + "{TileMatrix}" * 3_000
        + "/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    sets = quad(prefix="x" * 33_333)
    d, seconds = timed_parse(document(layer("a", template=template), sets=sets))
    a = found(d, "a")
    assert (a.refusal, a.grid, a.grids) == (Refusal(reason="format"), None, [])
    assert request(d, WmtsResource(layer="a")) is None
    assert json_size(d) < 4_000
    assert seconds < within(5)


def test_matrix_identifier_cap() -> None:
    # A set whose matrix identifiers are longer than a name may be is not
    # drawn: its prefix would be copied into every layer linking it.
    longest = "x" * (NAME_MAX_CHARS - 1)
    sets = quad("ok", prefix=longest) + quad("long", prefix=longest + "x")
    d = parse(
        ADDRESS,
        document(layer("a", links=("ok",)) + layer("b", links=("long",)), sets=sets),
    )
    assert found(d, "a").grids == [TileGrid(tile_matrix_set="ok", prefix=longest)]
    b = found(d, "b")
    assert (b.refusal, b.grids) == (Refusal(reason="grid"), [])


def test_long_kvp_base_not_copied_into_every_layer() -> None:
    # A long GetTile address copied into every layer's template.
    base = "https://geo.example.org/wmts?a=" + "x" * 60_000
    layers = "".join(
        f"<Layer><ows:Identifier>l{i}</ows:Identifier><Format>image/png</Format>"
        "<TileMatrixSetLink><TileMatrixSet>WebMercatorQuad</TileMatrixSet></TileMatrixSetLink></Layer>"
        for i in range(1_600)
    )
    d, seconds = timed_parse(document(layers, operations=kvp_operations(base)))
    assert d.tile_kvp_base is None
    assert all(entry.refusal == Refusal(reason="no_tiles") for entry in d.layers)
    assert json_size(d) < 2_000_000
    assert seconds < within(5)


def test_kvp_base_cap() -> None:
    start = "https://geo.example.org/wmts?map="
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    kvp_layer = layer("a", template="")
    # A longer base is not used; the next GetTile address is.
    d = parse(
        ADDRESS,
        document(
            kvp_layer,
            operations=kvp_operations(at_cap + "x", "https://geo.example.org/kvp"),
        ),
    )
    assert d.tile_kvp_base == "https://geo.example.org/kvp"
    # A base at the cap is used, but every template built on it is longer.
    d = parse(ADDRESS, document(kvp_layer, operations=kvp_operations(at_cap)))
    assert d.tile_kvp_base == at_cap
    a = found(d, "a")
    assert (a.refusal, a.resource_template) == (Refusal(reason="format"), None)


def test_kvp_base_measured_before_and_after_encoding() -> None:
    kvp_layer = layer("a", template="")
    # Short as written, but each "/" is encoded as "%2F" again.
    expanding = "https://geo.example.org/wmts?map=" + "/" * 1_500
    # An address longer than the cap is not read at all, even though GOAT
    # would drop the parameter that makes it long.
    long_written = "https://geo.example.org/kvp?SERVICE=" + "x" * URL_MAX_CHARS
    for href in (expanding, long_written):
        d = parse(ADDRESS, document(kvp_layer, operations=kvp_operations(href)))
        assert d.tile_kvp_base is None, href[:40]
        assert found(d, "a").refusal == Refusal(reason="no_tiles")


def test_dimension_default_with_placeholders() -> None:
    template = "https://geo.example.org/wmts/a/{t}/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"

    def dimension(default: str) -> str:
        return f"<Dimension><ows:Identifier>t</ows:Identifier><Default>{default}</Default></Dimension>"

    d = parse(
        ADDRESS,
        document(
            # Known placeholders brought in by the default count too.
            layer("a", template=template, extra=dimension("{TileRow}" * 12))
            + layer("b", template=template, extra=dimension("{TileRow}" * 11))
            # An unknown one is never left in a URL.
            + layer("c", template=template, extra=dimension("{Elevation}"))
        ),
    )
    for name in ("a", "c"):
        refused = found(d, name)
        assert (refused.refusal, refused.resource_template) == (
            Refusal(reason="format"),
            None,
        ), name
    assert found(d, "b").refusal is None


def test_long_supported_crs_read_once() -> None:
    # A long SupportedCRS of a set every layer links.
    sets = quad(crs="x" * 1_000_000)
    layers = "".join(layer(f"l{i}") for i in range(1_000))
    d, seconds = timed_parse(document(layers, sets=sets))
    assert seconds < within(5)
    # The code is too long to keep, so the set is in no known projection.
    assert all(
        entry.refusal == Refusal(reason="projection", crs=[]) for entry in d.layers
    )
    assert json_size(d) < 2_000_000


def test_set_crs_normalised_once_per_set(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each set's CRS is read once, not once per layer linking it.
    normalised: list[str] = []
    checked: list[str] = []
    real_normalise, real_check = ogc.normalise_crs, ogc.is_web_mercator

    def normalise(crs: str) -> str:
        normalised.append(crs)
        return real_normalise(crs)

    def check(crs: str) -> bool:
        checked.append(crs)
        return real_check(crs)

    monkeypatch.setattr(wmts, "normalise_crs", normalise)
    monkeypatch.setattr(wmts, "is_web_mercator", check)
    sets = QUAD + quad("utm", crs="EPSG:25832")
    # Refused layers (no template, no KVP), so the refusal is worked out.
    layers = "".join(
        layer(f"l{i}", template="", links=("utm", "WebMercatorQuad")) for i in range(50)
    )
    d = parse(ADDRESS, document(layers, sets=sets))
    assert all(entry.refusal == Refusal(reason="no_tiles") for entry in d.layers)
    assert len(normalised) <= 2
    assert len(checked) <= 4


def test_long_matrix_prefix_not_copied_into_every_layer() -> None:
    # A long matrix prefix of a set every layer links.
    sets = quad(prefix="p" * 1_000_000)
    layers = "".join(layer(f"l{i}") for i in range(1_000))
    d, seconds = timed_parse(document(layers, sets=sets))
    assert all(entry.refusal == Refusal(reason="grid") for entry in d.layers)
    assert seconds < within(5)
    assert json_size(d) < 2_000_000


def test_crs_code_cap() -> None:
    # Codes are dropped past the cap, whatever they end in.
    kept = "x" * (CRS_CODE_MAX_CHARS - 5) + ":3857"
    dropped = "x" * (CRS_CODE_MAX_CHARS - 4) + ":3857"
    sets = quad("kept", crs=kept) + quad("dropped", crs=dropped)
    d = parse(
        ADDRESS,
        document(
            layer("a", links=("kept",)) + layer("b", links=("dropped",)), sets=sets
        ),
    )
    a = found(d, "a")
    assert (a.crs, a.refusal, a.grids) == (
        [kept],
        None,
        [TileGrid(tile_matrix_set="kept")],
    )
    b = found(d, "b")
    assert (b.crs, b.refusal, b.grids) == ([], Refusal(reason="projection"), [])


def test_crs_list_cap_keeps_web_mercator() -> None:
    others = [f"s{code}" for code in range(40)]
    sets = "".join(quad(name, crs=f"EPSG:{2000 + n}") for n, name in enumerate(others))
    sets += QUAD
    d = parse(
        ADDRESS,
        document(
            layer("a", links=(*others, "WebMercatorQuad"))
            + layer("b", links=tuple(others)),
            sets=sets,
        ),
    )
    a = found(d, "a")
    assert len(a.crs) == CRS_LIST_MAX and a.crs[-1] == "EPSG:3857"
    assert a.crs[:-1] == [f"EPSG:{2000 + n}" for n in range(CRS_LIST_MAX - 1)]
    assert a.refusal is None
    b = found(d, "b")
    assert b.refusal == Refusal(
        reason="projection", crs=[f"EPSG:{2000 + n}" for n in range(CRS_LIST_MAX)]
    )
    # Web Mercator codes are capped too: any name ending in a Web Mercator
    # code counts as one.
    mercator = [f"m{n}" for n in range(CRS_LIST_MAX + 8)]
    sets = "".join(quad(name, crs=f"m{n}:3857") for n, name in enumerate(mercator))
    d = parse(ADDRESS, document(layer("c", links=tuple(mercator)), sets=sets))
    assert found(d, "c").crs == [f"m{n}:3857" for n in range(CRS_LIST_MAX)]


def test_layer_cap() -> None:
    named = layer("a")
    at_cap = parse(ADDRESS, document(named + "<Layer/>" * (MAX_LAYERS - 1)))
    assert [entry.name for entry in at_cap.layers] == ["a"]
    with pytest.raises(DocumentRefused) as refused:
        parse(ADDRESS, document(named + "<Layer/>" * MAX_LAYERS))
    assert refused.value.reason == "too_large"


def test_name_caps() -> None:
    longest = "n" * NAME_MAX_CHARS
    template = "https://geo.example.org/wmts/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"
    styles = (
        f"<Style><ows:Identifier>{longest}x</ows:Identifier></Style>"
        f"<Style><ows:Identifier>{longest}</ows:Identifier><ows:Title>{'T' * 600}</ows:Title></Style>"
    )
    sets = QUAD + quad(longest) + quad(longest + "s")
    d = parse(
        ADDRESS,
        document(
            layer(longest, template=template, title="T" * 600, styles=styles)
            + layer(longest + "x", template=template)
            + layer("b", template=template, links=(longest + "s", longest)),
            sets=sets,
        ),
    )
    # A layer whose name is too long is skipped, a long title is cut.
    assert [entry.name for entry in d.layers] == [longest, "b"]
    first = found(d, longest)
    assert first.title == "T" * NAME_MAX_CHARS
    # So is a style whose name is too long; a long style title is cut.
    assert first.styles == [LayerStyle(name=longest, title="T" * NAME_MAX_CHARS)]
    # A link to a set whose identifier is too long is skipped.
    b = found(d, "b")
    assert b.tile_matrix_sets == [longest]
    assert b.grids == [TileGrid(tile_matrix_set=longest)]


def test_styles_cap() -> None:
    names = [f"s{n}" for n in range(STYLES_MAX + 8)]
    # A repeated name counts once, as its first style.
    styles = (
        "<Style><ows:Identifier>s0</ows:Identifier><ows:Title>first</ows:Title></Style>"
    )
    styles += "".join(
        f"<Style><ows:Identifier>{name}</ows:Identifier></Style>" for name in names
    )
    d = parse(ADDRESS, document(layer("a", styles=styles)))
    kept = found(d, "a").styles
    assert [style.name for style in kept] == names[:STYLES_MAX]
    assert kept[0].title == "first"


def test_shared_string_trips_the_running_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A GetTile address just under the cap, copied into the template of
    # thousands of layers: refused while the layers are built, before the
    # finished description is measured.
    base = "https://geo.example.org/wmts?a=" + "x" * 3_700
    elements = [
        f"<Layer><ows:Identifier>l{i}</ows:Identifier><Format>image/png</Format>"
        "<TileMatrixSetLink><TileMatrixSet>WebMercatorQuad</TileMatrixSet></TileMatrixSetLink></Layer>"
        for i in range(3_000)
    ]
    # Each template is within the cap: only the copies add up.
    few = parse(
        ADDRESS, document("".join(elements[:30]), operations=kvp_operations(base))
    )
    assert all(entry.refusal is None for entry in few.layers)

    def finished(description: ServiceDescription) -> None:
        raise AssertionError("the finished description was built")

    monkeypatch.setattr(wmts, "check_description_size", finished)
    body = document("".join(elements), operations=kvp_operations(base))
    start = time.monotonic()
    with pytest.raises(DocumentRefused) as refused:
        parse(ADDRESS, body)
    assert refused.value.reason == "too_large"
    assert time.monotonic() - start < within(5)


def test_budget_charged_for_every_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    charged: list[str] = []
    real = limits.DescriptionBudget.charge

    def charge(
        self: limits.DescriptionBudget, *texts: str | None, entries: int = 1
    ) -> None:
        charged.extend(text for text in texts if text)
        real(self, *texts, entries=entries)

    monkeypatch.setattr(limits.DescriptionBudget, "charge", charge)
    code = "x" * (CRS_CODE_MAX_CHARS - 5) + ":3857"
    styles = '<Style isDefault="true"><ows:Identifier>shared-style</ows:Identifier><LegendURL xlink:href="https://geo.example.org/legend.png"/></Style>'
    layers = "".join(layer(f"l{n}", styles=styles) for n in range(20))
    parse(ADDRESS, document(layers, sets=quad(crs=code, prefix="grid-prefix:")))
    # What every layer holds is charged once per layer, shared or not.
    for text in (code, "https://geo.example.org/legend.png", "image/png"):
        assert charged.count(text) == 20, text
    # The style's name, and its title, which is its name.
    assert charged.count("shared-style") == 40
    # The grid is in grids and again in grid; its set is also a link.
    assert charged.count("grid-prefix:") == 40
    assert charged.count("WebMercatorQuad") == 60
    assert (
        sum(text.startswith("https://geo.example.org/wmts/l") for text in charged) == 20
    )
    # A projection refusal repeats the layer's CRS codes.
    charged.clear()
    utm = "".join(layer(f"u{n}", links=("utm",)) for n in range(20))
    parse(ADDRESS, document(utm, sets=quad("utm", crs="EPSG:25832")))
    assert charged.count("EPSG:25832") == 40


def test_legend_url_cap() -> None:
    start = "https://geo.example.org/legend.png?l="
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    styles = (
        f'<Style isDefault="true"><ows:Identifier>a</ows:Identifier><LegendURL xlink:href="{at_cap}"/></Style>'
        f'<Style><ows:Identifier>b</ows:Identifier><LegendURL xlink:href="{at_cap}x"/></Style>'
    )
    d = parse(ADDRESS, document(layer("a", styles=styles)))
    assert [style.legend_url for style in found(d, "a").styles] == [at_cap, None]


def test_layers_share_one_grid_per_set() -> None:
    # Each layer refers to its set's one grid instead of a copy of it.
    d = parse(ADDRESS, document(layer("a") + layer("b")))
    a, b = found(d, "a"), found(d, "b")
    assert a.grid is a.grids[0]
    assert a.grids[0] is b.grids[0]


def test_finished_description_size_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    body = document(layer("a") + layer("b"))
    size = json_size(parse(ADDRESS, body))
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", size)
    parse(ADDRESS, body)
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", size - 1)
    with pytest.raises(DocumentRefused) as refused:
        parse(ADDRESS, body)
    assert refused.value.reason == "too_large"
