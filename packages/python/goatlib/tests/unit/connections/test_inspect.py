"""The inspect engine: which documents a service needs, what the first one
must be, how a resource is resolved, and the forms a description takes for
the browser and for storage."""

import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from goatlib.connections import inspect
from goatlib.connections.auth import UpstreamAuth, apply_auth
from goatlib.connections.inspect import (
    MAX_ROUNDS,
    Described,
    NeedDocuments,
    exception_detail,
    for_browser,
    for_storage,
    from_storage,
    inspect_step,
    resolve,
    service_host,
)
from goatlib.connections.limits import MAX_LAYERS
from goatlib.connections.model import (
    DETAIL_MAX_CHARS,
    Delivery,
    FetchedDocument,
    Kind,
    LayerStyle,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import capabilities_request_url
from goatlib.connections.registry import adapter_for
from goatlib.connections.resources import EmptyResource, LayerResource, WmsResource

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"

ADDR = "https://geo.example.org/wms"
CAPS = "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities"
WFS_CAPS = "https://geo.example.org/wms?SERVICE=WFS&REQUEST=GetCapabilities"
WMTS_ADDR = "https://geo.example.org/wmts"
WMTS_CAPS = "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetCapabilities"
WFS_ADDR = "https://geo.example.org/wfs"
WFS_ADDR_CAPS = "https://geo.example.org/wfs?SERVICE=WFS&REQUEST=GetCapabilities"
XYZ = "https://tile.example.org/{z}/{x}/{y}.png"
LEGEND = "/connections/c/preview/legend/"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def ok(url: str, body: bytes | None, status: int = 200) -> FetchedDocument:
    return FetchedDocument(url=url, status=status, body=body)


def describe(
    address: str,
    answers: Mapping[str, bytes | FetchedDocument],
    *,
    kind: Kind | None = None,
) -> ServiceDescription:
    """Runs ``inspect_step`` the way its callers do, answering each URL it
    names from ``answers`` (bytes as HTTP 200) and any other one as a network
    failure, in at most ``MAX_ROUNDS`` rounds."""
    documents: dict[str, FetchedDocument] = {}
    for _ in range(MAX_ROUNDS + 1):
        step = inspect_step(address, kind=kind, documents=documents)
        if isinstance(step, Described):
            return step.description
        assert step.urls and not set(step.urls) & set(documents)
        for url in step.urls:
            answer = answers.get(url)
            documents[url] = (
                answer
                if isinstance(answer, FetchedDocument)
                else FetchedDocument(url=url, failure="network")
                if answer is None
                else ok(url, answer)
            )
    raise AssertionError(f"more than {MAX_ROUNDS} rounds")


def refused(
    address: str,
    documents: Mapping[str, FetchedDocument],
    *,
    kind: Kind | None = None,
    secrets: Sequence[str] = (),
) -> ServiceRefused:
    with pytest.raises(ServiceRefused) as caught:
        inspect_step(address, kind=kind, documents=documents, secrets=secrets)
    return caught.value


def default_resource(description: ServiceDescription, name: str) -> LayerResource:
    return adapter_for(description.kind).default_resource(description, [name])


def same_request(first: str, second: str) -> bool:
    """Same scheme, host, path and query pairs, in any order."""
    a, b = urlsplit(first), urlsplit(second)
    return (a.scheme, a.netloc, a.path) == (b.scheme, b.netloc, b.path) and sorted(
        parse_qsl(a.query, keep_blank_values=True)
    ) == sorted(parse_qsl(b.query, keep_blank_values=True))


def layer_of(description: ServiceDescription, name: str) -> ServiceLayer:
    layer = description.layer(name)
    assert layer is not None, name
    return layer


def legend_path(layer: str, n: int) -> str:
    return f"{LEGEND}{layer}/{n}"


def browser_form(
    description: ServiceDescription,
    *,
    delivery: Delivery,
    address: str,
    secrets: Sequence[str] = (),
    key_param: str | None = None,
    legend: Callable[[str, int], str] | None = legend_path,
) -> ServiceDescription:
    return for_browser(
        description,
        delivery=delivery,
        address=address,
        secrets=list(secrets),
        key_param=key_param,
        legend_path=legend,
    )


# A WMS whose answer writes the query key back into its GetMap and legend
# addresses, and holds it (and a password) in its texts.
KEY_WMS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Roads K1</Title>
    <ContactInformation><ContactPersonPrimary><ContactOrganization>Provider K1</ContactOrganization></ContactPersonPrimary></ContactInformation>
  </Service>
  <Capability>
    <Request><GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="https://geo.example.org/wms?apikey=K1&amp;"/></Get></HTTP></DCPType></GetMap></Request>
    <Layer><Title>Root</Title><CRS>EPSG:3857</CRS>
      <Layer><Title>Group K1</Title>
      <Layer><Name>roads</Name><Title>Roads K1</Title><Abstract>Secret K1 and pw-s3cr3t inside</Abstract>
        <Style><Name>day</Name><Title>Day K1</Title><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/legend/day.png?apikey=K1"/></LegendURL></Style>
        <Style><Name>night</Name><Title>Night</Title><LegendURL><Format>image/png</Format><OnlineResource xlink:href="https://geo.example.org/legend/night.png?apikey=K1"/></LegendURL></Style>
      </Layer>
      </Layer>
      <Layer><Name>rivers</Name><Title>Rivers</Title><Style><Name>plain</Name><Title>Plain</Title></Style></Layer>
      <Layer><Name>utm</Name><Title>UTM only</Title><CRS>EPSG:25832</CRS></Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>"""

_WEB_MERCATOR_SET = """<TileMatrixSet>
      <ows:Identifier>WEBMERCATOR</ows:Identifier>
      <ows:SupportedCRS>urn:ogc:def:crs:EPSG::3857</ows:SupportedCRS>
      <TileMatrix><ows:Identifier>0</ows:Identifier><ScaleDenominator>559082264.0287178</ScaleDenominator><TopLeftCorner>-20037508.3428 20037508.3428</TopLeftCorner><TileWidth>256</TileWidth><TileHeight>256</TileHeight><MatrixWidth>1</MatrixWidth><MatrixHeight>1</MatrixHeight></TileMatrix>
    </TileMatrixSet>"""


def wmts_doc(layers: str, *, operations: str = "") -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Capabilities version="1.0.0" xmlns="http://www.opengis.net/wmts/1.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
  <ows:ServiceIdentification><ows:Title>Tiles K1</ows:Title></ows:ServiceIdentification>
  <ows:ServiceProvider><ows:ProviderName>Provider K1</ows:ProviderName></ows:ServiceProvider>
  {operations}
  <Contents>
    {layers}
    {_WEB_MERCATOR_SET}
    <TileMatrixSet>
      <ows:Identifier>UTM</ows:Identifier>
      <ows:SupportedCRS>urn:ogc:def:crs:EPSG::25832</ows:SupportedCRS>
      <TileMatrix><ows:Identifier>0</ows:Identifier><ScaleDenominator>17471320.75</ScaleDenominator><TopLeftCorner>-46133.17 6301219.54</TopLeftCorner><TileWidth>256</TileWidth><TileHeight>256</TileHeight><MatrixWidth>1</MatrixWidth><MatrixHeight>1</MatrixHeight></TileMatrix>
    </TileMatrixSet>
  </Contents>
</Capabilities>""".encode()


def wmts_layer(
    name: str, template: str, *, tile_matrix_set: str = "WEBMERCATOR"
) -> str:
    return f"""<Layer>
      <ows:Title>{name}</ows:Title>
      <ows:Identifier>{name}</ows:Identifier>
      <Style isDefault="true"><ows:Identifier>default</ows:Identifier></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>{tile_matrix_set}</TileMatrixSet></TileMatrixSetLink>
      <ResourceURL format="image/png" resourceType="tile" template="{template}"/>
    </Layer>"""


# A WMTS whose answer writes the key into its GetTile, resource and legend
# addresses; its second layer is refused (UTM only) but has a legend too.
KEY_WMTS = wmts_doc(
    """<Layer>
      <ows:Title>Roads K1</ows:Title>
      <ows:Abstract>Secret K1 and pw-s3cr3t inside</ows:Abstract>
      <ows:Identifier>roads</ows:Identifier>
      <Style isDefault="true"><ows:Identifier>day</ows:Identifier><LegendURL format="image/png" xlink:href="https://geo.example.org/wmts/legend/day.png?apikey=K1"/></Style>
      <Style><ows:Identifier>night</ows:Identifier><LegendURL format="image/png" xlink:href="https://geo.example.org/wmts/legend/night.png?apikey=K1"/></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>WEBMERCATOR</TileMatrixSet></TileMatrixSetLink>
      <ResourceURL format="image/png" resourceType="tile" template="https://geo.example.org/wmts/roads/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png?apikey=K1"/>
    </Layer>
    <Layer>
      <ows:Title>Roads UTM</ows:Title>
      <ows:Identifier>roads_utm</ows:Identifier>
      <Style isDefault="true"><ows:Identifier>default</ows:Identifier><LegendURL format="image/png" xlink:href="https://geo.example.org/wmts/legend/utm.png?apikey=K1"/></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>UTM</TileMatrixSet></TileMatrixSetLink>
      <ResourceURL format="image/png" resourceType="tile" template="https://geo.example.org/wmts/utm/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png?apikey=K1"/>
    </Layer>""",
    operations="""<ows:OperationsMetadata>
    <ows:Operation name="GetTile"><ows:DCP><ows:HTTP><ows:Get xlink:href="https://geo.example.org/wmts?apikey=K1&amp;"/></ows:HTTP></ows:DCP></ows:Operation>
  </ows:OperationsMetadata>""",
)


def key_wms() -> ServiceDescription:
    return describe(ADDR, {CAPS: KEY_WMS})


def key_wmts() -> ServiceDescription:
    return describe(WMTS_ADDR, {WMTS_CAPS: KEY_WMTS})


# A static WFS file whose GetFeature address carries the key and whose
# namespace URI carries the key and a password.
WFS_STATIC = "https://geo.example.org/caps/wfs.xml"
KEY_WFS = (
    (FIXTURES / "wfs-2.0.0.xml")
    .read_bytes()
    .replace(
        b'xmlns:ave="http://example.org/ave"',
        b'xmlns:ave="https://geo.example.org/pw-s3cr3t/ave?apikey=K1"',
    )
    .replace(
        b"https://geo.example.org/geobasis/wfs_alkis?",
        b"https://geo.example.org/geobasis/wfs_alkis?apikey=K1&amp;",
    )
)


def key_wfs() -> ServiceDescription:
    description = describe(WFS_STATIC, {WFS_STATIC: KEY_WFS})
    assert description.layers[0].namespace == (
        "ave",
        "https://geo.example.org/pw-s3cr3t/ave?apikey=K1",
    )
    return description


def wms_doc(layers: str, *, get_map: str = "https://geo.example.org/wms?") -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service><Name>WMS</Name><Title>Test</Title></Service>
  <Capability>
    <Request><GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="{get_map}"/></Get></HTTP></DCPType></GetMap></Request>
    <Layer><Title>Root</Title><CRS>EPSG:3857</CRS>{layers}</Layer>
  </Capability>
</WMS_Capabilities>""".encode()


# --- inspect_step -----------------------------------------------------------


def test_capabilities_needed_first() -> None:
    assert inspect_step(ADDR, kind=None, documents={}) == NeedDocuments(urls=[CAPS])
    assert inspect_step(ADDR, kind="wfs", documents={}) == NeedDocuments(
        urls=[WFS_CAPS]
    )


def test_wms_then_wfs_step() -> None:
    wms = ok(CAPS, fixture("wms-1.3.0.xml"))
    assert inspect_step(ADDR, kind=None, documents={CAPS: wms}) == NeedDocuments(
        urls=[WFS_CAPS]
    )
    failed = FetchedDocument(url=WFS_CAPS, failure="network")
    step = inspect_step(ADDR, kind=None, documents={CAPS: wms, WFS_CAPS: failed})
    assert isinstance(step, Described)
    assert step.description.kind == "wms"
    assert step.description.also_wfs is None
    assert [layer.name for layer in step.description.layers] == [
        "nw_dop_nir",
        "nw_dop_rgb",
        "nw_dop_cir",
    ]

    wfs = ok(WFS_CAPS, fixture("wfs-2.0.0.xml"))
    step = inspect_step(ADDR, kind="wms", documents={CAPS: wms, WFS_CAPS: wfs})
    assert isinstance(step, Described)
    assert step.description.also_wfs is not None
    assert step.description.also_wfs.count == 2


@pytest.mark.parametrize(
    ("document", "reason", "status"),
    [
        (FetchedDocument(url=CAPS, failure="network"), "unreachable", None),
        (FetchedDocument(url=CAPS, failure="timeout"), "unreachable", None),
        (FetchedDocument(url=CAPS, failure="refused"), "refused_address", None),
        (FetchedDocument(url=CAPS, status=401), "refused_sign_in", 401),
        (
            FetchedDocument(url=CAPS, status=403, body=b"<html/>"),
            "refused_sign_in",
            403,
        ),
        (FetchedDocument(url=CAPS, status=404), "unreachable", 404),
        # A body without a status (a browser that read it) is still read.
        (FetchedDocument(url=CAPS, status=204), "unreachable", 204),
        (FetchedDocument(url=CAPS), "unreachable", None),
    ],
)
def test_unreachable_and_sign_in(
    document: FetchedDocument, reason: str, status: int | None
) -> None:
    refusal = refused(ADDR, {CAPS: document})
    assert refusal.reason == reason
    assert refusal.upstream_status == status
    assert refusal.detail is None


def test_failed_first_document_asks_for_nothing_more() -> None:
    # The WMS adapter would ask for the WFS capabilities next; a failed first
    # answer ends the inspection instead, whatever its body holds.
    body = fixture("wms-1.3.0.xml")
    refusal = refused(ADDR, {CAPS: ok(CAPS, body, status=500)})
    assert (refusal.reason, refusal.upstream_status) == ("unreachable", 500)
    refusal = refused(ADDR, {CAPS: ok(CAPS, body, status=401)})
    assert (refusal.reason, refusal.upstream_status) == ("refused_sign_in", 401)


def test_document_without_status_is_read() -> None:
    document = FetchedDocument(url=CAPS, body=fixture("wms-1.3.0.xml"))
    assert inspect_step(ADDR, kind=None, documents={CAPS: document}) == NeedDocuments(
        urls=[WFS_CAPS]
    )


def test_pasted_getmap_preselects_layers() -> None:
    a = (
        "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetMap"
        "&LAYERS=nw_dop_rgb,nw_dop_cir,gone&BBOX=0,0,1,1"
    )
    assert inspect_step(a, kind=None, documents={}) == NeedDocuments(urls=[CAPS])
    documents = {
        CAPS: ok(CAPS, fixture("wms-1.3.0.xml")),
        WFS_CAPS: FetchedDocument(url=WFS_CAPS, failure="network"),
    }
    step = inspect_step(a, kind=None, documents=documents)
    assert isinstance(step, Described)
    description = step.description
    assert description.preselect == ["nw_dop_rgb", "nw_dop_cir"]
    assert description.address == ADDR
    assert description.get_map_base is not None
    names = {
        name.lower() for name, _ in parse_qsl(urlsplit(description.get_map_base).query)
    }
    assert not names & {"layers", "bbox", "request", "service"}

    plain = inspect_step(CAPS, kind=None, documents=documents)
    assert isinstance(plain, Described)
    assert plain.description.preselect == []
    assert plain.description.address == CAPS


def test_pasted_request_keeps_the_server_parameters() -> None:
    a = (
        "https://geo.example.org/cgi?map=/srv/city.map&request=GetMap"
        "&layers=nw_dop_cir&styles="
    )
    caps = "https://geo.example.org/cgi?map=%2Fsrv%2Fcity.map&SERVICE=WMS&REQUEST=GetCapabilities"
    assert inspect_step(a, kind=None, documents={}) == NeedDocuments(urls=[caps])
    description = describe(a, {caps: fixture("wms-1.3.0.xml")})
    assert description.address == "https://geo.example.org/cgi?map=/srv/city.map"
    assert description.preselect == ["nw_dop_cir"]


def test_pasted_getfeature_guesses_from_the_typed_address() -> None:
    # The reduced address names no WFS; the address as typed does.
    a = (
        "https://geo.example.org/ows?SERVICE=WFS&REQUEST=GetFeature"
        "&TYPENAMES=ave:Flurstueck&COUNT=10"
    )
    caps = "https://geo.example.org/ows?SERVICE=WFS&REQUEST=GetCapabilities"
    assert inspect_step(a, kind=None, documents={}) == NeedDocuments(urls=[caps])
    step = inspect_step(
        a, kind=None, documents={caps: ok(caps, fixture("wfs-2.0.0.xml"))}
    )
    assert isinstance(step, Described)
    assert step.description.kind == "wfs"
    assert step.description.address == "https://geo.example.org/ows"
    assert step.description.preselect == ["ave:Flurstueck"]


def test_pasted_gettile_preselects_its_layer() -> None:
    a = (
        "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetTile"
        "&LAYER=de_basemapde_web_raster_farbe&TILEMATRIX=3&TILEROW=1&TILECOL=2"
    )
    assert inspect_step(a, kind=None, documents={}) == NeedDocuments(urls=[WMTS_CAPS])
    description = describe(a, {WMTS_CAPS: fixture("wmts-1.0.0.xml")})
    assert description.address == WMTS_ADDR
    assert description.preselect == ["de_basemapde_web_raster_farbe"]


def test_answer_of_another_kind_than_guessed() -> None:
    # An address that names no kind is asked as a WMS; a server that answers
    # with its WMTS capabilities anyway is read as the WMTS it is.
    a = "https://geo.example.org/service"
    caps = "https://geo.example.org/service?SERVICE=WMS&REQUEST=GetCapabilities"
    assert inspect_step(a, kind=None, documents={}) == NeedDocuments(urls=[caps])
    step = inspect_step(
        a, kind=None, documents={caps: ok(caps, fixture("wmts-1.0.0.xml"))}
    )
    assert isinstance(step, Described)
    assert step.description.kind == "wmts"
    assert step.description.address == a


def test_static_file_with_a_pasted_request() -> None:
    # A static file is asked for without the pasted request's parameters;
    # the adapter reads it as the file.
    a = "https://geo.example.org/caps/wms.xml?REQUEST=GetMap&LAYERS=nw_dop_rgb"
    file = "https://geo.example.org/caps/wms.xml"
    assert inspect_step(a, kind=None, documents={}) == NeedDocuments(urls=[file])
    description = describe(a, {file: fixture("wms-1.3.0.xml")})
    assert description.kind == "wms"
    assert description.address == "https://geo.example.org/caps/wms.xml"
    assert description.preselect == ["nw_dop_rgb"]


def test_document_refused() -> None:
    body = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><WMS_Capabilities/>'
    assert refused(ADDR, {CAPS: ok(CAPS, body)}).reason == "document_refused"


def test_document_refused_while_the_adapter_reads_it() -> None:
    # The layer cap is only known once the adapter counts the layers.
    body = wmts_doc("<Layer/>" * (MAX_LAYERS + 1))
    refusal = refused(WMTS_ADDR, {WMTS_CAPS: ok(WMTS_CAPS, body)})
    assert refusal.reason == "document_refused"


def test_kind_mismatch() -> None:
    wms = ok(WFS_CAPS, fixture("wms-1.3.0.xml"))
    assert refused(ADDR, {WFS_CAPS: wms}, kind="wfs").reason == "unrecognised"
    html = ok(CAPS, b"<!doctype html><html><body>Login</body></html>")
    refusal = refused(ADDR, {CAPS: html})
    assert (refusal.reason, refusal.detail) == ("unrecognised", None)
    other = ok(CAPS, b"<?xml version='1.0'?><Something/>")
    assert refused(ADDR, {CAPS: other}).reason == "unrecognised"


def test_empty_service_is_refused_before_more_documents() -> None:
    body = wms_doc("<Layer><Title>No name</Title></Layer>")
    assert refused(ADDR, {CAPS: ok(CAPS, body)}).reason == "empty"


def test_direct_needs_nothing() -> None:
    step = inspect_step(XYZ, kind=None, documents={})
    assert isinstance(step, Described)
    assert (step.description.kind, step.description.direct) == ("xyz", True)
    assert step.description.address == XYZ
    cog = inspect_step("https://data.example.org/dem.tif", kind=None, documents={})
    assert isinstance(cog, Described) and cog.description.kind == "cog"
    rest = "https://geo.example.org/wmts/roads/{TileMatrix}/{TileRow}/{TileCol}.png"
    wmts = inspect_step(rest, kind="wmts", documents={})
    assert isinstance(wmts, Described) and wmts.description.direct


def test_direct_kind_that_does_not_match() -> None:
    assert refused(ADDR, {}, kind="xyz").reason == "unrecognised"
    assert refused(ADDR, {}, kind="cog").reason == "unrecognised"
    assert refused("ftp://tile.example.org/{z}/{x}/{y}.png", {}, kind="xyz").reason == (
        "invalid"
    )
    assert refused("ftp://geo.example.org/wms", {}).reason == "invalid"
    assert refused("not an address", {}).reason == "invalid"


def _ows_report(*texts: str) -> bytes:
    exceptions = "".join(
        f'<ows:Exception exceptionCode="InvalidParameterValue"><ows:ExceptionText>{text}</ows:ExceptionText></ows:Exception>'
        for text in texts
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1" version="2.0.0">'
        f"{exceptions}</ows:ExceptionReport>"
    ).encode()


def _service_report(*texts: str) -> bytes:
    exceptions = "".join(
        f'<ServiceException code="LayerNotDefined">\n  {text}\n</ServiceException>'
        for text in texts
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ServiceExceptionReport version="1.3.0" xmlns="http://www.opengis.net/ogc">'
        f"{exceptions}</ServiceExceptionReport>"
    ).encode()


@pytest.mark.parametrize("report", [_ows_report, _service_report])
def test_exception_report_refused_with_text(report: Callable[..., bytes]) -> None:
    text = "Unknown layer; see https://geo.example.org/wms?apikey=K1"
    kinds: tuple[Kind | None, ...] = (None, "wms")
    for kind in kinds:
        refusal = refused(ADDR, {CAPS: ok(CAPS, report(text))}, kind=kind)
        assert refusal.reason == "unrecognised"
        assert refusal.detail is not None
        assert "Unknown layer" in refusal.detail
        assert "apikey=***" in refusal.detail
        assert "K1" not in refusal.detail

    long = refused(ADDR, {CAPS: ok(CAPS, report("x" * 400))}).detail
    assert long is not None and len(long) == DETAIL_MAX_CHARS

    both = refused(ADDR, {CAPS: ok(CAPS, report("First.", "Second."))}).detail
    assert both == "First. Second."

    empty = refused(ADDR, {CAPS: ok(CAPS, report(""))})
    assert (empty.reason, empty.detail) == ("unrecognised", None)


def test_exception_detail_loses_the_secrets_before_the_cut() -> None:
    # A secret across character 300 leaves no prefix behind the cut.
    secret = "pw-" + "s" * 20
    text = "x" * 290 + secret + " tail"
    detail = refused(
        ADDR, {CAPS: ok(CAPS, _service_report(text))}, secrets=[secret]
    ).detail
    assert detail == "x" * 290 + "*** tail"
    long = "x" * 299 + secret
    detail = refused(
        ADDR, {CAPS: ok(CAPS, _service_report(long))}, secrets=[secret]
    ).detail
    assert detail == ("x" * 299 + "***")[:DETAIL_MAX_CHARS]
    # The secrets go first: a password holding "@" leaves no tail behind the
    # user info rule.
    at = "https://u:p@ss@geo.example.org/wms"
    detail = refused(
        ADDR, {CAPS: ok(CAPS, _service_report(at))}, secrets=["p@ss"]
    ).detail
    assert detail == "https://u:***@geo.example.org/wms"
    with pytest.raises(TypeError):
        refused(ADDR, {CAPS: ok(CAPS, _service_report(at))}, secrets="p@ss")
    # Refused on every path, not only when there is a detail to redact.
    with pytest.raises(TypeError):
        inspect_step(ADDR, kind=None, documents={}, secrets="p@ss")


def test_exception_detail_is_cut_after_credentials_are_redacted() -> None:
    # Cut first, a password would lose the "@" that marks its end.
    text = "x" * 280 + " https://u:pwsecretvalue@geo.example.org/wms"
    detail = refused(ADDR, {CAPS: ok(CAPS, _service_report(text))}).detail
    assert (
        detail == ("x" * 280 + " https://u:***@geo.example.org/wms")[:DETAIL_MAX_CHARS]
    )


def test_exception_detail_finds_a_secret_with_a_run_of_spaces() -> None:
    # Whitespace runs are collapsed only after the secrets are replaced.
    detail = refused(
        ADDR,
        {CAPS: ok(CAPS, _service_report("bad login pass  word here"))},
        secrets=["pass  word"],
    ).detail
    assert detail == "bad login *** here"


def test_exception_detail_is_public() -> None:
    # The WFS copy reads its pages' exception reports with it too.
    body = _service_report("No such layer for apikey=K1")
    assert exception_detail(body, ["K1"]) == "No such layer for apikey=***"
    assert exception_detail(fixture("wfs-2.0.0.xml"), []) is None


def test_service_host_replaces_the_subdomain_placeholder() -> None:
    assert service_host("https://{s}.tile.example.org/{z}/{x}/{y}.png") == (
        "a.tile.example.org"
    )
    assert service_host("https://GEO.example.org/wms") == "geo.example.org"
    # A subdomain list is taken as its first entry, as the gateway requests it.
    assert service_host("https://{switch:t0,t1}.example.org/{z}/{x}/{y}.png") == (
        "t0.example.org"
    )
    assert service_host("not an address") is None


def test_inspect_imports_no_adapter() -> None:
    # Core may import the engine and the sign-in on a slim image.
    code = (
        "import sys\n"
        "import goatlib.connections.auth\n"
        "import goatlib.connections.inspect\n"
        "print(sorted(\n"
        "    m for m in sys.modules\n"
        "    if m.startswith('defusedxml') or m.startswith('httpx') or m in (\n"
        "        'goatlib.connections.xyz',\n"
        "        'goatlib.connections.cog',\n"
        "        'goatlib.connections.wms',\n"
        "        'goatlib.connections.wmts',\n"
        "        'goatlib.connections.wfs',\n"
        "    )\n"
        "))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "[]"


# --- resolve ----------------------------------------------------------------


def test_resolve_server_needs_the_connection_host() -> None:
    description = describe(XYZ, {})
    expected = MapRequest(template=XYZ)
    resource = EmptyResource()
    assert resolve(description, resource, delivery="browser", connection_host=None) == (
        expected
    )
    assert (
        resolve(
            description, resource, delivery="server", connection_host="tile.example.org"
        )
        == expected
    )
    for host in ("other.example.org", None):
        assert (
            resolve(description, resource, delivery="server", connection_host=host)
            is None
        )


def test_subdomain_template_resolves_for_server_and_is_signed() -> None:
    a = "https://{s}.tile.example.org/{z}/{x}/{y}.png"
    description = describe(a, {})
    request = resolve(
        description, EmptyResource(), delivery="server", connection_host=service_host(a)
    )
    assert request == MapRequest(template="https://a.tile.example.org/{z}/{x}/{y}.png")

    host = service_host(a)
    assert host is not None
    url, headers = apply_auth(
        request.template, {}, UpstreamAuth("basic", host, "u", "p")
    )
    assert (url, headers) == (request.template, {"Authorization": "Basic dTpw"})
    url, headers = apply_auth(
        request.template, {}, UpstreamAuth("api_key", host, key="K1")
    )
    assert (url, headers) == (
        "https://a.tile.example.org/{z}/{x}/{y}.png?apikey=K1",
        {},
    )

    # The server form compares a layer's tiles with the same host.
    doc = wmts_doc(
        wmts_layer(
            "roads",
            "https://a.tile.example.org/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png",
        )
    )
    wmts = describe(WMTS_ADDR, {WMTS_CAPS: doc})
    server = browser_form(
        wmts, delivery="server", address="https://{s}.tile.example.org/wmts"
    )
    assert layer_of(server, "roads").refusal is None


def test_subdomain_list_template_resolves_for_server_and_is_signed() -> None:
    a = "https://{switch:t0,t1}.tile.example.org/{z}/{x}/{-y}.png"
    description = describe(a, {})
    host = service_host(a)
    assert host == "t0.tile.example.org"
    request = resolve(
        description, EmptyResource(), delivery="server", connection_host=host
    )
    assert request == MapRequest(
        template="https://t0.tile.example.org/{z}/{x}/{-y}.png"
    )
    # Signed on the host it is requested from.
    url, headers = apply_auth(
        request.template, {}, UpstreamAuth("basic", host, "u", "p")
    )
    assert (url, headers) == (request.template, {"Authorization": "Basic dTpw"})


class _ForeignLegendAdapter:
    """An adapter whose map request names a legend on another host."""

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        return MapRequest(
            template="https://geo.example.org/wms?bbox={bbox-epsg-3857}",
            legend_urls=["https://legend.example.com/roads.png"],
        )


def test_resolve_checks_the_built_legends_behind_the_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inspect, "adapter_for", lambda kind: _ForeignLegendAdapter())
    description = ServiceDescription(
        kind="wms", address=ADDR, title="t", multiple=True, mode="live", direct=False
    )
    resource = WmsResource(layers=["roads"])
    assert (
        resolve(
            description, resource, delivery="server", connection_host="geo.example.org"
        )
        is None
    )
    assert resolve(description, resource, delivery="browser", connection_host=None) == (
        _ForeignLegendAdapter().map_request(
            description, resource, delivery="browser", connection_host=None
        )
    )


class _AskingAdapter:
    """An adapter that names the first document again next to a new one."""

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        return ServiceDescription(
            kind="wms",
            address=address,
            title="t",
            multiple=True,
            mode="live",
            direct=False,
        )

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        return [CAPS, WFS_CAPS, WFS_CAPS]


def test_only_documents_not_yet_fetched_are_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inspect, "adapter_for", lambda kind: _AskingAdapter())
    wms = ok(CAPS, fixture("wms-1.3.0.xml"))
    assert inspect_step(ADDR, kind=None, documents={CAPS: wms}) == NeedDocuments(
        urls=[WFS_CAPS]
    )
    wfs = FetchedDocument(url=WFS_CAPS, failure="timeout")
    step = inspect_step(ADDR, kind=None, documents={CAPS: wms, WFS_CAPS: wfs})
    assert isinstance(step, Described)


def test_resolve_dispatches_to_the_adapter() -> None:
    description = describe(ADDR, {CAPS: fixture("wms-1.3.0.xml")})
    adapter = adapter_for("wms")
    resource = adapter.default_resource(description, ["nw_dop_rgb"])
    deliveries: list[tuple[Delivery, str | None]] = [
        ("browser", None),
        ("server", "geo.example.org"),
    ]
    for delivery, host in deliveries:
        assert resolve(
            description, resource, delivery=delivery, connection_host=host
        ) == adapter.map_request(
            description, resource, delivery=delivery, connection_host=host
        )
    wfs = describe(WFS_ADDR, {WFS_ADDR_CAPS: fixture("wfs-2.0.0.xml")})
    assert (
        resolve(
            wfs,
            default_resource(wfs, "ave:Flurstueck"),
            delivery="browser",
            connection_host=None,
        )
        is None
    )


# --- for_browser ------------------------------------------------------------


def test_browser_form_server_delivery_has_no_upstream_url_or_key() -> None:
    for description, address in ((key_wms(), ADDR), (key_wmts(), WMTS_ADDR)):
        form = browser_form(
            description,
            delivery="server",
            address=address,
            secrets=["K1"],
            key_param="apikey",
        )
        text = form.model_dump_json()
        assert "K1" not in text
        assert "apikey" not in text
        assert "geo.example.org/wms?" not in text
        assert "geo.example.org/wmts?" not in text
        # The connection's own address is the only address left.
        assert text.count("://") == 1
        assert form.address == address
        assert form.get_map_base is None and form.tile_kvp_base is None
        legends = 0
        for layer in form.layers:
            assert layer.resource_template is None and layer.browser is None
            for n, style in enumerate(layer.styles):
                if style.legend_url is not None:
                    assert style.legend_url == f"{LEGEND}{layer.name}/{n}"
                    legends += 1
        assert legends >= 2

    wms = browser_form(
        key_wms(), delivery="server", address=ADDR, secrets=["K1"], key_param="apikey"
    )
    roads = wms.layer("roads")
    assert roads is not None
    assert [style.legend_url for style in roads.styles] == [
        f"{LEGEND}roads/0",
        f"{LEGEND}roads/1",
    ]
    assert roads.title == "Roads ***"
    assert roads.abstract == "Secret *** and pw-s3cr3t inside"
    assert roads.group_title == "Group ***"
    # A WMS names an unnamed group after its title.
    assert roads.group_id == "root/Group ***"
    assert roads.styles[0].title == "Day ***"
    assert wms.title == "Roads ***" and wms.provider == "Provider ***"
    rivers = wms.layer("rivers")
    assert rivers is not None and rivers.styles[0].legend_url is None

    wmts = browser_form(
        key_wmts(),
        delivery="server",
        address=WMTS_ADDR,
        secrets=["K1"],
        key_param="apikey",
    )
    utm = wmts.layer("roads_utm")
    assert utm is not None and utm.refusal == Refusal(
        reason="projection", crs=["EPSG:25832"]
    )
    # The gateway serves no legend of a refused layer, so it gets no path.
    assert utm.styles[0].legend_url is None

    # The key parameter goes from the address too, should one carry it.
    keyed = browser_form(
        key_wms(), delivery="server", address=f"{ADDR}?apikey=K1", key_param="apikey"
    )
    assert keyed.address == ADDR

    # A WFS keeps its namespaces (GetFeature names them), without the key
    # parameter and the secrets.
    wfs = browser_form(
        key_wfs(),
        delivery="server",
        address=WFS_STATIC,
        secrets=["K1", "pw-s3cr3t"],
        key_param="apikey",
    )
    text = wfs.model_dump_json()
    assert "K1" not in text and "apikey" not in text and "pw-s3cr3t" not in text
    assert wfs.get_map_base is None and wfs.address == WFS_STATIC
    assert [layer.namespace for layer in wfs.layers] == [
        ("ave", "https://geo.example.org/***/ave")
    ] * 2
    assert [layer.refusal for layer in wfs.layers] == [None, None]


def test_server_form_offers_legends_only_where_the_gateway_serves_them() -> None:
    # A WMTS legend on another host is dropped by the gateway, as is every
    # legend of a layer marked other_host.
    doc = wmts_doc(
        """<Layer>
      <ows:Title>Own</ows:Title>
      <ows:Identifier>own</ows:Identifier>
      <Style isDefault="true"><ows:Identifier>a</ows:Identifier><LegendURL format="image/png" xlink:href="https://geo.example.org/legend/a.png"/></Style>
      <Style><ows:Identifier>b</ows:Identifier><LegendURL format="image/png" xlink:href="https://cdn.example.com/legend/b.png"/></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>WEBMERCATOR</TileMatrixSet></TileMatrixSetLink>
      <ResourceURL format="image/png" resourceType="tile" template="https://geo.example.org/own/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"/>
    </Layer>
    <Layer>
      <ows:Title>Foreign</ows:Title>
      <ows:Identifier>foreign</ows:Identifier>
      <Style isDefault="true"><ows:Identifier>a</ows:Identifier><LegendURL format="image/png" xlink:href="https://geo.example.org/legend/f.png"/></Style>
      <Format>image/png</Format>
      <TileMatrixSetLink><TileMatrixSet>WEBMERCATOR</TileMatrixSet></TileMatrixSetLink>
      <ResourceURL format="image/png" resourceType="tile" template="https://cdn.example.com/f/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"/>
    </Layer>"""
    )
    wmts = browser_form(
        describe(WMTS_ADDR, {WMTS_CAPS: doc}), delivery="server", address=WMTS_ADDR
    )
    own = layer_of(wmts, "own")
    assert [style.legend_url for style in own.styles] == [f"{LEGEND}own/0", None]
    foreign = layer_of(wmts, "foreign")
    assert foreign.refusal == Refusal(reason="other_host")
    assert [style.legend_url for style in foreign.styles] == [None]

    # A WMS legend on another host keeps its path: the gateway asks
    # GetLegendGraphic on the GetMap address instead.
    doc = wms_doc(
        "<Layer><Name>a</Name><Title>A</Title><Style><Name>s</Name>"
        "<LegendURL><Format>image/png</Format><OnlineResource "
        'xlink:href="https://legend.example.com/a.png"/></LegendURL></Style></Layer>'
    )
    wms = browser_form(describe(ADDR, {CAPS: doc}), delivery="server", address=ADDR)
    assert layer_of(wms, "a").styles[0].legend_url == f"{LEGEND}a/0"


def test_browser_form_browser_delivery_replaces_the_sign_in_secrets() -> None:
    # The secrets passed are the sign-in's; a key typed into the address of
    # a browser delivered connection is not among them and stays.
    a = "https://geo.example.org/pw-s3cr3t/wms?key=abc"
    description = describe(a, {capabilities_request_url(a): fixture("wms-1.3.0.xml")})
    form = browser_form(
        description, delivery="browser", address=a, secrets=["pw-s3cr3t"]
    )
    text = form.model_dump_json()
    assert "pw-s3cr3t" not in text
    assert form.address == "https://geo.example.org/***/wms?key=abc"
    assert form.get_map_base == "https://geo.example.org/***/wms?key=abc"
    rgb = layer_of(form, "nw_dop_rgb")
    assert rgb.browser is not None
    assert rgb.browser.template.startswith("https://geo.example.org/***/wms?key=abc&")


def test_browser_form_before_a_connection_has_no_legends() -> None:
    form = browser_form(
        key_wmts(), delivery="server", address=WMTS_ADDR, secrets=["K1"], legend=None
    )
    assert all(
        style.legend_url is None for layer in form.layers for style in layer.styles
    )
    assert form.model_dump_json().count("://") == 1


def test_browser_form_browser_delivery_has_templates() -> None:
    description = describe(ADDR, {CAPS: fixture("wms-1.3.0.xml")})
    form = browser_form(description, delivery="browser", address=ADDR, legend=None)
    adapter = adapter_for("wms")
    drawn = 0
    for layer in form.layers:
        if layer.refusal is not None:
            assert layer.browser is None
            continue
        expected = adapter.map_request(
            description,
            adapter.default_resource(description, [layer.name]),
            delivery="browser",
            connection_host=None,
        )
        assert layer.browser is not None and layer.browser.template
        assert layer.browser == expected
        drawn += 1
    assert drawn == 2
    assert form.get_map_base == description.get_map_base
    assert form.layer("nw_dop_rgb") is not None
    assert form.layers[0].refusal is not None  # nw_dop_nir: UTM only

    wmts = describe(WMTS_ADDR, {WMTS_CAPS: fixture("wmts-1.0.0.xml")})
    wmts_form = browser_form(wmts, delivery="browser", address=WMTS_ADDR)
    farbe = wmts_form.layer("de_basemapde_web_raster_farbe")
    original = wmts.layer("de_basemapde_web_raster_farbe")
    assert farbe is not None and farbe.browser is not None and original is not None
    assert farbe.resource_template == original.resource_template
    utm = wmts_form.layer("de_basemapde_utm")
    assert utm is not None and utm.refusal is not None and utm.browser is None


def test_browser_form_resolves_each_layer_as_the_whole_description_does() -> None:
    # Two layers of one name: a resource names the first, so both get its
    # request.
    doc = wms_doc(
        "<Layer><Name>a</Name><Title>A</Title><Style><Name>s1</Name></Style></Layer>"
        "<Layer><Name>a</Name><Title>A again</Title><Style><Name>s2</Name></Style></Layer>"
        "<Layer><Name>b</Name><Title>B</Title></Layer>"
    )
    description = describe(ADDR, {CAPS: doc})
    form = browser_form(description, delivery="browser", address=ADDR)
    for layer in form.layers:
        expected = resolve(
            description,
            default_resource(description, layer.name),
            delivery="browser",
            connection_host=None,
        )
        assert expected is not None and layer.browser == expected
    templates = [layer.browser.template for layer in form.layers if layer.browser]
    assert ["STYLES=s1" in template for template in templates] == [True, True, False]


def test_browser_form_browser_delivery_strips_the_key_and_redacts_text() -> None:
    form = browser_form(
        key_wms(), delivery="browser", address=ADDR, secrets=["K1"], key_param="apikey"
    )
    text = form.model_dump_json()
    assert "K1" not in text and "apikey" not in text
    roads = form.layer("roads")
    assert roads is not None and roads.browser is not None
    assert roads.styles[0].legend_url == "https://geo.example.org/legend/day.png"
    assert roads.browser.legend_urls[0] == "https://geo.example.org/legend/day.png"
    assert roads.title == "Roads ***"

    wmts = browser_form(
        key_wmts(),
        delivery="browser",
        address=WMTS_ADDR,
        secrets=["K1"],
        key_param="apikey",
    )
    wmts_roads = wmts.layer("roads")
    assert wmts_roads is not None and wmts_roads.browser is not None
    assert wmts_roads.browser.template == (
        "https://geo.example.org/wmts/roads/day/WEBMERCATOR/{z}/{y}/{x}.png"
    )
    assert wmts.tile_kvp_base == "https://geo.example.org/wmts"
    assert "apikey" not in wmts.model_dump_json()


def test_other_host_marked_for_server() -> None:
    # A WMTS resource URL on another host.
    doc = wmts_doc(
        wmts_layer(
            "cdn",
            "https://cdn.example.com/cdn/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png",
        )
        + wmts_layer(
            "own",
            "https://geo.example.org/own/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png",
        )
    )
    wmts = describe(WMTS_ADDR, {WMTS_CAPS: doc})
    server = browser_form(wmts, delivery="server", address=WMTS_ADDR)
    assert layer_of(server, "cdn").refusal == Refusal(reason="other_host")
    assert layer_of(server, "own").refusal is None
    browser = browser_form(wmts, delivery="browser", address=WMTS_ADDR)
    cdn = browser.layer("cdn")
    assert cdn is not None and cdn.refusal is None and cdn.browser is not None

    # A static WMS file whose GetMap address is on another host.
    static = "https://geo.example.org/caps/wms.xml"
    # Its root is in UTM only; a and b add Web Mercator, c does not.
    doc = (
        wms_doc(
            "<Layer><Name>a</Name><Title>A</Title></Layer>"
            "<Layer><Name>b</Name><Title>B</Title></Layer>",
            get_map="https://maps.example.com/wms?",
        )
        .replace(
            b"<Layer><Title>Root</Title><CRS>EPSG:3857</CRS>",
            b"<Layer><Title>Root</Title><CRS>EPSG:25832</CRS>"
            b"<Layer><Name>c</Name><Title>C</Title></Layer>"
            b"<Layer><Title>Mercator</Title><CRS>EPSG:3857</CRS>",
        )
        .replace(b"</Layer>\n  </Capability>", b"</Layer></Layer>\n  </Capability>")
    )
    wms = describe(static, {static: doc})
    server = browser_form(wms, delivery="server", address=static)
    assert layer_of(server, "a").refusal == Refusal(reason="other_host")
    assert layer_of(server, "b").refusal == Refusal(reason="other_host")
    # A layer refused for its projection keeps that refusal.
    assert layer_of(server, "c").refusal == Refusal(
        reason="projection", crs=["EPSG:25832"]
    )
    browser = browser_form(wms, delivery="browser", address=static)
    assert layer_of(browser, "a").refusal is None
    assert layer_of(browser, "b").refusal is None
    assert layer_of(browser, "a").browser is not None

    # A WMS legend on another host alone marks nothing: the server form asks
    # GetLegendGraphic on the GetMap address instead.
    doc = wms_doc(
        "<Layer><Name>a</Name><Title>A</Title><Style><Name>s</Name>"
        "<LegendURL><Format>image/png</Format><OnlineResource "
        'xlink:href="https://legend.example.com/a.png"/></LegendURL></Style></Layer>'
    )
    server = browser_form(describe(ADDR, {CAPS: doc}), delivery="server", address=ADDR)
    assert layer_of(server, "a").refusal is None

    # A WFS is copied, never drawn: its requests go to the address itself,
    # so there is nothing to mark.
    wfs = describe(WFS_ADDR, {WFS_ADDR_CAPS: fixture("wfs-2.0.0.xml")})
    server = browser_form(wfs, delivery="server", address=WFS_ADDR)
    assert [layer.refusal for layer in server.layers] == [None, None]


def test_static_wfs_with_another_getfeature_host_marked_for_server() -> None:
    # A static WFS file's GetFeature requests go to the address it names; on
    # another host, a server copy would send them where the sign-in does not
    # belong.
    static = "https://geo.example.org/caps/wfs.xml"
    doc = fixture("wfs-2.0.0.xml").replace(
        b"https://geo.example.org/geobasis/wfs_alkis?",
        b"https://features.example.com/wfs?",
    )
    wfs = describe(static, {static: doc})
    assert wfs.get_map_base == "https://features.example.com/wfs"
    server = browser_form(wfs, delivery="server", address=static)
    assert [layer.refusal for layer in server.layers] == [
        Refusal(reason="other_host"),
        Refusal(reason="other_host"),
    ]
    assert server.get_map_base is None
    browser = browser_form(wfs, delivery="browser", address=static)
    assert [layer.refusal for layer in browser.layers] == [None, None]

    # On the connection's own host it marks nothing.
    own = describe(static, {static: fixture("wfs-2.0.0.xml")})
    assert own.get_map_base == "https://geo.example.org/geobasis/wfs_alkis"
    server = browser_form(own, delivery="server", address=static)
    assert [layer.refusal for layer in server.layers] == [None, None]


def test_direct_description_forms() -> None:
    a = "https://{s}.tile.example.org/{z}/{x}/{y}.png"
    description = describe(a, {})
    browser = browser_form(description, delivery="browser", address=a)
    assert browser == description
    server = browser_form(description, delivery="server", address=a, secrets=["tile"])
    assert server.address == a
    assert server.title == description.title.replace("tile", "***")
    assert server.layers == []


# --- for_storage and from_storage -------------------------------------------


def test_for_storage_strips_keys_and_secrets() -> None:
    for description in (key_wms(), key_wmts(), key_wfs()):
        stored = for_storage(description, secrets=["K1", "pw-s3cr3t"])
        text = stored.model_dump_json()
        assert "K1" not in text
        assert "pw-s3cr3t" not in text
        assert "apikey=" not in text
        for before, after in zip(description.layers, stored.layers, strict=True):
            assert after.browser is None
            assert [s.legend_url is not None for s in after.styles] == [
                s.legend_url is not None for s in before.styles
            ]
            assert (after.resource_template is None) == (
                before.resource_template is None
            )

    wms = for_storage(key_wms(), secrets=["K1"])
    assert wms.get_map_base is not None
    assert urlsplit(wms.get_map_base).hostname == "geo.example.org"
    roads = wms.layer("roads")
    assert roads is not None and roads.abstract == "Secret *** and pw-s3cr3t inside"
    # A WFS namespace URI is treated as a URL field.
    wfs = for_storage(key_wfs(), secrets=["K1", "pw-s3cr3t"])
    assert [layer.namespace for layer in wfs.layers] == [
        ("ave", "https://geo.example.org/***/ave")
    ] * 2
    assert wfs.get_map_base == "https://geo.example.org/geobasis/wfs_alkis"
    wmts = for_storage(key_wmts(), secrets=[])
    assert wmts.layers[0].resource_template == (
        "https://geo.example.org/wmts/roads/{Style}/{TileMatrixSet}/{TileMatrix}"
        "/{TileRow}/{TileCol}.png"
    )
    assert wmts.tile_kvp_base == "https://geo.example.org/wmts"


def test_for_storage_strips_every_key_spelling() -> None:
    description = ServiceDescription(
        kind="wmts",
        address="https://geo.example.org/wmts?token=t1&map=a",
        title="Tiles",
        multiple=False,
        mode="live",
        direct=False,
        tile_kvp_base="https://geo.example.org/wmts?X-Amz-Signature=s1&map=a",
        layers=[
            ServiceLayer(
                name="a",
                title="A",
                group_title="Group",
                resource_template=(
                    "https://geo.example.org/{TileMatrix}/{TileRow}/{TileCol}.png"
                    "?api_key=k1&sig=s2&v=1&API-KEY=k3"
                ),
                styles=[
                    LayerStyle(
                        name="s",
                        title="S",
                        legend_url="https://geo.example.org/l.png?Signature=s3",
                    )
                ],
                browser=MapRequest(template="https://geo.example.org/{z}/{x}/{y}.png"),
            )
        ],
    )
    stored = for_storage(description, secrets=[])
    assert stored.address == "https://geo.example.org/wmts?map=a"
    assert stored.tile_kvp_base == "https://geo.example.org/wmts?map=a"
    layer = stored.layers[0]
    assert layer.resource_template == (
        "https://geo.example.org/{TileMatrix}/{TileRow}/{TileCol}.png?v=1"
    )
    assert layer.styles[0].legend_url == "https://geo.example.org/l.png"
    assert layer.browser is None
    assert layer.group_title == "Group"
    with pytest.raises(TypeError):
        for_storage(description, secrets="K1")


def test_for_storage_replaces_only_the_secrets_in_urls() -> None:
    # URL fields lose key parameters and the secrets, nothing else: a port
    # with an "@" later in the path and a password parameter that is no key
    # parameter survive byte for byte.
    retina = "https://t.example.org:8443/{z}/{x}/{y}@2x.png"
    direct = ServiceDescription(
        kind="xyz", address=retina, title="T", multiple=False, mode="live", direct=True
    )
    assert for_storage(direct, secrets=["K1"]).address == retina
    description = ServiceDescription(
        kind="wms",
        address="https://geo.example.org/wms?password=x&a=1&apikey=K9",
        title="See https://u:pw@geo.example.org/ with K1",
        multiple=True,
        mode="live",
        direct=False,
        get_map_base="https://geo.example.org/wms?password=x&a=1",
        layers=[
            ServiceLayer(
                name="a",
                title="A",
                styles=[
                    LayerStyle(
                        name="s", legend_url="https://geo.example.org/K1/legend.png"
                    )
                ],
            )
        ],
    )
    stored = for_storage(description, secrets=["K1"])
    assert stored.address == "https://geo.example.org/wms?password=x&a=1"
    assert stored.get_map_base == "https://geo.example.org/wms?password=x&a=1"
    # A URL that holds a secret still loses it (the accepted cost).
    assert stored.layers[0].styles[0].legend_url == (
        "https://geo.example.org/***/legend.png"
    )
    # Texts keep the whole redaction.
    assert stored.title == "See https://u:***@geo.example.org/ with ***"


def test_stored_description_resolves_like_fresh() -> None:
    # A sign-in key: never in the stored address, added per request.
    auth = UpstreamAuth("api_key", "geo.example.org", key="K1")
    for description, address in ((key_wms(), ADDR), (key_wmts(), WMTS_ADDR)):
        stored = from_storage(for_storage(description, secrets=["K1"]), address=address)
        checked = 0
        for layer in description.layers:
            if layer.refusal is not None:
                continue
            resource = default_resource(description, layer.name)
            fresh = resolve(
                description,
                resource,
                delivery="server",
                connection_host="geo.example.org",
            )
            again = resolve(
                stored, resource, delivery="server", connection_host="geo.example.org"
            )
            assert fresh is not None and again is not None
            assert same_request(
                apply_auth(again.template, {}, auth)[0],
                apply_auth(fresh.template, {}, auth)[0],
            )
            checked += 1
        assert checked

    # A key typed into the address of a browser delivered connection.
    a = "https://geo.example.org/wms?key=abc"
    caps = capabilities_request_url(a)
    description = describe(a, {caps: fixture("wms-1.3.0.xml")})
    stored_form = for_storage(description, secrets=[])
    assert "abc" not in stored_form.model_dump_json()
    stored = from_storage(stored_form, address=a)
    assert stored.address == a
    checked = 0
    for layer in description.layers:
        if layer.refusal is not None:
            continue
        resource = default_resource(description, layer.name)
        fresh = resolve(description, resource, delivery="browser", connection_host=None)
        again = resolve(stored, resource, delivery="browser", connection_host=None)
        assert fresh is not None and again is not None
        assert ("key", "abc") in parse_qsl(urlsplit(again.template).query)
        assert same_request(again.template, fresh.template)
        checked += 1
    assert checked == 2


def test_from_storage_puts_back_only_the_address_keys_on_its_host() -> None:
    description = ServiceDescription(
        kind="wmts",
        address="https://geo.example.org/wmts",
        title="Tiles",
        multiple=False,
        mode="live",
        direct=False,
        layers=[
            ServiceLayer(
                name="a",
                title="A",
                resource_template="https://geo.example.org/{TileMatrix}/{TileRow}/{TileCol}.png?v=1",
                styles=[
                    LayerStyle(name="s", legend_url="https://legend.example.com/l.png"),
                    LayerStyle(
                        name="t", legend_url="https://geo.example.org/l.png#top"
                    ),
                ],
            )
        ],
    )
    a = "https://geo.example.org/wmts?API_Key=k%2B1&map=x&token={t}"
    restored = from_storage(description, address=a)
    assert restored.address == "https://geo.example.org/wmts?API_Key=k%2B1&token={t}"
    layer = restored.layers[0]
    assert layer.resource_template == (
        "https://geo.example.org/{TileMatrix}/{TileRow}/{TileCol}.png"
        "?v=1&API_Key=k%2B1&token={t}"
    )
    assert layer.styles[0].legend_url == "https://legend.example.com/l.png"
    assert layer.styles[1].legend_url == (
        "https://geo.example.org/l.png?API_Key=k%2B1&token={t}#top"
    )
    assert (
        from_storage(description, address="https://geo.example.org/wmts") == description
    )
    # A namespace URI is a name, never fetched: no key goes into it.
    wfs = ServiceDescription(
        kind="wfs",
        address="https://geo.example.org/wfs",
        title="Features",
        multiple=False,
        mode="copy",
        direct=False,
        layers=[
            ServiceLayer(
                name="ave:a",
                title="A",
                namespace=("ave", "https://geo.example.org/ave"),
            )
        ],
    )
    restored = from_storage(wfs, address="https://geo.example.org/wfs?key=abc")
    assert restored.address == "https://geo.example.org/wfs?key=abc"
    assert restored.layers[0].namespace == ("ave", "https://geo.example.org/ave")
