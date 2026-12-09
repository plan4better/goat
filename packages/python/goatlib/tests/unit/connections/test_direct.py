"""Direct addresses (an XYZ or WMTS REST template, a COG link) and the adapter
registry, the web's "detectDirectService" block."""

import subprocess
import sys

import pytest
from goatlib.connections.base import Adapter
from goatlib.connections.cog import CogAdapter
from goatlib.connections.inspect import (
    NeedDocuments,
    inspect_step,
    resolve,
    service_host,
)
from goatlib.connections.model import (
    Delivery,
    Kind,
    MapRequest,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.registry import (
    ADAPTER_MODULES,
    DIRECT_ORDER,
    KINDS,
    adapter_for,
    detect_direct,
)
from goatlib.connections.resources import (
    EmptyResource,
    WmsResource,
    WmtsResource,
    resource_from_legacy,
)
from goatlib.connections.xyz import XyzAdapter

pytestmark = pytest.mark.unit

# Checked by mypy against the protocol, parameter names and keywords included.
ADAPTERS: tuple[Adapter, ...] = (XyzAdapter(), CogAdapter())


def detected(address: str, kind: Kind | None = None) -> ServiceDescription:
    description = detect_direct(address, kind)
    assert description is not None
    return description


def browser_request(description: ServiceDescription) -> MapRequest:
    request = adapter_for(description.kind).map_request(
        description, EmptyResource(), delivery="browser", connection_host=None
    )
    assert request is not None
    return request


def test_tile_template_is_xyz() -> None:
    d = detected("https://tile.example.org/{z}/{x}/{y}.png")
    assert (d.kind, d.mode, d.title, d.layers, d.direct) == (
        "xyz",
        "live",
        "tile.example.org",
        [],
        True,
    )
    assert (d.address, d.multiple) == (
        "https://tile.example.org/{z}/{x}/{y}.png",
        False,
    )


def test_tif_is_cog_named_after_file() -> None:
    d = detected("https://example.org/data/dgm1_32_350_5600.tif?sig=abc")
    assert d.title == "dgm1_32_350_5600"
    assert (d.kind, d.mode, d.direct, d.layers) == ("cog", "live", True, [])


def test_cog_title() -> None:
    assert detected("https://example.org/data/Gel%C3%A4nde%20Nord.TIFF").title == (
        "Gelände Nord"
    )
    assert detected("https://example.org/.tif").title == "example.org"


def test_ipv6_host_title_in_brackets() -> None:
    # As the web's url.hostname gives it.
    assert detected("https://[2001:DB8::1]/{z}/{x}/{y}.png").title == "[2001:db8::1]"
    assert detected("https://[2001:db8::1]:8443/.tif").title == "[2001:db8::1]"


def test_capabilities_address_needs_documents() -> None:
    assert (
        detect_direct("https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities")
        is None
    )


def test_xyz_tms_and_subdomains() -> None:
    # The browser spreads its tiles over the subdomains, so it gets the
    # template as typed; the gateway requests one subdomain.
    template = "https://{s}.tile.example.org/{z}/{x}/{-y}.png"
    d = detected(template)
    assert (d.kind, d.title) == ("xyz", "{s}.tile.example.org")
    assert browser_request(d).template == template
    host = service_host(template)
    assert host == "a.tile.example.org"
    assert resolve(
        d, EmptyResource(), delivery="server", connection_host=host
    ) == MapRequest(template="https://a.tile.example.org/{z}/{x}/{-y}.png")


@pytest.mark.parametrize(
    ("template", "host", "served"),
    [
        (
            "https://{switch:t0,t1}.example.org/{z}/{x}/{y}.png",
            "t0.example.org",
            "https://t0.example.org/{z}/{x}/{y}.png",
        ),
        (
            "https://{switch:a}.example.org/{z}/{x}/{y}.png",
            "a.example.org",
            "https://a.example.org/{z}/{x}/{y}.png",
        ),
        (
            "https://tiles{switch:0,1}.example.org/tms/{z}/{x}/{-y}.png",
            "tiles0.example.org",
            "https://tiles0.example.org/tms/{z}/{x}/{-y}.png",
        ),
    ],
)
def test_xyz_subdomain_list(template: str, host: str, served: str) -> None:
    # A `{switch:...}` list in the host reads as a port to urllib; the
    # address is read with its first entry and kept as typed.
    d = detected(template)
    assert (d.kind, d.address, d.title) == ("xyz", template, host)
    assert browser_request(d).template == template
    # The gateway requests the first entry, on the host the connection's
    # sign-in and host check use.
    assert service_host(template) == host
    assert resolve(
        d, EmptyResource(), delivery="server", connection_host=host
    ) == MapRequest(template=served)
    assert (
        resolve(d, EmptyResource(), delivery="server", connection_host="t1.example.org")
        is None
    )


def test_wmts_rest_template() -> None:
    d = detected(
        "https://example.org/wmts/layer/default/GLOBAL/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    assert (d.kind, d.direct, d.mode, d.title, d.layers) == (
        "wmts",
        True,
        "live",
        "example.org",
        [],
    )
    assert d.address == (
        "https://example.org/wmts/layer/default/GLOBAL/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    assert browser_request(d).template == (
        "https://example.org/wmts/layer/default/GLOBAL/{z}/{y}/{x}.png"
    )
    request = adapter_for("wmts").map_request(
        d, EmptyResource(), delivery="server", connection_host="example.org"
    )
    assert request == MapRequest(
        template="https://example.org/wmts/layer/default/GLOBAL/{z}/{y}/{x}.png"
    )
    wmts = adapter_for("wmts")
    assert wmts.documents(d.address, {}) == []
    assert wmts.parse(d.address, {}) == d
    assert wmts.default_resource(d, []) == EmptyResource()


def test_wmts_rest_template_server_delivery_needs_connection_host() -> None:
    wmts = adapter_for("wmts")
    d = detected(
        "https://example.org/wmts/layer/default/GLOBAL/{TileMatrix}/{TileRow}/{TileCol}.png"
    )
    assert (
        wmts.map_request(d, EmptyResource(), delivery="server", connection_host=None)
        is None
    )
    # A template without a host does not match a missing connection host.
    hostless = d.model_copy(
        update={
            "address": "/wmts/layer/default/GLOBAL/{TileMatrix}/{TileRow}/{TileCol}.png"
        }
    )
    assert (
        wmts.map_request(
            hostless, EmptyResource(), delivery="server", connection_host=None
        )
        is None
    )


def test_wmts_template_with_style_or_set_needs_documents() -> None:
    # A template naming {Style} or {TileMatrixSet} needs the capabilities.
    for address in (
        "https://example.org/wmts/layer/{Style}/GLOBAL/{TileMatrix}/{TileRow}/{TileCol}.png",
        "https://example.org/wmts/layer/default/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png",
        "https://example.org/wmts/layer/default/GLOBAL/{tilematrix}/{tilerow}/{tilecol}.png",
    ):
        assert detect_direct(address) is None, address


# The z/x/y templates earlier layers stored for a WMTS layer: the REST
# template with its style and set filled in, one with a query of its own, and
# a TMS one. Each is the layer as it is drawn today.
WMTS_TILE_TEMPLATES = (
    "https://tiles.example.org/wmts/1.0.0/roads/default/GLOBAL_WEBMERCATOR/{z}/{y}/{x}.png",
    "https://tiles.example.org/gwc/rest/roads/default/WebMercatorQuad/{z}/{y}/{x}?format=image/png",
    "https://tiles.example.org/tms/roads/{z}/{x}/{-y}.png",
)

# A GetTile request by KVP, as an earlier flow stored it.
PASTED_GET_TILE = (
    "https://tiles.example.org/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
    "&LAYER=roads&FORMAT=image/png&STYLE=default&TILEMATRIXSET=EPSG:3857"
    "&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
)


def test_wmts_pasted_get_tile_asks_for_capabilities() -> None:
    # A GetTile request is a request on the service's endpoint, not a template
    # of the layer: its request parameters go and the capabilities are asked
    # there. REQUEST is matched by its decoded name, in any case.
    caps = "https://tiles.example.org/wmts?SERVICE=WMTS&REQUEST=GetCapabilities"
    for address in (
        PASTED_GET_TILE,
        PASTED_GET_TILE.replace("REQUEST=GetTile", "request=gettile"),
        PASTED_GET_TILE.replace("REQUEST=GetTile", "RE%51UEST=GetTile"),
    ):
        assert detect_direct(address, "wmts") is None, address
        assert adapter_for("wmts").documents(address, {}) == [caps]
        assert inspect_step(address, kind="wmts", documents={}) == NeedDocuments(
            urls=[caps]
        )
    # Without a kind it is still an XYZ template, as before.
    assert detected(PASTED_GET_TILE).kind == "xyz"


def test_wmts_template_needs_its_placeholders_in_the_path_and_no_request() -> None:
    # Only a path template is the layer. An address with a REQUEST, whatever
    # its value, is a request on the service, and placeholders in the query
    # fill in a request's parameters.
    caps = (
        "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetCapabilities"
        "&x={x}&y={y}&z={z}"
    )
    assert detect_direct(caps, "wmts") is None
    assert inspect_step(caps, kind="wmts", documents={}) == NeedDocuments(urls=[caps])
    for address in (
        "https://geo.example.org/wfs?REQUEST=GetFeature&x={x}&y={y}&z={z}",
        "https://geo.example.org/wms?REQUEST=GetMap&bbox={x},{y}&z={z}",
        "https://geo.example.org/tiles/{z}/{x}/{y}.png?REQUEST=GetFeature",
        "https://geo.example.org/tiles/{z}/{x}/{y}.png?map=a&request=",
        "https://geo.example.org/tiles?z={z}&x={x}&y={y}",
        "https://geo.example.org/tiles/{z}/{x}.png?y={y}",
    ):
        assert detect_direct(address, "wmts") is None, address


@pytest.mark.parametrize("template", WMTS_TILE_TEMPLATES)
def test_wmts_tile_template_is_direct(template: str) -> None:
    d = detected(template, "wmts")
    assert (d.kind, d.direct, d.mode, d.title, d.layers, d.address) == (
        "wmts",
        True,
        "live",
        "tiles.example.org",
        [],
        template,
    )
    wmts = adapter_for("wmts")
    assert wmts.documents(template, {}) == []
    assert wmts.parse(template, {}) == d
    assert wmts.default_resource(d, ["roads"]) == EmptyResource()
    # Without a kind the same template is still an XYZ one.
    assert detected(template).kind == "xyz"


@pytest.mark.parametrize("template", WMTS_TILE_TEMPLATES)
def test_wmts_tile_template_draws_as_stored(template: str) -> None:
    d = detected(template, "wmts")
    stored = resource_from_legacy("wmts", template, {"layers": ["roads"]})
    for resource in (EmptyResource(), stored, WmtsResource(layer="other")):
        request = adapter_for("wmts").map_request(
            d, resource, delivery="browser", connection_host=None
        )
        assert request == MapRequest(template=template), resource
    # A resource of another kind names nothing a WMTS template can draw.
    assert (
        adapter_for("wmts").map_request(
            d, WmsResource(layers=["roads"]), delivery="browser", connection_host=None
        )
        is None
    )


def test_wmts_tile_template_keeps_a_subdomain_placeholder() -> None:
    # Drawn as stored, {s} included; in server delivery its host never equals
    # the connection's, so it is refused there.
    template = "https://{s}.tiles.example.org/wmts/roads/{z}/{y}/{x}.png"
    d = detected(template, "wmts")
    wmts = adapter_for("wmts")
    assert wmts.map_request(
        d, EmptyResource(), delivery="browser", connection_host=None
    ) == MapRequest(template=template)
    host = service_host(template)
    assert host == "a.tiles.example.org"
    assert resolve(d, EmptyResource(), delivery="server", connection_host=host) is None


def test_wmts_rest_template_still_refuses_a_layer_resource() -> None:
    # A REST template is filled in by the adapter, so a layer resource,
    # which the template cannot honour, still builds nothing.
    d = detected(
        "https://example.org/wmts/layer/default/GLOBAL/{TileMatrix}/{TileRow}/{TileCol}.png",
        "wmts",
    )
    assert (
        adapter_for("wmts").map_request(
            d, WmtsResource(layer="layer"), delivery="browser", connection_host=None
        )
        is None
    )


def test_wmts_tile_template_with_style_or_set_needs_documents() -> None:
    # As for a REST template: whatever names {Style} or {TileMatrixSet} needs
    # the capabilities to fill it in.
    for address in (
        "https://example.org/wmts/layer/{Style}/GLOBAL/{z}/{y}/{x}.png",
        "https://example.org/wmts/layer/default/{TileMatrixSet}/{z}/{y}/{x}.png",
        "https://example.org/wmts/layer/{z}/{y}/{x}/{TileRow}.png",
        "https://example.org/wmts/layer/{z}/{y}/{x}/{TileCol}.png",
    ):
        assert detect_direct(address, "wmts") is None, address


@pytest.mark.parametrize("template", WMTS_TILE_TEMPLATES)
def test_wmts_tile_template_server_delivery_checks_the_host(template: str) -> None:
    d = detected(template, "wmts")
    stored = resource_from_legacy("wmts", template, {"layers": ["roads"]})
    for resource in (EmptyResource(), stored):
        own = resolve(
            d, resource, delivery="server", connection_host=service_host(template)
        )
        assert own == MapRequest(template=template)
        for host in ("geo.example.org", None):
            assert (
                resolve(d, resource, delivery="server", connection_host=host) is None
            ), host
            # The adapter refuses it as well, before resolve checks.
            assert (
                adapter_for("wmts").map_request(
                    d, resource, delivery="server", connection_host=host
                )
                is None
            ), host


def test_not_direct() -> None:
    for address in (
        "https://tile.example.org/{z}/{x}.png",
        "https://tile.example.org/{z}/{x}/{y}/{TileRow}.png",
        "https://tile.example.org/{Z}/{X}/{Y}.png",
        "ftp://example.org/data/dem.tif",
        "example.org/data/dem.tif",
        "https://example.org/data/dem.tif.aux.xml",
        "https://example.org/data/dem.zip?name=a.tif",
    ):
        assert detect_direct(address) is None, address


def test_xyz_before_cog() -> None:
    assert detected(" https://tile.example.org/{z}/{x}/{y}.tif ").kind == "xyz"


def test_detect_direct_with_kind() -> None:
    template = "https://tile.example.org/{z}/{x}/{y}.tif"
    d = detect_direct(template, "cog")
    assert d is not None and d.kind == "cog"
    assert detect_direct(template, "wms") is None
    wmts = detect_direct(template, "wmts")
    assert wmts is not None and (wmts.kind, wmts.direct) == ("wmts", True)


@pytest.mark.parametrize(
    ("delivery", "host"), [("browser", None), ("server", "example.org")]
)
def test_map_request_is_the_address(delivery: Delivery, host: str | None) -> None:
    d = detected("https://example.org/data/dem.tif?sig=abc")
    request = adapter_for("cog").map_request(
        d, EmptyResource(), delivery=delivery, connection_host=host
    )
    assert request == MapRequest(template="https://example.org/data/dem.tif?sig=abc")


def test_direct_adapters_need_no_documents() -> None:
    for adapter in ADAPTERS:
        assert adapter.resource_model is EmptyResource
        assert adapter.documents("https://example.org/a.tif", {}) == []
        d = detected("https://example.org/{z}/{x}/{y}.tif", adapter.kind)
        assert adapter.default_resource(d, ["ignored"]) == EmptyResource()


def test_parse_is_detect() -> None:
    template = "https://tile.example.org/{z}/{x}/{y}.png"
    assert XyzAdapter().parse(template, {}) == XyzAdapter().detect(template)
    with pytest.raises(ServiceRefused, match="unrecognised"):
        CogAdapter().parse("https://example.org/wms", {})


def test_registry() -> None:
    assert KINDS == (
        "wms",
        "wmts",
        "wfs",
        "xyz",
        "cog",
        "ogc",
        "ogcapi_tiles",
        "vector_tiles",
    )
    assert DIRECT_ORDER == ("xyz", "wmts", "cog")
    assert set(ADAPTER_MODULES) <= set(KINDS)
    assert {"xyz", "cog"} <= set(ADAPTER_MODULES)
    for kind in ADAPTER_MODULES:
        assert adapter_for(kind).kind == kind
    assert adapter_for("xyz") is adapter_for("xyz")


def test_unknown_kind() -> None:
    for kind in ("ogcapi", "XYZ", ""):
        with pytest.raises(KeyError):
            adapter_for(kind)


def test_registry_imports_no_adapter() -> None:
    # Adapters load on first use; core may import the registry on a slim image.
    code = (
        "import sys\n"
        "import goatlib.connections.registry\n"
        "print(sorted(\n"
        "    m for m in (\n"
        "        'goatlib.connections.xyz',\n"
        "        'goatlib.connections.cog',\n"
        "        'goatlib.connections.wmts',\n"
        "        'defusedxml',\n"
        "    )\n"
        "    if m in sys.modules\n"
        "))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "[]"
