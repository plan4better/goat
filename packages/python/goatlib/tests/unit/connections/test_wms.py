"""The WMS adapter: the web's WMS block of parseCapabilities and its "service
styles" block, plus WMS 1.1.1, inherited styles, static capabilities files,
the limits a description is built within and the WFS the same address may
also offer."""

import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TypeVar
from urllib.parse import parse_qs, urlsplit

import pytest
from goatlib.connections import limits, wms
from goatlib.connections.base import Adapter
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.inspect import for_browser
from goatlib.connections.limits import (
    CRS_CODE_MAX_CHARS,
    CRS_LIST_MAX,
    MAX_LAYERS,
    NAME_MAX_CHARS,
    STYLES_MAX,
    URL_MAX_CHARS,
)
from goatlib.connections.model import (
    AlsoWfs,
    Delivery,
    FetchedDocument,
    LayerStyle,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.ogc import capabilities_request_url
from goatlib.connections.registry import ADAPTER_MODULES, adapter_for
from goatlib.connections.resources import LayerResource, WmsResource, WmtsResource
from goatlib.connections.wfs import WfsAdapter
from goatlib.connections.wms import WMS_VERSIONS, WmsAdapter, WmsVersion

from .timing import within

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"

# The web test's address, its host rewritten as in the fixture.
WMS_URL = (
    "https://geo.example.org/geobasis/wms_nw_dop?SERVICE=WMS&REQUEST=GetCapabilities"
)
ADDR = "https://geo.example.org/wms"
ADDR_CAPS = "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities"
ADDR_WFS_CAPS = "https://geo.example.org/wms?SERVICE=WFS&REQUEST=GetCapabilities"

# Checked by mypy against the protocol, parameter names and keywords included.
ADAPTER: Adapter = WmsAdapter()


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fetched(url: str, body: bytes | None, status: int = 200) -> FetchedDocument:
    return FetchedDocument(url=url, status=status, body=body)


def parse_wms(
    address: str = WMS_URL,
    body: bytes | None = None,
    extra: Mapping[str, FetchedDocument] | None = None,
) -> ServiceDescription:
    url = capabilities_request_url(address, "wms")
    document = fetched(url, fixture("wms-1.3.0.xml") if body is None else body)
    return ADAPTER.parse(address, {url: document, **(extra or {})})


def capabilities(
    root_layer: str,
    *,
    version: str = "1.3.0",
    get_map: str = "https://geo.example.org/wms?",
    service: str = "<Title>Test</Title>",
) -> bytes:
    """A capabilities document of this version around the root layer."""
    if version == "1.3.0":
        root = 'WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms"'
    else:
        root = f'WMT_MS_Capabilities version="{version}"'
    name = root.split()[0]
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<{root} xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name>{service}</Service>
  <Capability>
    <Request><GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="{get_map}"/></Get></HTTP></DCPType></GetMap></Request>
    {root_layer}
  </Capability>
</{name}>""".encode()


def wms_doc(layers: str, **options: str) -> bytes:
    """A WMS 1.3.0 document whose Web Mercator root holds these layers."""
    return capabilities(
        f"<Layer><Title>Root</Title><CRS>EPSG:3857</CRS>{layers}</Layer>", **options
    )


def map_request(
    description: ServiceDescription,
    resource: LayerResource | None = None,
    *,
    names: Sequence[str] = (),
    delivery: Delivery = "browser",
    connection_host: str | None = None,
) -> MapRequest | None:
    if resource is None:
        resource = ADAPTER.default_resource(description, names)
    return ADAPTER.map_request(
        description, resource, delivery=delivery, connection_host=connection_host
    )


def built(
    description: ServiceDescription,
    *names: str,
    delivery: Delivery = "browser",
    connection_host: str | None = None,
) -> MapRequest:
    request = map_request(
        description, names=names, delivery=delivery, connection_host=connection_host
    )
    assert request is not None
    return request


def query(template: str) -> dict[str, list[str]]:
    url = template.replace("{bbox-epsg-3857}", "0,0,1,1")
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


T = TypeVar("T")


def timed(run: Callable[[], T]) -> tuple[T, float]:
    started = time.perf_counter()
    result = run()
    return result, time.perf_counter() - started


def json_size(description: ServiceDescription) -> int:
    return len(description.model_dump_json().encode())


def legend_graphic(base: str, layer: str, style: str, version: str = "1.3.0") -> str:
    """The GetLegendGraphic fallback on the GetMap address, its own query first."""
    return (
        f"{base}{'&' if '?' in base else '?'}service=WMS&REQUEST=GetLegendGraphic"
        f"&layer={layer}&FORMAT=image/png&TRANSPARENT=true&VERSION={version}"
        f"&STYLE={style}&SLD_VERSION=1.1.0"
    )


# The web's WMS block of parseCapabilities


def test_service_fields() -> None:
    d = parse_wms()
    assert (d.kind, d.version, d.title, d.provider, d.multiple, d.mode) == (
        "wms",
        "1.3.0",
        "Digitale Orthophotos NRW",
        "Geobasis NRW",
        True,
        "live",
    )
    assert (d.address, d.direct, d.get_map_base) == (
        WMS_URL,
        False,
        "https://geo.example.org/geobasis/wms_nw_dop",
    )


def test_groups_and_order() -> None:
    d = parse_wms()
    assert [layer.group_title for layer in d.layers] == [
        None,
        "Orthophotos",
        "Orthophotos",
    ]
    assert [layer.name for layer in d.layers] == [
        "nw_dop_nir",
        "nw_dop_rgb",
        "nw_dop_cir",
    ]
    assert [layer.group_id for layer in d.layers] == [
        "root",
        "root/Orthophotos",
        "root/Orthophotos",
    ]
    rgb = d.layer("nw_dop_rgb")
    assert rgb is not None
    assert (rgb.title, rgb.abstract) == ("DOP colour", "True-colour aerial imagery.")


def test_groups_merged_by_id() -> None:
    # A group named "a/b" has the id of a group "b" inside a group "a". The
    # web keeps one group per id, titled by the first layer that opened it,
    # so their layers are listed together.
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Name>a/b</Name><Title>Slash</Title>"
            "<Layer><Name>x</Name></Layer></Layer>"
            "<Layer><Name>a</Name><Title>A</Title>"
            "<Layer><Name>b</Name><Title>B</Title>"
            "<Layer><Name>y</Name></Layer></Layer></Layer>"
        ),
    )
    assert [(layer.name, layer.group_id, layer.group_title) for layer in d.layers] == [
        ("a/b", "root", None),
        ("a", "root", None),
        ("x", "root/a/b", "Slash"),
        ("y", "root/a/b", "Slash"),
        ("b", "root/a", "A"),
    ]


def test_inherits_crs_and_bounds() -> None:
    rgb = parse_wms().layer("nw_dop_rgb")
    assert rgb is not None
    assert {"EPSG:3857", "EPSG:25832"} <= set(rgb.crs)
    assert rgb.bbox == (5.8, 50.3, 9.5, 52.6)


def test_projection_refusal() -> None:
    d = parse_wms()
    nir, rgb, cir = d.layer("nw_dop_nir"), d.layer("nw_dop_rgb"), d.layer("nw_dop_cir")
    assert nir is not None and rgb is not None and cir is not None
    assert nir.refusal == Refusal(reason="projection", crs=["EPSG:25832"])
    assert rgb.refusal is None and cir.refusal is None


def test_no_crs_at_all_is_not_refused() -> None:
    # A document that lists no projection cannot be judged; it is let through.
    d = parse_wms(
        ADDR,
        capabilities(
            "<Layer><Title>Root</Title><Layer><Name>a</Name><Title>A</Title></Layer></Layer>"
        ),
    )
    a = d.layer("a")
    assert a is not None and (a.crs, a.refusal) == ([], None)


def test_combined_getmap() -> None:
    d = parse_wms()
    r = ADAPTER.map_request(
        d,
        WmsResource(layers=["nw_dop_rgb", "nw_dop_cir"]),
        delivery="browser",
        connection_host=None,
    )
    assert r is not None
    url = urlsplit(r.template.replace("{bbox-epsg-3857}", "0,0,1,1"))
    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        "https://geo.example.org/geobasis/wms_nw_dop"
    )
    q = parse_qs(url.query)
    assert q["layers"] == ["nw_dop_rgb,nw_dop_cir"]
    assert q["STYLES"] == ["default,"]
    assert q["VERSION"] == ["1.3.0"]
    assert len(r.legend_urls) == 2


def test_same_template_as_web() -> None:
    # What buildLayerRequest gave on the web fixture (vitest), with
    # www.wms.nrw.de rewritten to the fixture's geo.example.org. The templates
    # are the web's but for the tile size, changed on purpose: 512 px images
    # (wms.TILE_SIZE) where the web asked for 256 px ones, and the request
    # carries that size for the map's source. The GetLegendGraphic fallback
    # keeps the server's own map= where the web dropped it.
    d = parse_wms()
    assert built(d, "nw_dop_rgb") == MapRequest(
        template=(
            "https://geo.example.org/geobasis/wms_nw_dop?bbox={bbox-epsg-3857}"
            "&service=WMS&REQUEST=GetMap&layers=nw_dop_rgb&FORMAT=image/png"
            "&TRANSPARENT=true&WIDTH=512&HEIGHT=512&SRS=EPSG:3857&CRS=EPSG:3857"
            "&VERSION=1.3.0&STYLES=default&DPI=90&MAP_RESOLUTION=90"
            "&FORMAT_OPTIONS=dpi:90"
        ),
        legend_urls=["https://geo.example.org/legend/dop.png"],
        tile_size=512,
    )
    own = parse_wms(
        "https://maps.example.org/ows?map=/srv/city.map&SERVICE=WMS&REQUEST=GetCapabilities"
    )
    assert built(own, "nw_dop_rgb", "nw_dop_cir") == MapRequest(
        template=(
            "https://maps.example.org/ows?map=%2Fsrv%2Fcity.map&bbox={bbox-epsg-3857}"
            "&service=WMS&REQUEST=GetMap&layers=nw_dop_rgb,nw_dop_cir&FORMAT=image/png"
            "&TRANSPARENT=true&WIDTH=512&HEIGHT=512&SRS=EPSG:3857&CRS=EPSG:3857"
            "&VERSION=1.3.0&STYLES=default,&DPI=90&MAP_RESOLUTION=90"
            "&FORMAT_OPTIONS=dpi:90"
        ),
        legend_urls=[
            "https://geo.example.org/legend/dop.png",
            "https://maps.example.org/ows?map=%2Fsrv%2Fcity.map&service=WMS"
            "&REQUEST=GetLegendGraphic&layer=nw_dop_cir&FORMAT=image/png"
            "&TRANSPARENT=true&VERSION=1.3.0&STYLE=default&SLD_VERSION=1.1.0",
        ],
        tile_size=512,
    )


def sized(template: str) -> tuple[int, int]:
    """The WIDTH and HEIGHT a GetMap template asks for."""
    q = query(template)
    return int(q["WIDTH"][0]), int(q["HEIGHT"][0])


LIMITED = "<Layer><Name>roads</Name><Title>Roads</Title></Layer>"


@pytest.mark.parametrize("delivery", ["browser", "server"])
def test_tiles_are_512_px_and_the_request_says_so(delivery: Delivery) -> None:
    # One value makes the template's WIDTH and HEIGHT and the size the map's
    # source draws each image at: were they to differ, the map would draw the
    # service's images at another scale than they were drawn at.
    d = parse_wms(ADDR, wms_doc(LIMITED))
    assert (d.max_width, d.max_height) == (None, None)
    request = built(d, "roads", delivery=delivery, connection_host="geo.example.org")
    assert request.tile_size == wms.TILE_SIZE == 512
    assert sized(request.template) == (512, 512)


@pytest.mark.parametrize(
    ("service", "largest", "size"),
    [
        # Below 512 either way: 256 px images, which the service draws.
        ("<MaxWidth>256</MaxWidth><MaxHeight>4096</MaxHeight>", (256, 4096), 256),
        ("<MaxWidth>4096</MaxWidth><MaxHeight>500</MaxHeight>", (4096, 500), 256),
        ("<MaxWidth>511</MaxWidth>", (511, None), 256),
        ("<MaxHeight>100</MaxHeight>", (None, 100), 256),
        # 512 and above, or nothing usable: 512 px.
        ("<MaxWidth>512</MaxWidth><MaxHeight>512</MaxHeight>", (512, 512), 512),
        ("<MaxWidth> 2048 </MaxWidth>", (2048, None), 512),
        ("<MaxWidth>0</MaxWidth><MaxHeight>-1</MaxHeight>", (None, None), 512),
        ("<MaxWidth>wide</MaxWidth><MaxHeight>4e2</MaxHeight>", (None, None), 512),
        ("<MaxWidth>" + "9" * 5000 + "</MaxWidth>", (None, None), 512),
    ],
)
def test_a_service_drawing_smaller_images_gets_256_px_tiles(
    service: str, largest: tuple[int | None, int | None], size: int
) -> None:
    d = parse_wms(ADDR, wms_doc(LIMITED, service=f"<Title>Test</Title>{service}"))
    assert (d.max_width, d.max_height) == largest
    deliveries: tuple[Delivery, ...] = ("browser", "server")
    for delivery in deliveries:
        request = built(
            d, "roads", delivery=delivery, connection_host="geo.example.org"
        )
        assert request.tile_size == size
        assert sized(request.template) == (size, size)
    # The browser's form of the description carries the same request.
    (layer,) = for_browser(
        d,
        delivery="browser",
        address=ADDR,
        secrets=[],
        key_param=None,
        legend_path=None,
    ).layers
    assert layer.browser is not None
    assert layer.browser.tile_size == size
    assert sized(layer.browser.template) == (size, size)


def test_wms_1_1_1_names_no_largest_image() -> None:
    d = parse_wms(
        ADDR,
        capabilities(
            "<Layer><Title>Root</Title><SRS>EPSG:3857</SRS>"
            "<Layer><Name>roads</Name><Title>Roads</Title></Layer></Layer>",
            version="1.1.1",
        ),
    )
    assert (d.max_width, d.max_height) == (None, None)
    request = built(d, "roads")
    assert request.tile_size == 512
    assert sized(request.template) == (512, 512)


def test_the_largest_image_survives_storage() -> None:
    # A stored description keeps the limits, so a server delivered layer's
    # tiles stay 256 px after the description is read back.
    d = parse_wms(
        ADDR, wms_doc(LIMITED, service="<Title>T</Title><MaxWidth>256</MaxWidth>")
    )
    back = ServiceDescription.model_validate(d.model_dump(mode="json"))
    assert back.max_width == 256
    assert built(back, "roads").tile_size == 256
    # One read before the limits were kept has none, and gets 512 px.
    old = ServiceDescription.model_validate(
        {k: v for k, v in d.model_dump(mode="json").items() if k != "max_width"}
    )
    assert built(old, "roads").tile_size == 512


def test_keeps_map_param() -> None:
    d2 = parse_wms(
        "https://maps.example.org/ows?map=/srv/city.map&SERVICE=WMS&REQUEST=GetCapabilities"
    )
    r = ADAPTER.map_request(
        d2, WmsResource(layers=["nw_dop_rgb"]), delivery="browser", connection_host=None
    )
    assert r is not None
    q = parse_qs(urlsplit(r.template.replace("{bbox-epsg-3857}", "0,0,1,1")).query)
    assert q["map"] == ["/srv/city.map"]
    assert "SERVICE" not in q
    assert q["service"] == ["WMS"]
    # MapServer needs its map file for the legend too.
    (legend,) = built(d2, "nw_dop_cir").legend_urls
    assert urlsplit(legend).path == "/ows"
    assert {
        k: v for k, v in query(legend).items() if k in ("map", "REQUEST", "layer")
    } == {
        "map": ["/srv/city.map"],
        "REQUEST": ["GetLegendGraphic"],
        "layer": ["nw_dop_cir"],
    }


def test_legend_fallback_keeps_server_params() -> None:
    address = (
        "https://maps.example.org/cgi-bin/mapserv?map=/srv/city.map"
        "&SERVICE=WMS&REQUEST=GetCapabilities"
    )
    d = parse_wms(
        address,
        wms_doc(
            "<Layer><Name>roads</Name><Title>Roads</Title>"
            "<Style><Name>default</Name><LegendURL><Format>image/png</Format>"
            '<OnlineResource xlink:href="https://legend.example.com/roads.png"/>'
            "</LegendURL></Style></Layer>"
            "<Layer><Name>rail</Name><Title>Rail</Title></Layer>"
        ),
    )
    base = "https://maps.example.org/cgi-bin/mapserv?map=%2Fsrv%2Fcity.map"
    assert d.get_map_base == base
    server = built(
        d, "roads", "rail", delivery="server", connection_host="maps.example.org"
    )
    assert server.legend_urls == [
        legend_graphic(base, "roads", "default"),
        legend_graphic(base, "rail", "default"),
    ]
    assert built(d, "roads", "rail").legend_urls == [
        "https://legend.example.com/roads.png",
        legend_graphic(base, "rail", "default"),
    ]


def test_vanished_layer_not_offered() -> None:
    d = parse_wms()
    for names in (["gone"], ["nw_dop_rgb", "gone"], ["nw_dop_nir"]):
        assert (
            ADAPTER.map_request(
                d, WmsResource(layers=names), delivery="browser", connection_host=None
            )
            is None
        ), names
    other = WmtsResource(layer="nw_dop_rgb")
    assert map_request(d, other) is None


def test_backfilled_resource_resolves() -> None:
    # A resource backfilled from a layer: only what the old template carried.
    r = map_request(parse_wms(), WmsResource(layers=["nw_dop_rgb"]))
    assert r is not None
    q = query(r.template)
    assert (q["STYLES"], q["FORMAT"], q["VERSION"]) == (
        ["default"],
        ["image/png"],
        ["1.3.0"],
    )
    assert r.legend_urls == ["https://geo.example.org/legend/dop.png"]


def test_stored_choices_are_kept() -> None:
    d = parse_wms()
    stored = WmsResource(
        layers=["nw_dop_rgb", "nw_dop_cir"],
        styles=["", "infrared"],
        format="image/jpeg",
        version="1.1.1",
    )
    r = map_request(d, stored)
    assert r is not None
    q = query(r.template)
    # "" is the server's default style, a choice of its own; it is not filled.
    assert (q["STYLES"], q["FORMAT"], q["VERSION"], q["SRS"], q["CRS"]) == (
        [",infrared"],
        ["image/jpeg"],
        ["1.1.1"],
        ["EPSG:3857"],
        ["EPSG:3857"],
    )
    assert r.legend_urls == [
        legend_graphic(
            "https://geo.example.org/geobasis/wms_nw_dop",
            "nw_dop_rgb",
            "default",
            "1.1.1",
        ),
        legend_graphic(
            "https://geo.example.org/geobasis/wms_nw_dop",
            "nw_dop_cir",
            "infrared",
            "1.1.1",
        ),
    ]


def test_default_resource() -> None:
    d = parse_wms()
    assert ADAPTER.default_resource(d, ["nw_dop_rgb", "nw_dop_cir", "gone"]) == (
        WmsResource(
            layers=["nw_dop_rgb", "nw_dop_cir", "gone"],
            styles=["default", "", ""],
            version="1.3.0",
            format="image/png",
            crs="EPSG:3857",
        )
    )


# Delivery and hosts


def test_foreign_legend_server_delivery() -> None:
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Name>roads</Name><Title>Roads</Title>"
            "<Style><Name>default</Name><Title>Default</Title><LegendURL>"
            "<Format>image/png</Format>"
            '<OnlineResource xlink:href="https://legend.example.com/roads.png"/>'
            "</LegendURL></Style></Layer>"
        ),
    )
    server = built(d, "roads", delivery="server", connection_host="geo.example.org")
    assert server.legend_urls == [legend_graphic(ADDR, "roads", "default")]
    assert urlsplit(server.template).hostname == "geo.example.org"
    browser = built(d, "roads")
    assert browser.legend_urls == ["https://legend.example.com/roads.png"]
    assert browser.template == server.template


def test_server_delivery_on_the_connection_host() -> None:
    d = parse_wms()
    server = built(
        d, "nw_dop_rgb", delivery="server", connection_host="geo.example.org"
    )
    assert server == built(d, "nw_dop_rgb")
    # Nothing can be checked without the connection's host: refused.
    assert map_request(d, names=["nw_dop_rgb"], delivery="server") is None
    assert (
        map_request(
            d,
            names=["nw_dop_rgb"],
            delivery="server",
            connection_host="other.example.org",
        )
        is None
    )


def test_static_xml_capabilities_uses_dcp_getmap() -> None:
    address = "https://geo.example.org/caps/wms.xml"
    layer = "<Layer><Name>a</Name><Title>A</Title></Layer>"
    d = parse_wms(address, wms_doc(layer, get_map="https://geo.example.org/ows?map=x"))
    assert d.get_map_base == "https://geo.example.org/ows?map=x"
    template = built(d, "a").template
    assert template.startswith(
        "https://geo.example.org/ows?map=x&bbox={bbox-epsg-3857}&service=WMS&"
    )
    assert built(
        d, "a", delivery="server", connection_host="geo.example.org"
    ).template == (template)

    elsewhere = parse_wms(
        address, wms_doc(layer, get_map="https://maps.example.com/ows?map=x")
    )
    assert built(elsewhere, "a").template.startswith(
        "https://maps.example.com/ows?map=x&bbox="
    )
    assert (
        map_request(
            elsewhere, names=["a"], delivery="server", connection_host="geo.example.org"
        )
        is None
    )


def test_static_xml_without_usable_getmap() -> None:
    address = "https://geo.example.org/caps/wms.xml"
    layer = "<Layer><Name>a</Name><Title>A</Title></Layer>"
    for href in (
        "/ows?",
        "ftp://geo.example.org/ows",
        "https://geo.example.org:port/ows",
    ):
        d = parse_wms(address, wms_doc(layer, get_map=href))
        assert d.get_map_base is None, href
        assert d.layer("a") is not None
        assert map_request(d, names=["a"]) is None, href


def test_static_xml_first_usable_getmap_wins() -> None:
    # Every GetMap Get address is read in document order and the first
    # usable one wins, as WMTS reads GetTile and WFS reads GetFeature.
    address = "https://geo.example.org/caps/wms.xml"
    layer = "<Layer><Name>a</Name><Title>A</Title></Layer>"

    def dcp(href: str) -> bytes:
        return (
            f'<DCPType><HTTP><Get><OnlineResource xlink:href="{href}"/>'
            "</Get></HTTP></DCPType>"
        ).encode()

    body = wms_doc(layer, get_map="/ows?").replace(
        dcp("/ows?"),
        dcp("/ows?")
        + dcp("ftp://geo.example.org/ows")
        + dcp("https://maps.example.com/ows?map=x")
        # Usable too, but after the first usable one.
        + dcp("https://later.example.org/ows"),
    )
    assert body.count(b"<DCPType>") == 4
    d = parse_wms(address, body)
    assert d.get_map_base == "https://maps.example.com/ows?map=x"
    a = d.layer("a")
    assert a is not None and a.refusal is None
    assert built(d, "a").template.startswith("https://maps.example.com/ows?map=x&")


def test_unusable_get_map_base_refuses_every_layer() -> None:
    # Without an address GetMap requests can be built on, no layer can be
    # drawn: every layer is refused "no_tiles", a layer outside Web Mercator
    # too (the whole service has nothing to request), instead of being listed
    # as if it could be drawn.
    root = (
        "<Layer><Title>Root</Title><CRS>EPSG:25832</CRS>"
        "<Layer><Name>a</Name><CRS>EPSG:3857</CRS></Layer>"
        "<Layer><Name>utm</Name></Layer></Layer>"
    )
    static = "https://geo.example.org/caps/wms.xml"
    start = "https://geo.example.org/wms?map="
    over_cap = start + "x" * (URL_MAX_CHARS - len(start) + 1)
    # Short as written, but each "/" is encoded as "%2F" again.
    expanding = start + "/" * 1_500
    no_get_map = capabilities(root).replace(
        b'<DCPType><HTTP><Get><OnlineResource xlink:href="https://geo.example.org/wms?"/>'
        b"</Get></HTTP></DCPType>",
        b"",
    )
    assert b"OnlineResource" not in no_get_map
    cases = [
        (static, no_get_map),
        *(
            (static, capabilities(root, get_map=href))
            for href in (
                "",
                "/ows?",
                "ftp://geo.example.org/ows",
                "https://geo.example.org:port/ows",
                over_cap,
                expanding,
            )
        ),
        (over_cap, capabilities(root)),
        (expanding, capabilities(root)),
    ]
    no_tiles = Refusal(reason="no_tiles")
    for address, body in cases:
        d = parse_wms(address, body)
        assert d.get_map_base is None
        refusals = [(layer.name, layer.refusal) for layer in d.layers]
        assert refusals == [("a", no_tiles), ("utm", no_tiles)], body[-400:]
        assert map_request(d, names=["a"]) is None
    # With a usable one, the layers are refused as before.
    usable = parse_wms(
        static, capabilities(root, get_map="https://geo.example.org/ows?")
    )
    assert [layer.refusal for layer in usable.layers] == [
        None,
        Refusal(reason="projection", crs=["EPSG:25832"]),
    ]


def test_address_not_xml_ignores_dcp_getmap() -> None:
    # The fixture's GetMap names geo.example.org; the address wins.
    d = parse_wms("https://maps.example.org/ows?SERVICE=WMS&REQUEST=GetCapabilities")
    assert d.get_map_base == "https://maps.example.org/ows"


# Encoding


def test_format_plus_encoded() -> None:
    d = parse_wms()
    for fmt, encoded in (
        ("image/svg+xml", "image/svg%2Bxml"),
        ("image/png; mode=8bit", "image/png%3B%20mode%3D8bit"),
    ):
        r = map_request(d, WmsResource(layers=["nw_dop_rgb"], format=fmt))
        assert r is not None
        assert f"&FORMAT={encoded}&" in r.template
        assert query(r.template)["FORMAT"] == [fmt]


def test_names_percent_encoded() -> None:
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Name>ws:roads &amp; rails+</Name><Title>R</Title>"
            "<Style><Name>dark blue</Name></Style></Layer>"
        ),
    )
    r = built(d, "ws:roads & rails+")
    assert "&layers=ws:roads%20%26%20rails%2B&" in r.template
    assert "&STYLES=dark%20blue&" in r.template
    q = query(r.template)
    assert (q["layers"], q["STYLES"]) == (["ws:roads & rails+"], ["dark blue"])
    assert r.legend_urls == [
        legend_graphic(ADDR, "ws:roads%20%26%20rails%2B", "dark%20blue")
    ]


# Styles and legends


def test_styles_with_legends_ported_from_style() -> None:
    # The web's "service styles" block.
    d = parse_wms(
        "https://geo.example.org/service?SERVICE=WMS&REQUEST=GetCapabilities",
        capabilities(
            "<Layer><Title>Root</Title><CRS>EPSG:3857</CRS>"
            "<Layer><Name>aerial</Name><Title>Aerial photo</Title>"
            "<Style><Name>default</Name><Title>Colors</Title><LegendURL>"
            "<Format>image/png</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/legend-default.png"/>'
            "</LegendURL></Style>"
            "<Style><Name>grey</Name><Title>Grey</Title><LegendURL>"
            "<Format>image/png</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/legend-grey.png"/>'
            "</LegendURL></Style>"
            "</Layer></Layer>",
            service="<Title>Aerial</Title>",
        ),
    )
    aerial = d.layer("aerial")
    assert aerial is not None
    assert aerial.styles == [
        LayerStyle(
            name="default",
            title="Colors",
            legend_url="https://geo.example.org/legend-default.png",
        ),
        LayerStyle(
            name="grey",
            title="Grey",
            legend_url="https://geo.example.org/legend-grey.png",
        ),
    ]
    grey = map_request(d, WmsResource(layers=["aerial"], styles=["grey"]))
    assert grey is not None
    assert query(grey.template)["STYLES"] == ["grey"]
    assert grey.legend_urls == ["https://geo.example.org/legend-grey.png"]


def test_legend_url_only_images() -> None:
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Name>a</Name><Title>A</Title><Style><Name>s1</Name>"
            "<LegendURL><Format>text/html</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/a.html"/></LegendURL>'
            "<LegendURL><Format>image/png</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/a.png"/></LegendURL>'
            "</Style></Layer>"
            "<Layer><Name>b</Name><Title>B</Title><Style><Name>s2</Name>"
            "<LegendURL><Format>text/html</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/b.html"/></LegendURL>'
            "</Style></Layer>"
        ),
    )
    a, b = d.layer("a"), d.layer("b")
    assert a is not None and b is not None
    assert a.styles == [
        LayerStyle(name="s1", title="s1", legend_url="https://geo.example.org/a.png")
    ]
    assert b.styles == [LayerStyle(name="s2", title="s2")]
    assert built(d, "b").legend_urls == [legend_graphic(ADDR, "b", "s2")]


def test_legend_url_only_absolute_http() -> None:
    # A relative legend would load from GOAT's own origin, a scheme-relative
    # one names no scheme, javascript: and data: are no addresses to load:
    # each is dropped when reading, for both deliveries.
    def styled(*hrefs: str) -> ServiceDescription:
        legends = "".join(
            "<LegendURL><Format>image/png</Format>"
            f'<OnlineResource xlink:href="{href}"/></LegendURL>'
            for href in hrefs
        )
        return parse_wms(
            ADDR,
            wms_doc(
                f"<Layer><Name>a</Name><Title>A</Title><Style><Name>s</Name>{legends}"
                "</Style></Layer>"
            ),
        )

    deliveries: list[tuple[Delivery, str | None]] = [
        ("browser", None),
        ("server", "geo.example.org"),
    ]
    for href in (
        "/legend.png",
        "legend.png",
        "//geo.example.org/legend.png",
        "javascript:alert(1)",
        "data:image/png;base64,iVBORw0KGgo=",
        "ftp://geo.example.org/legend.png",
        "file:///srv/legend.png",
        "https:///legend.png",
        "https://geo.example.org:port/legend.png",
    ):
        d = styled(href)
        a = d.layer("a")
        assert a is not None and a.styles == [LayerStyle(name="s", title="s")], href
        for delivery, host in deliveries:
            request = built(d, "a", delivery=delivery, connection_host=host)
            assert request.legend_urls == [legend_graphic(ADDR, "a", "s")], href
    # The next image legend with an address is taken instead.
    a = styled("javascript:alert(1)", "https://geo.example.org/a.png").layer("a")
    assert a is not None and a.styles[0].legend_url == "https://geo.example.org/a.png"


def test_group_legend_inherited_with_layer_rewritten() -> None:
    graphic = (
        "https://geo.example.org/wms?map=%2Fsrv%2Froads.map&amp;SERVICE=WMS"
        "&amp;REQUEST=GetLegendGraphic&amp;LAYER=roads&amp;FORMAT=image/png&amp;STYLE=default"
    )
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Name>roads</Name><Title>Roads</Title>"
            f'<Style><Name>default</Name><LegendURL><Format>image/png</Format><OnlineResource xlink:href="{graphic}"/></LegendURL></Style>'
            "<Style><Name>plain</Name><LegendURL><Format>image/png</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/legend/roads.png"/></LegendURL></Style>'
            "<Layer><Name>roads_major</Name><Title>Major roads</Title></Layer>"
            "</Layer>"
            "<Layer><Title>Rail</Title>"
            '<Style><Name>default</Name><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/wms?request=getlegendgraphic&amp;layer=rail"/></LegendURL></Style>'
            "<Layer><Name>tram</Name><Title>Tram</Title></Layer>"
            "</Layer>"
            # A LAYER without a value gets one.
            "<Layer><Title>Bus</Title>"
            '<Style><Name>default</Name><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/wms?REQUEST=GetLegendGraphic&amp;LAYER&amp;x=1#top"/></LegendURL></Style>'
            "<Layer><Name>bus</Name><Title>Bus</Title></Layer>"
            "</Layer>"
        ),
    )
    roads, major, tram = d.layer("roads"), d.layer("roads_major"), d.layer("tram")
    assert roads is not None and major is not None and tram is not None
    bus = d.layer("bus")
    assert bus is not None and bus.styles[0].legend_url == (
        "https://geo.example.org/wms?REQUEST=GetLegendGraphic&LAYER=bus&x=1#top"
    )
    own = roads.styles[0].legend_url
    assert own is not None and "&LAYER=roads&" in own
    assert major.styles == [
        LayerStyle(
            name="default",
            title="default",
            legend_url=(
                "https://geo.example.org/wms?map=%2Fsrv%2Froads.map&SERVICE=WMS"
                "&REQUEST=GetLegendGraphic&LAYER=roads_major&FORMAT=image/png&STYLE=default"
            ),
        ),
        # A legend that is no GetLegendGraphic request is inherited as it is.
        LayerStyle(
            name="plain",
            title="plain",
            legend_url="https://geo.example.org/legend/roads.png",
        ),
    ]
    assert built(d, "roads_major").legend_urls == [major.styles[0].legend_url]
    assert tram.styles[0].legend_url == (
        "https://geo.example.org/wms?request=getlegendgraphic&layer=tram"
    )


def group_legend(legend: str, child: str) -> bytes:
    """A document whose group style has this legend, above one named layer."""
    return wms_doc(
        "<Layer><Title>G</Title><Style><Name>s</Name><LegendURL>"
        "<Format>image/png</Format>"
        f'<OnlineResource xlink:href="{legend.replace("&", "&amp;")}"/>'
        f"</LegendURL></Style><Layer><Name>{child}</Name></Layer></Layer>"
    )


def test_inherited_legend_without_one_layer_kept() -> None:
    # Which of several LAYER parameters names the group cannot be told, and
    # rewriting each would copy the layer's name once per parameter: such a
    # legend, like one without LAYER, is inherited as it is.
    graphic = "https://geo.example.org/wms?request=GetLegendGraphic"
    name = "n" * NAME_MAX_CHARS
    for legend in (
        graphic + "&layer=x" * 500,
        graphic + "&LAYER=a&layer=b",
        graphic + "&style=s",
    ):
        layer, seconds = timed(
            lambda: parse_wms(ADDR, group_legend(legend, name)).layer(name)
        )
        assert seconds < within(0.5)
        assert layer is not None and layer.styles[0].legend_url == legend


def test_inherited_legend_rewrite_capped() -> None:
    # The rewritten legend is measured before it is built: one that would be
    # longer than URL_MAX_CHARS is dropped, and the legend falls back to
    # GetLegendGraphic on the GetMap address.
    start = "https://geo.example.org/wms?request=GetLegendGraphic&layer=g&x="
    name = "n" * NAME_MAX_CHARS
    # "g" becomes the name: the rewritten legend is exactly at the cap.
    at_cap = start + "x" * (URL_MAX_CHARS - len(start) - len(name) + 1)
    d = parse_wms(ADDR, group_legend(at_cap, name))
    legend = d.layers[0].styles[0].legend_url
    assert legend == at_cap.replace("&layer=g&", f"&layer={name}&")
    assert len(legend) == URL_MAX_CHARS
    d = parse_wms(ADDR, group_legend(at_cap + "x", name))
    assert d.layers[0].styles == [LayerStyle(name="s", title="s")]
    assert built(d, name).legend_urls == [legend_graphic(ADDR, name, "s")]


def test_inherited_legends_scanned_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # STYLES_MAX group legends at the URL cap, each a long query, inherited by
    # hundreds of layers: each URL is scanned once per parse, not once per
    # layer, whether its rewrite is dropped (uncharged) or fits.
    scanned: list[str] = []
    real = wms._layer_segment

    def counting(url: str) -> tuple[int, int] | None:
        scanned.append(url)
        return real(url)

    monkeypatch.setattr(wms, "_layer_segment", counting)
    head = "https://geo.example.org/wms?request=GetLegendGraphic&layer=g"

    def legend(n: int, length: int) -> str:
        # A distinct URL per style, exactly this long.
        url = f"{head}&n={n:02d}" + "&a" * ((length - len(head) - 5) // 2)
        return url + "x" * (length - len(url))

    def document(length: int) -> bytes:
        styles = "".join(
            f"<Style><Name>s{n}</Name>"
            f"{legend_element(legend(n, length).replace('&', '&amp;'))}</Style>"
            for n in range(STYLES_MAX)
        )
        children = "".join(
            f"<Layer><Name>{n % 100:02d}</Name></Layer>" for n in range(400)
        )
        return wms_doc(f"<Layer><Title>G</Title>{styles}{children}</Layer>")

    # Two-character names: each rewrite lands one over the cap and is dropped.
    d, seconds = timed(lambda: parse_wms(ADDR, document(URL_MAX_CHARS)))
    assert seconds < within(0.5)
    assert len(scanned) == STYLES_MAX
    assert all(style.legend_url is None for layer in d.layers for style in layer.styles)
    # The style without its legend is built once and shared.
    assert d.layers[0].styles[0] is d.layers[-1].styles[0]
    # Rewrites that fit are charged in full, so the budget refuses.
    scanned.clear()
    started = time.perf_counter()
    with pytest.raises(DocumentRefused, match="too_large"):
        parse_wms(ADDR, document(URL_MAX_CHARS - 2))
    assert time.perf_counter() - started < within(0.5)
    assert len(scanned) == STYLES_MAX


@pytest.mark.parametrize("segments", [20_000, 40_000])
def test_legend_rewrite_amplification(segments: int) -> None:
    # A group legend with many LAYER parameters above a layer with a long
    # name. The legend is longer than URL_MAX_CHARS and dropped as it is
    # read, and a name longer than NAME_MAX_CHARS skips its layer, so the
    # document lists none.
    legend = (
        "https://geo.example.org/wms?request=GetLegendGraphic" + "&layer=x" * segments
    )
    started = time.perf_counter()
    with pytest.raises(ServiceRefused, match="empty"):
        parse_wms(ADDR, group_legend(legend, "n" * segments))
    assert time.perf_counter() - started < within(0.5)
    # With the longest name a layer may have, it is listed without the legend.
    d, seconds = timed(
        lambda: parse_wms(ADDR, group_legend(legend, "n" * NAME_MAX_CHARS))
    )
    assert d.layers[0].styles == [LayerStyle(name="s", title="s")]
    assert json_size(d) < 5_000
    assert seconds < within(0.5)


def test_own_styles_before_inherited() -> None:
    # As the web (OpenLayers) lists them: the layer's own styles first, so a
    # new layer starts in its own first style, not its group's.
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Title>G</Title><Style><Name>shared</Name></Style>"
            "<Style><Name>group</Name></Style>"
            "<Layer><Name>a</Name><Title>A</Title><Style><Name>own</Name></Style>"
            "</Layer></Layer>"
        ),
    )
    a = d.layer("a")
    assert a is not None and [style.name for style in a.styles] == [
        "own",
        "shared",
        "group",
    ]
    resource = ADAPTER.default_resource(d, ["a"])
    assert isinstance(resource, WmsResource) and resource.styles == ["own"]


def test_own_styles_first_of_each_name() -> None:
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Name>a</Name><Title>A</Title>"
            "<Style><Name>s</Name><Title>First</Title></Style>"
            "<Style><Name>t</Name></Style>"
            "<Style><Name>s</Name><Title>Second</Title></Style></Layer>"
        ),
    )
    a = d.layer("a")
    assert a is not None and a.styles == [
        LayerStyle(name="s", title="First"),
        LayerStyle(name="t", title="t"),
    ]


def test_child_style_same_name_replaces() -> None:
    d = parse_wms(
        ADDR,
        wms_doc(
            "<Layer><Name>roads</Name><Title>Roads</Title>"
            "<Style><Name>default</Name><Title>Group default</Title><LegendURL><Format>image/png</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/legend/roads.png"/></LegendURL></Style>'
            "<Style><Name>dark</Name><Title>Dark</Title></Style>"
            "<Layer><Name>roads_major</Name><Title>Major roads</Title>"
            "<Style><Name>default</Name><Title>Major default</Title><LegendURL><Format>image/png</Format>"
            '<OnlineResource xlink:href="https://geo.example.org/legend/major.png"/></LegendURL></Style>'
            "<Style><Name>grey</Name><Title>Grey</Title></Style>"
            "</Layer></Layer>"
        ),
    )
    major = d.layer("roads_major")
    assert major is not None
    # The layer's own styles, then the group's it does not declare.
    assert major.styles == [
        LayerStyle(
            name="default",
            title="Major default",
            legend_url="https://geo.example.org/legend/major.png",
        ),
        LayerStyle(name="grey", title="Grey"),
        LayerStyle(name="dark", title="Dark"),
    ]


# Versions


def test_wms_111_with_doctype() -> None:
    body = fixture("wms-1.1.1.xml")
    # An external DOCTYPE with MapServer's internal subset, as servers send it.
    assert b'<!DOCTYPE WMT_MS_Capabilities SYSTEM "' in body
    assert b"[\n <!ELEMENT VendorSpecificCapabilities EMPTY>\n ]>" in body
    old, new = parse_wms(body=body), parse_wms()
    assert old.version == "1.1.1"
    assert (old.title, old.provider, old.get_map_base) == (
        new.title,
        new.provider,
        new.get_map_base,
    )
    assert old.layers == new.layers
    assert query(built(old, "nw_dop_rgb").template)["VERSION"] == ["1.1.1"]


def test_wms_version_table() -> None:
    assert WMS_VERSIONS == {
        "1.3.0": WmsVersion(
            root="WMS_Capabilities", crs="CRS", bbox="EX_GeographicBoundingBox"
        ),
        "1.1.1": WmsVersion(
            root="WMT_MS_Capabilities", crs="SRS", bbox="LatLonBoundingBox"
        ),
    }
    # Servers mix them: each version's elements are read in any document.
    mixed = capabilities(
        "<Layer><Title>Root</Title><SRS>EPSG:25832 EPSG:3857</SRS>"
        '<LatLonBoundingBox minx="6" miny="50" maxx="7" maxy="51"/>'
        "<Layer><Name>a</Name><Title>A</Title></Layer></Layer>"
    )
    a = parse_wms(ADDR, mixed).layer("a")
    assert a is not None
    assert (a.crs, a.bbox, a.refusal) == (
        ["EPSG:25832", "EPSG:3857"],
        (6.0, 50.0, 7.0, 51.0),
        None,
    )
    old = capabilities(
        "<Layer><Title>Root</Title><CRS>EPSG:25832</CRS>"
        "<EX_GeographicBoundingBox><westBoundLongitude>6</westBoundLongitude>"
        "<eastBoundLongitude>7</eastBoundLongitude><southBoundLatitude>50</southBoundLatitude>"
        "<northBoundLatitude>51</northBoundLatitude></EX_GeographicBoundingBox>"
        "<Layer><Name>a</Name><Title>A</Title></Layer></Layer>",
        version="1.1.1",
    )
    a = parse_wms(ADDR, old).layer("a")
    assert a is not None
    assert (a.crs, a.bbox) == (["EPSG:25832"], (6.0, 50.0, 7.0, 51.0))


def test_bbox_comma_decimal() -> None:
    old = capabilities(
        "<Layer><Title>Root</Title><SRS>EPSG:3857</SRS>"
        '<LatLonBoundingBox minx="5,8" miny="50,3" maxx="9,5" maxy="52,6"/>'
        "<Layer><Name>a</Name><Title>A</Title></Layer>"
        # Unreadable: the parent's box is inherited instead.
        '<Layer><Name>b</Name><Title>B</Title><LatLonBoundingBox minx="x" miny="1" maxx="2" maxy="3"/></Layer>'
        '<Layer><Name>c</Name><Title>C</Title><LatLonBoundingBox minx="nan" miny="1" maxx="2" maxy="3"/></Layer>'
        "</Layer>",
        version="1.1.1",
    )
    d = parse_wms(ADDR, old)
    assert [layer.bbox for layer in d.layers] == [(5.8, 50.3, 9.5, 52.6)] * 3
    new = wms_doc(
        "<Layer><Name>a</Name><Title>A</Title><EX_GeographicBoundingBox>"
        "<westBoundLongitude>5,8</westBoundLongitude><eastBoundLongitude>9,5</eastBoundLongitude>"
        "<southBoundLatitude>50,3</southBoundLatitude><northBoundLatitude>52,6</northBoundLatitude>"
        "</EX_GeographicBoundingBox></Layer>"
    )
    a = parse_wms(ADDR, new).layer("a")
    assert a is not None and a.bbox == (5.8, 50.3, 9.5, 52.6)


# Refusals


def test_html_unrecognised() -> None:
    caps_url = capabilities_request_url(ADDR, "wms")
    for body in (b"<html/>", b"not xml", fixture("wfs-2.0.0.xml")):
        with pytest.raises(ServiceRefused, match="unrecognised"):
            ADAPTER.parse(
                ADDR, {caps_url: FetchedDocument(url=caps_url, status=200, body=body)}
            )


def test_no_named_layer_is_empty() -> None:
    body = wms_doc("<Layer><Title>Only a group</Title></Layer>")
    with pytest.raises(ServiceRefused, match="empty"):
        parse_wms(ADDR, body)


def test_title_falls_back_to_host() -> None:
    d = parse_wms(ADDR, wms_doc("<Layer><Name>a</Name></Layer>", service=""))
    assert (d.title, d.provider) == ("geo.example.org", None)
    a = d.layer("a")
    assert a is not None and (a.title, a.abstract) == ("a", None)


def test_deep_tree_is_read() -> None:
    # Deeper than Python's recursion limit: the tree is walked without recursion.
    depth = 1500
    body = wms_doc(
        "<Layer><Title>g</Title>" * depth
        + "<Layer><Name>deep</Name><Title>Deep</Title></Layer>"
        + "</Layer>" * depth
    )
    deep = parse_wms(ADDR, body).layer("deep")
    assert deep is not None
    # The group title is cut to NAME_MAX_CHARS like any title.
    assert deep.group_title == " › ".join(["g"] * depth)[:NAME_MAX_CHARS]
    assert deep.group_id == "root" + "/g" * depth
    assert deep.crs == ["EPSG:3857"]


def test_crs_list_capped_and_drawable() -> None:
    # A root listing every code the server knows (GeoServer's default) leaves
    # each layer CRS_LIST_MAX codes, Web Mercator always among them.
    codes = [f"EPSG:{code}" for code in range(10_000, 13_000)]
    codes += ["EPSG:3857"] + [f"EPSG:{code}" for code in range(13_000, 15_999)]
    crs = "".join(f"<CRS>{code}</CRS>" for code in codes)
    layers = "".join(
        f"<Layer><Name>l{index}</Name><Title>L{index}</Title><CRS>EPSG:25832</CRS></Layer>"
        for index in range(300)
    )
    d = parse_wms(ADDR, capabilities(f"<Layer><Title>R</Title>{crs}{layers}</Layer>"))
    assert len(codes) == 6000 and len(d.layers) == 300
    for layer in d.layers:
        assert layer.refusal is None
        assert layer.crs == codes[:31] + ["EPSG:3857"]
    assert map_request(d, names=["l0", "l299"]) is not None
    assert len(d.model_dump_json()) < 450_000


def test_refusal_crs_capped() -> None:
    codes = [f"EPSG:{code}" for code in range(10_000, 10_040)]
    crs = "".join(f"<CRS>{code}</CRS>" for code in codes)
    d = parse_wms(
        ADDR,
        capabilities(
            f"<Layer><Title>R</Title>{crs}"
            "<Layer><Name>a</Name></Layer>"
            # Web Mercator further down the chain, past the first codes.
            "<Layer><Title>G</Title><CRS>EPSG:900913 EPSG:3857</CRS>"
            "<Layer><Name>b</Name></Layer></Layer>"
            "</Layer>"
        ),
    )
    a, b = d.layer("a"), d.layer("b")
    assert a is not None and b is not None
    assert a.crs == codes[:CRS_LIST_MAX]
    assert a.refusal == Refusal(reason="projection", crs=codes[:CRS_LIST_MAX])
    assert b.crs == codes[:30] + ["EPSG:900913", "EPSG:3857"]
    assert b.refusal is None
    # Every spelling of Web Mercator counts, and the cap holds for them too.
    spellings = "".join(f"<CRS>AUTH{index}:3857</CRS>" for index in range(40))
    c = parse_wms(
        ADDR,
        capabilities(
            f"<Layer><Title>R</Title>{spellings}<Layer><Name>c</Name></Layer></Layer>"
        ),
    ).layer("c")
    assert c is not None and c.refusal is None
    assert c.crs == [f"AUTH{index}:3857" for index in range(CRS_LIST_MAX)]


def test_layer_cap() -> None:
    # The root counts, named or not, so a document holds MAX_LAYERS at most.
    named = "<Layer><Name>a</Name></Layer>"
    d = parse_wms(ADDR, wms_doc(named * (MAX_LAYERS - 1)))
    assert len(d.layers) == MAX_LAYERS - 1
    for body in (
        wms_doc(named * MAX_LAYERS),
        wms_doc(named + "<Layer><Title>g</Title></Layer>" * (MAX_LAYERS - 1)),
    ):
        with pytest.raises(DocumentRefused, match="too_large"):
            parse_wms(ADDR, body)


def test_deep_tree_at_the_layer_cap() -> None:
    depth = MAX_LAYERS - 2
    body = wms_doc(
        "<Layer><Title>g</Title>" * depth
        + "<Layer><Name>deep</Name><Title>Deep</Title></Layer>"
        + "</Layer>" * depth
    )
    started = time.perf_counter()
    deep = parse_wms(ADDR, body).layer("deep")
    assert time.perf_counter() - started < within(2)
    assert deep is not None and deep.group_id == "root" + "/g" * depth
    with pytest.raises(DocumentRefused, match="too_large"):
        parse_wms(
            ADDR,
            wms_doc("<Layer><Title>g</Title>" * MAX_LAYERS + "</Layer>" * MAX_LAYERS),
        )


# Limits: what one layer holds is capped field by field as it is read, and
# what all layers hold is charged to a DescriptionBudget as each is built.


def legend_element(href: str) -> str:
    return (
        "<LegendURL><Format>image/png</Format>"
        f'<OnlineResource xlink:href="{href}"/></LegendURL>'
    )


def named_layers(count: int) -> str:
    return "".join(f"<Layer><Name>l{n}</Name></Layer>" for n in range(count))


def test_long_inherited_crs_code_dropped() -> None:
    # A 20,000-character CRS code in the root, inherited by 2,000
    # layers. A code longer than CRS_CODE_MAX_CHARS is dropped as it is read.
    code = f"<CRS>EPSG:3857</CRS><CRS>X:{'1' * 20_000}</CRS>"
    body = capabilities(f"<Layer><Title>R</Title>{code}{named_layers(2_000)}</Layer>")
    d, seconds = timed(lambda: parse_wms(ADDR, body))
    assert len(d.layers) == 2_000
    assert all(layer.crs == ["EPSG:3857"] for layer in d.layers)
    assert json_size(d) < 1_500_000
    assert seconds < within(1)


def test_long_group_title_cut() -> None:
    # A 20,000-character group title over 2,000 layers. Each
    # layer holds it cut to NAME_MAX_CHARS, in its group title and group id.
    body = wms_doc(f"<Layer><Title>{'g' * 20_000}</Title>{named_layers(2_000)}</Layer>")
    d, seconds = timed(lambda: parse_wms(ADDR, body))
    assert all(layer.group_title == "g" * NAME_MAX_CHARS for layer in d.layers)
    assert all(layer.group_id == "root/" + "g" * NAME_MAX_CHARS for layer in d.layers)
    assert json_size(d) < 2_000 * (2 * NAME_MAX_CHARS + 600)
    assert seconds < within(1)


def test_deep_chain_of_long_names_refused() -> None:
    # A layer's group id holds the name of every layer above it: a chain of
    # long names adds up past the budget long before the layer cap.
    name = "n" * NAME_MAX_CHARS
    body = wms_doc(f"<Layer><Name>{name}</Name>" * 1_000 + "</Layer>" * 1_000)
    started = time.perf_counter()
    with pytest.raises(DocumentRefused, match="too_large"):
        parse_wms(ADDR, body)
    assert time.perf_counter() - started < within(1)


@pytest.mark.parametrize(
    ("styles", "layers", "distinct"), [(1_000, 7_000, True), (2_000, 5_000, False)]
)
def test_styles_amplification(styles: int, layers: int, distinct: bool) -> None:
    # Many styles in the root, inherited by thousands of layers. A layer
    # keeps STYLES_MAX, the first of each name, and each entry is charged
    # ENTRY_COST besides its text: that many distinct styles in 7,000 layers
    # add up past the budget, as they would past DESCRIPTION_MAX_BYTES once
    # built, while one repeated name stays one style per layer.
    root_styles = "".join(
        f"<Style><Name>{index if distinct else 'a'}</Name></Style>"
        for index in range(styles)
    )
    body = wms_doc(f"{root_styles}{named_layers(layers)}")
    started = time.perf_counter()
    if distinct:
        with pytest.raises(DocumentRefused, match="too_large"):
            parse_wms(ADDR, body)
    else:
        d = parse_wms(ADDR, body)
        assert all(
            layer.styles == [LayerStyle(name="a", title="a")] for layer in d.layers
        )
        assert json_size(d) < 4_000_000
    assert time.perf_counter() - started < within(3)


def test_shared_inheritance_trips_the_running_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # STYLES_MAX group styles with a legend just under the cap each, which
    # every layer below holds; or a GetMap address just under the cap, which
    # every layer's template repeats. Each layer is within every cap, only
    # the copies add up: refused while the layers are built, before the
    # finished description is measured.
    legend = "https://geo.example.org/legend.png?x=" + "x" * 3_900
    group_styles = "".join(
        f"<Style><Name>s{n}</Name>{legend_element(legend)}</Style>"
        for n in range(STYLES_MAX)
    )

    def inherited(count: int) -> bytes:
        return wms_doc(
            f"<Layer><Title>G</Title>{group_styles}{named_layers(count)}</Layer>"
        )

    shared_base = "https://geo.example.org/wms?map=" + "x" * 3_700
    few = parse_wms(ADDR, inherited(30))
    assert all(len(layer.styles) == STYLES_MAX for layer in few.layers)
    few = parse_wms(shared_base, wms_doc(named_layers(30)))
    assert few.get_map_base == shared_base
    assert all(layer.refusal is None for layer in few.layers)

    def finished(description: ServiceDescription) -> None:
        raise AssertionError("the finished description was built")

    monkeypatch.setattr(wms, "check_description_size", finished)
    for address, body in (
        (ADDR, inherited(3_000)),
        (shared_base, wms_doc(named_layers(3_000))),
    ):
        started = time.perf_counter()
        with pytest.raises(DocumentRefused, match="too_large"):
            parse_wms(address, body)
        assert time.perf_counter() - started < within(1)


def test_finished_description_size_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list[ServiceDescription] = []
    monkeypatch.setattr(wms, "check_description_size", checked.append)
    assert checked == [parse_wms()]


def test_budget_charged_for_every_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    charged: list[str] = []
    sizes: list[int] = []
    real_charge = limits.DescriptionBudget.charge
    real_size = limits.DescriptionBudget.charge_size

    def charge(
        self: limits.DescriptionBudget, *texts: str | None, entries: int = 1
    ) -> None:
        charged.extend(text for text in texts if text)
        real_charge(self, *texts, entries=entries)

    def charge_size(
        self: limits.DescriptionBudget, chars: int, entries: int = 0
    ) -> None:
        sizes.append(chars)
        real_size(self, chars, entries)

    monkeypatch.setattr(limits.DescriptionBudget, "charge", charge)
    monkeypatch.setattr(limits.DescriptionBudget, "charge_size", charge_size)
    code = "EPSG:999999"
    legend = "https://geo.example.org/legend/shared.png"
    body = capabilities(
        f"<Layer><Title>R</Title><CRS>EPSG:3857</CRS><CRS>{code}</CRS>"
        "<Layer><Title>Shared group</Title><Style><Name>shared-style</Name>"
        f"<Title>Shared title</Title>{legend_element(legend)}</Style>"
        f"{named_layers(20)}</Layer></Layer>"
    )
    d = parse_wms(ADDR, body)
    # What every layer holds is charged once per layer, inherited or not.
    for text in (
        code,
        legend,
        "shared-style",
        "Shared title",
        "Shared group",
        "root/Shared group",
    ):
        assert charged.count(text) == 20, text
    # Each layer's template, worked out before it is built (the browser's
    # form of the description holds one per layer).
    assert sorted(sizes) == sorted(len(built(d, f"l{n}").template) for n in range(20))
    # A projection refusal repeats the layer's CRS codes.
    charged.clear()
    utm = f"<Layer><Title>R</Title><CRS>EPSG:25832</CRS>{named_layers(20)}</Layer>"
    parse_wms(ADDR, capabilities(utm))
    assert charged.count("EPSG:25832") == 40


def test_styles_cap() -> None:
    # A layer keeps STYLES_MAX styles, the first of each name, its own first;
    # what it passes down never grows past that either.
    group = "".join(f"<Style><Name>g{n}</Name></Style>" for n in range(STYLES_MAX + 8))
    own = "<Style><Name>o0</Name><Title>first</Title></Style>" + "".join(
        f"<Style><Name>o{n}</Name></Style>" for n in range(3)
    )
    many = "".join(f"<Style><Name>c{n}</Name></Style>" for n in range(STYLES_MAX + 8))
    d = parse_wms(
        ADDR,
        wms_doc(
            f"<Layer><Title>G</Title>{group}"
            f"<Layer><Name>a</Name>{own}<Layer><Name>b</Name></Layer></Layer>"
            f"<Layer><Name>c</Name>{many}</Layer></Layer>"
        ),
    )
    a, b, c = d.layer("a"), d.layer("b"), d.layer("c")
    assert a is not None and b is not None and c is not None
    kept = ["o0", "o1", "o2"] + [f"g{n}" for n in range(STYLES_MAX - 3)]
    assert [style.name for style in a.styles] == kept
    assert a.styles[0].title == "first"
    assert [style.name for style in b.styles] == kept
    assert [style.name for style in c.styles] == [f"c{n}" for n in range(STYLES_MAX)]


def test_name_caps() -> None:
    longest = "n" * NAME_MAX_CHARS
    d = parse_wms(
        ADDR,
        wms_doc(
            f"<Layer><Name>{longest}</Name><Title>{'T' * 600}</Title>"
            f"<Abstract>{'A' * 600}</Abstract>"
            f"<Style><Name>{longest}x</Name></Style>"
            f"<Style><Name>{longest}</Name><Title>{'S' * 600}</Title></Style></Layer>"
            f"<Layer><Name>{longest}x</Name><Title>G</Title>"
            "<Layer><Name>b</Name></Layer></Layer>"
        ),
    )
    # A layer or style whose name is too long is skipped; titles are cut,
    # the abstract (the layer's own text, held once) is kept whole.
    assert [layer.name for layer in d.layers] == [longest, "b"]
    first = d.layer(longest)
    assert first is not None
    assert (first.title, first.abstract) == ("T" * NAME_MAX_CHARS, "A" * 600)
    assert first.styles == [LayerStyle(name=longest, title="S" * NAME_MAX_CHARS)]
    # The skipped layer's own layers are read, as those of a layer without a
    # name: in a group named by its title.
    b = d.layer("b")
    assert b is not None and (b.group_id, b.group_title) == ("root/G", "G")


def test_abstract_kept_whole_and_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    # As a WMTS layer and a WFS feature type keep it: the abstract is the
    # layer's own text, never inherited, so it is kept whole and charged to
    # the running budget with the layer.
    charged: list[str] = []
    real = limits.DescriptionBudget.charge

    def charge(
        self: limits.DescriptionBudget, *texts: str | None, entries: int = 1
    ) -> None:
        charged.extend(text for text in texts if text)
        real(self, *texts, entries=entries)

    monkeypatch.setattr(limits.DescriptionBudget, "charge", charge)
    abstract = "A" * (NAME_MAX_CHARS * 4)
    d = parse_wms(
        ADDR, wms_doc(f"<Layer><Name>a</Name><Abstract>{abstract}</Abstract></Layer>")
    )
    a = d.layer("a")
    assert a is not None and a.abstract == abstract
    assert charged.count(abstract) == 1


def test_crs_code_cap() -> None:
    # Codes past the cap are dropped, whatever they end in.
    kept = "x" * (CRS_CODE_MAX_CHARS - 5) + ":3857"
    dropped = "x" * (CRS_CODE_MAX_CHARS - 4) + ":3857"
    d = parse_wms(
        ADDR,
        capabilities(
            "<Layer><Title>R</Title><CRS>EPSG:25832</CRS>"
            f"<Layer><Name>a</Name><CRS>{kept}</CRS></Layer>"
            f"<Layer><Name>b</Name><CRS>{dropped}</CRS></Layer></Layer>"
        ),
    )
    a, b = d.layer("a"), d.layer("b")
    assert a is not None and b is not None
    assert (a.crs, a.refusal) == (["EPSG:25832", kept], None)
    assert (b.crs, b.refusal) == (
        ["EPSG:25832"],
        Refusal(reason="projection", crs=["EPSG:25832"]),
    )


def test_legend_url_cap() -> None:
    start = "https://geo.example.org/legend.png?l="
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    d = parse_wms(
        ADDR,
        wms_doc(
            f"<Layer><Name>a</Name><Style><Name>s</Name>{legend_element(at_cap)}</Style>"
            f"<Style><Name>t</Name>{legend_element(at_cap + 'x')}</Style></Layer>"
        ),
    )
    a = d.layer("a")
    assert a is not None
    assert [style.legend_url for style in a.styles] == [at_cap, None]


def test_get_map_base_cap() -> None:
    start = "https://geo.example.org/wms?map="
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    layer = "<Layer><Name>a</Name></Layer>"
    # A base at the cap is used, but every template built on it is longer.
    d = parse_wms(at_cap, wms_doc(layer))
    assert d.get_map_base == at_cap
    a = d.layer("a")
    assert a is not None and a.refusal == Refusal(reason="format")
    assert map_request(d, names=["a"]) is None
    # A longer one is not used, from the address or a static file's GetMap.
    assert parse_wms(at_cap + "x", wms_doc(layer)).get_map_base is None
    static = "https://geo.example.org/caps/wms.xml"
    assert parse_wms(static, wms_doc(layer, get_map=at_cap + "x")).get_map_base is None
    # Short as written, but each "/" is encoded as "%2F" again.
    expanding = start + "/" * 1_500
    assert parse_wms(expanding, wms_doc(layer)).get_map_base is None


def test_filled_template_length_cap() -> None:
    # A layer whose default GetMap template would be longer than
    # URL_MAX_CHARS is refused "format", measured before it is built.
    rest = len(
        built(parse_wms(ADDR, wms_doc("<Layer><Name>a</Name></Layer>")), "a").template
    ) - len(ADDR)
    start = "https://geo.example.org/wms?map="
    address = start + "x" * (URL_MAX_CHARS - rest - len(start))
    d = parse_wms(
        address, wms_doc("<Layer><Name>a</Name></Layer><Layer><Name>bb</Name></Layer>")
    )
    assert len(built(d, "a").template) == URL_MAX_CHARS
    bb = d.layer("bb")
    assert bb is not None and bb.refusal == Refusal(reason="format")


def test_long_stored_values_not_built() -> None:
    # A stored resource can hold values of any length: the template is
    # measured before it is built, and its legends are shorter than it.
    d = parse_wms(ADDR, wms_doc("<Layer><Name>a</Name></Layer>"))
    room = URL_MAX_CHARS - len(built(d, "a").template)
    at_cap = map_request(d, WmsResource(layers=["a"], styles=["s" * room]))
    assert at_cap is not None and len(at_cap.template) == URL_MAX_CHARS
    assert all(len(legend) <= URL_MAX_CHARS for legend in at_cap.legend_urls)
    for resource in (
        WmsResource(layers=["a"], styles=["s" * (room + 1)]),
        WmsResource(layers=["a"], styles=["s" * 10_000_000]),
        WmsResource(layers=["a"], format="f" * 10_000_000),
        WmsResource(layers=["a"], version="v" * 10_000_000),
        WmsResource(layers=["a"] * 100_000),
        # Short as stored, longer once encoded.
        WmsResource(layers=["a"], styles=["&" * room]),
    ):
        started = time.perf_counter()
        assert map_request(d, resource) is None
        assert time.perf_counter() - started < within(0.5)


# The WFS the same address may offer


def test_also_offers_wfs_step() -> None:
    wms = fetched(ADDR_CAPS, fixture("wms-1.3.0.xml"))
    assert ADAPTER.documents(ADDR, {}) == [ADDR_CAPS]
    assert ADAPTER.documents(ADDR, {ADDR_CAPS: wms}) == [ADDR_WFS_CAPS]
    assert ADAPTER.parse(ADDR, {ADDR_CAPS: wms}).also_wfs is None

    docs = {
        ADDR_CAPS: wms,
        ADDR_WFS_CAPS: fetched(ADDR_WFS_CAPS, fixture("wfs-2.0.0.xml")),
    }
    assert ADAPTER.documents(ADDR, docs) == []
    assert ADAPTER.parse(ADDR, docs).also_wfs == AlsoWfs(version="2.0.0", count=2)

    missing = {ADDR_CAPS: wms, ADDR_WFS_CAPS: fetched(ADDR_WFS_CAPS, None, status=404)}
    assert ADAPTER.parse(ADDR, missing).also_wfs is None
    assert ADAPTER.documents(ADDR, missing) == []


def test_also_wfs_answers() -> None:
    wms = fetched(ADDR_CAPS, fixture("wms-1.3.0.xml"))

    def also(document: FetchedDocument) -> AlsoWfs | None:
        return ADAPTER.parse(ADDR, {ADDR_CAPS: wms, ADDR_WFS_CAPS: document}).also_wfs

    assert also(fetched(ADDR_WFS_CAPS, fixture("wfs-1.1.0.xml"))) == AlsoWfs(
        version="1.1.0", count=1
    )
    unnamed = (
        b'<WFS_Capabilities version="1.0.0" xmlns="http://www.opengis.net/wfs">'
        b"<FeatureTypeList><FeatureType><Name>a</Name></FeatureType>"
        b"<FeatureType><Name> </Name></FeatureType><FeatureType/></FeatureTypeList>"
        b"</WFS_Capabilities>"
    )
    assert also(fetched(ADDR_WFS_CAPS, unnamed)) == AlsoWfs(version="1.0.0", count=1)
    for document in (
        fetched(ADDR_WFS_CAPS, b"<html/>"),
        fetched(ADDR_WFS_CAPS, fixture("wms-1.3.0.xml")),
        fetched(ADDR_WFS_CAPS, b'<!DOCTYPE x [<!ENTITY e "x">]><WFS_Capabilities/>'),
        fetched(ADDR_WFS_CAPS, b'<WFS_Capabilities version="2.0.0"/>'),
        fetched(ADDR_WFS_CAPS, fixture("wfs-2.0.0.xml"), status=500),
        FetchedDocument(url=ADDR_WFS_CAPS, failure="timeout"),
    ):
        assert also(document) is None, document


def test_also_wfs_read_by_the_wfs_adapter() -> None:
    # One WFS reader: also_wfs reports what WfsAdapter.parse offers for the
    # same address, so a feature type the WFS adapter skips (a name longer
    # than NAME_MAX_CHARS) is not counted either.
    wms = fetched(ADDR_CAPS, fixture("wms-1.3.0.xml"))
    long_name = (
        b'<WFS_Capabilities version="2.0.0" xmlns="http://www.opengis.net/wfs/2.0">'
        b"<FeatureTypeList><FeatureType><Name>a</Name></FeatureType>"
        b"<FeatureType><Name>" + b"n" * (NAME_MAX_CHARS + 1) + b"</Name>"
        b"</FeatureType></FeatureTypeList></WFS_Capabilities>"
    )
    for body in (
        fixture("wfs-2.0.0.xml"),
        fixture("wfs-1.1.0.xml"),
        fixture("wfs-1.0.0.xml"),
        long_name,
    ):
        document = fetched(ADDR_WFS_CAPS, body)
        offered = WfsAdapter().parse(ADDR, {ADDR_WFS_CAPS: document})
        also = ADAPTER.parse(ADDR, {ADDR_CAPS: wms, ADDR_WFS_CAPS: document}).also_wfs
        assert also == AlsoWfs(version=offered.version, count=len(offered.layers))
    # The capabilities address as typed asks the WFS of the same service.
    wfs = fetched(ADDR_WFS_CAPS, fixture("wfs-2.0.0.xml"))
    typed = ADAPTER.parse(ADDR_CAPS, {ADDR_CAPS: wms, ADDR_WFS_CAPS: wfs})
    assert typed.also_wfs == AlsoWfs(version="2.0.0", count=2)


def test_no_wfs_step_without_a_usable_base() -> None:
    # A WFS on an address no request can be built on (longer than
    # URL_MAX_CHARS, or growing past it once encoded) could never be read,
    # so its capabilities are not asked for.
    start = "https://geo.example.org/wms?map="
    for address in (
        start + "x" * (URL_MAX_CHARS - len(start) + 1),
        start + "/" * 1_500,
    ):
        caps = capabilities_request_url(address, "wms")
        wms = fetched(caps, wms_doc("<Layer><Name>a</Name></Layer>"))
        assert ADAPTER.documents(address, {}) == [caps]
        assert ADAPTER.documents(address, {caps: wms}) == [], address[:40]
        assert ADAPTER.parse(address, {caps: wms}).also_wfs is None


def test_static_xml_has_no_wfs_step() -> None:
    address = "https://geo.example.org/caps/wms.xml"
    document = fetched(address, fixture("wms-1.3.0.xml"))
    assert ADAPTER.documents(address, {}) == [address]
    assert ADAPTER.documents(address, {address: document}) == []
    assert ADAPTER.parse(address, {address: document}).also_wfs is None


def test_registered() -> None:
    assert ADAPTER_MODULES["wms"] == "goatlib.connections.wms"
    assert isinstance(adapter_for("wms"), WmsAdapter)
    assert (WmsAdapter.kind, WmsAdapter.resource_model) == ("wms", WmsResource)
    assert ADAPTER.detect(ADDR) is None
