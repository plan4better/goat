"""The OGC rules every adapter shares, ported from the web's externalService.ts."""

import time
from pathlib import Path

import pytest
from goatlib.connections.documents import DocumentRefused, parse_xml
from goatlib.connections.limits import URL_MAX_CHARS
from goatlib.connections.model import ServiceRefused
from goatlib.connections.ogc import (
    CAPABILITIES_PARAMS,
    OgcKind,
    all_text,
    capabilities_request_url,
    child_all_text,
    children_by_name,
    crs_list,
    document_version,
    encode_query,
    finite_box,
    finite_number,
    first_text,
    get_map_base_of,
    href,
    is_http,
    is_web_mercator,
    kind_of_document,
    kind_of_root,
    local_name,
    normalise_crs,
    operation_gets,
    query_segments,
    replace_segment_value,
    request_base,
    request_value,
    segment_value,
    text_at,
)

from .timing import within

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# capabilities_request_url, the web's "capabilitiesRequestUrl" block


def test_keeps_capabilities_request() -> None:
    u = "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities"
    assert capabilities_request_url(u) == u


def test_keeps_capabilities_request_in_any_case() -> None:
    u = "https://geo.example.org/wms?service=wms&request=getcapabilities&map=/a b"
    assert capabilities_request_url(f"  {u} ") == u


def test_guesses_service() -> None:
    assert (
        capabilities_request_url("https://geo.example.org/geobasis/wfs_alkis")
        == "https://geo.example.org/geobasis/wfs_alkis?SERVICE=WFS&REQUEST=GetCapabilities"
    )
    assert (
        capabilities_request_url("https://maps.example.org/ows?map=/srv/city.map")
        == "https://maps.example.org/ows?map=%2Fsrv%2Fcity.map&SERVICE=WMS&REQUEST=GetCapabilities"
    )
    assert (
        capabilities_request_url("https://geo.example.org/wmts/1.0.0")
        == "https://geo.example.org/wmts/1.0.0?SERVICE=WMTS&REQUEST=GetCapabilities"
    )


def test_kind_overrides_guess() -> None:
    assert capabilities_request_url("https://geo.example.org/ows", "wfs").endswith(
        "SERVICE=WFS&REQUEST=GetCapabilities"
    )
    assert (
        capabilities_request_url("https://geo.example.org/wfs", "wms")
        == "https://geo.example.org/wfs?SERVICE=WMS&REQUEST=GetCapabilities"
    )


def test_pasted_getfeature_loses_its_query() -> None:
    assert (
        capabilities_request_url(
            "https://geo.example.org/ows?map=x&SERVICE=WFS&REQUEST=GetFeature"
            "&TYPENAMES=a&SRSNAME=EPSG:4326&CQL_FILTER=a%3D1&sortBy=b"
        )
        == "https://geo.example.org/ows?map=x&SERVICE=WFS&REQUEST=GetCapabilities"
    )


def test_getmap_address_becomes_capabilities_request() -> None:
    assert (
        capabilities_request_url(
            "https://geo.example.org/wms?map=x&SERVICE=WMS&REQUEST=GetMap&LAYERS=a,b&STYLES=&BBOX=0,0,1,1&WIDTH=256"
        )
        == "https://geo.example.org/wms?map=x&SERVICE=WMS&REQUEST=GetCapabilities"
    )
    assert (
        capabilities_request_url(
            "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetTile&LAYER=a&TILEMATRIX=3"
        )
        == "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetCapabilities"
    )


def test_pasted_request_guess_reads_the_address_as_typed() -> None:
    # SERVICE=WFS is removed with the other request parameters, but it still
    # names the service.
    assert (
        capabilities_request_url(
            "https://geo.example.org/ows?SERVICE=WFS&REQUEST=GetFeature&VERSION=1.1.0&TYPENAME=a"
        )
        == "https://geo.example.org/ows?SERVICE=WFS&REQUEST=GetCapabilities"
    )


def test_typed_service_replaced_not_repeated() -> None:
    assert (
        capabilities_request_url("https://geo.example.org/ows?map=x&service=WMS", "wfs")
        == "https://geo.example.org/ows?map=x&SERVICE=WFS&REQUEST=GetCapabilities"
    )


def test_static_xml_kept() -> None:
    u = "https://geo.example.org/caps/wms.xml"
    assert capabilities_request_url(u) == u
    assert capabilities_request_url("https://geo.example.org/caps/WMTS.XML") == (
        "https://geo.example.org/caps/WMTS.XML"
    )


def test_static_xml_asking_for_capabilities_or_nothing_kept_as_typed() -> None:
    for u in (
        "https://geo.example.org/caps/wms.xml?SERVICE=WMS&REQUEST=GetCapabilities&LAYERS=a",
        "https://geo.example.org/caps/wms.xml?request=getcapabilities&map=/a b",
        "https://geo.example.org/caps/wms.xml?LAYERS=a&BBOX=0,0,1,1&map=/a b#top",
    ):
        assert capabilities_request_url(u) == u
        assert capabilities_request_url(f" {u} ", "wms") == u


def test_static_xml_with_a_pasted_request_loses_its_request_parameters() -> None:
    # A static file answers no request: the parameters a pasted GetMap, GetTile
    # or GetFeature left on it go (matched by their decoded name, in any case),
    # every other segment stays as typed, never encoded again, and neither
    # SERVICE nor REQUEST is added.
    file = "https://geo.example.org/caps/wms.xml"
    assert (
        capabilities_request_url(
            f"{file}?bbox={{bbox-epsg-3857}}&service=WMS&request=getmap&layers=a"
            "&STYLES=&WIDTH=256&DPI=90&FORMAT_OPTIONS=dpi:90"
        )
        == file
    )
    assert (
        capabilities_request_url(
            f"{file}?map=/srv/a.map&SERVICE=WMS&REQUEST=GetMap&La%79ers=a,b"
            "&vendor=a+b&path=/a%20b&&BBOX=0,0,1,1"
        )
        == f"{file}?map=/srv/a.map&vendor=a+b&path=/a%20b"
    )
    kinds: tuple[OgcKind | None, ...] = ("wms", "wmts", "wfs", None)
    for kind in kinds:
        assert (
            capabilities_request_url(
                "https://Geo.Example.org:8443/caps/WMTS.XML?REQUEST=GetTile"
                "&LAYER=a&TILEMATRIX=3&map=/x#top",
                kind,
            )
            == "https://Geo.Example.org:8443/caps/WMTS.XML?map=/x"
        )
    # A REQUEST without a value is no GetCapabilities either.
    assert capabilities_request_url(f"{file}?REQUEST=&TYPENAMES=a&k=1") == (
        f"{file}?k=1"
    )


def test_refuses_non_http() -> None:
    for a in (
        "ftp://example.org/wms",
        "not a url",
        "https://",
        "https://example.org:port/wms",
    ):
        with pytest.raises(ServiceRefused, match="invalid"):
            capabilities_request_url(a)


def test_refuses_forbidden_host_characters() -> None:
    # As the web's URL parser refuses them in a host.
    for host in (
        "geo example.org",
        "geo\x00.example.org",
        "geo\x0b.example.org",
        "geo\x1f.example.org",
        "geo<x>.example.org",
        'geo".example.org',
        "geo\\.example.org",
        "geo^.example.org",
        "geo|.example.org",
    ):
        with pytest.raises(ServiceRefused, match="invalid"):
            capabilities_request_url(f"https://{host}/wms")


def test_braces_allowed_in_host() -> None:
    assert (
        capabilities_request_url("https://{s}.tile.example.org/wms")
        == "https://{s}.tile.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities"
    )


def test_wfs_capabilities_name_no_version() -> None:
    # Services refuse ACCEPTVERSIONS they do not parse; without it each
    # answers its default version, which the WFS adapter reads (1.0, 1.1, 2.0).
    # A version the address names is kept as typed.
    for kind in ("wfs", "wms", "wmts"):
        url = capabilities_request_url("https://geo.example.org/ows", kind)
        assert url == (
            f"https://geo.example.org/ows?SERVICE={kind.upper()}&REQUEST=GetCapabilities"
        )
        assert "VERSION" not in url.upper()
    assert (
        capabilities_request_url("https://geo.example.org/wfs?VERSION=1.1.0", "wfs")
        == "https://geo.example.org/wfs?VERSION=1.1.0&SERVICE=WFS&REQUEST=GetCapabilities"
    )
    assert (
        capabilities_request_url("https://geo.example.org/wfs?acceptversions=1.1.0")
        == "https://geo.example.org/wfs?acceptversions=1.1.0&SERVICE=WFS&REQUEST=GetCapabilities"
    )


def test_rebuilt_address_is_origin_and_path() -> None:
    # As the web's URL does: host in lower case, no default port, no
    # fragment, an empty path is "/".
    assert (
        capabilities_request_url("HTTPS://Geo.Example.org:443#top")
        == "https://geo.example.org/?SERVICE=WMS&REQUEST=GetCapabilities"
    )
    assert (
        capabilities_request_url("http://geo.example.org:8080/wms?a=1&&b=")
        == "http://geo.example.org:8080/wms?a=1&b=&SERVICE=WMS&REQUEST=GetCapabilities"
    )


# get_map_base_of


def test_capabilities_params() -> None:
    assert CAPABILITIES_PARAMS == frozenset(
        {"service", "request", "version", "acceptversions", "outputformat"}
    )


def test_get_map_base_keeps_server_params() -> None:
    assert (
        get_map_base_of(
            "https://maps.example.org/ows?map=/srv/city.map&SERVICE=WMS&REQUEST=GetCapabilities"
        )
        == "https://maps.example.org/ows?map=%2Fsrv%2Fcity.map"
    )


def test_get_map_base_drops_outputformat() -> None:
    # GeoServer applies outputFormat to GetMap and answers every tile with XML (GeoLibre).
    assert (
        get_map_base_of(
            "https://geo.example.org/ows?map=x&outputFormat=application/xml&SERVICE=WMS"
        )
        == "https://geo.example.org/ows?map=x"
    )


def test_get_map_base_keeps_typed_layers() -> None:
    assert (
        get_map_base_of(
            "https://geo.example.org/geobasis/wms?LAYERS=a,b&Version=1.3.0&AcceptVersions=1"
        )
        == "https://geo.example.org/geobasis/wms?LAYERS=a%2Cb"
    )
    assert (
        get_map_base_of("https://geo.example.org/geobasis/wms_nw_dop?")
        == "https://geo.example.org/geobasis/wms_nw_dop"
    )


def test_get_map_base_drops_user_info_and_keeps_ipv6_brackets() -> None:
    assert (
        get_map_base_of("https://u:p@[2001:DB8::1]:8443/wms?SERVICE=WMS&a=1")
        == "https://[2001:db8::1]:8443/wms?a=1"
    )


def test_get_map_base_keeps_the_path_as_typed() -> None:
    # The web's URL percent-encodes the path; here httpx does it on send.
    assert (
        get_map_base_of("https://geo.example.org/kärten/wms?SERVICE=WMS&a=1")
        == "https://geo.example.org/kärten/wms?a=1"
    )


def test_encode_query_as_url_search_params() -> None:
    # URLSearchParams.toString(): alphanumerics and *-._ kept, a space as +,
    # everything else percent-encoded in upper case, UTF-8 first.
    assert (
        encode_query(
            [("a b", "x+y z"), ("t", "~*-._/,:{}"), ("s", "Straße"), ("e", "")]
        )
        == "a+b=x%2By+z&t=%7E*-._%2F%2C%3A%7B%7D&s=Stra%C3%9Fe&e="
    )
    assert encode_query([]) == ""


# CRS


def test_normalise_versioned_urn() -> None:
    assert normalise_crs("urn:ogc:def:crs:EPSG:6.18:3:3857") == "EPSG:3857"
    assert normalise_crs("urn:ogc:def:crs:EPSG::3857") == "EPSG:3857"
    assert normalise_crs("http://www.opengis.net/def/crs/EPSG/0/3857") == "EPSG:3857"


def test_normalise_crs_other_spellings() -> None:
    assert normalise_crs(" epsg:25832 ") == "EPSG:25832"
    assert normalise_crs("urn:x-ogc:def:crs:EPSG:4326") == "EPSG:4326"
    assert normalise_crs("CRS:84") == "CRS:84"
    assert (
        normalise_crs(" urn:ogc:def:crs:OGC:1.3:CRS84 ")
        == "urn:ogc:def:crs:OGC:1.3:CRS84"
    )
    assert normalise_crs("EPSG:") == "EPSG:"
    # ASCII digits only, as the web's \d matches.
    urn = "urn:ogc:def:crs:EPSG::\u0663\u0668\u0665\u0667"
    assert normalise_crs(urn) == urn
    assert not is_web_mercator("EPSG:\u0663\u0668\u0665\u0667")


def test_is_web_mercator() -> None:
    for crs in (
        "EPSG:3857",
        "EPSG:900913",
        "urn:ogc:def:crs:EPSG::102100",
        "EPSG:102113",
        "ESRI:102100",
        "http://www.opengis.net/def/crs/EPSG/0/3857",
    ):
        assert is_web_mercator(crs), crs
    for crs in ("EPSG:4326", "EPSG:25832", "EPSG:13857", "CRS:84"):
        assert not is_web_mercator(crs), crs


def test_crs_whitespace_list_split() -> None:
    # A CRS or SRS element holding "EPSG:4326 EPSG:3857" yields two codes (QGIS
    # and OWSLib split them).
    assert crs_list("EPSG:4326 EPSG:3857") == ["EPSG:4326", "EPSG:3857"]
    assert crs_list("\n  EPSG:4326\turn:ogc:def:crs:EPSG::4326  EPSG:3857 ") == [
        "EPSG:4326",
        "EPSG:3857",
    ]
    assert crs_list("") == [] and crs_list(None) == []


def test_crs_list_linear() -> None:
    text = " ".join(f"EPSG:{code}" for code in range(200_000))
    started = time.perf_counter()
    codes = crs_list(text)
    assert time.perf_counter() - started < within(2)
    assert len(codes) == 200_000 and codes[:2] == ["EPSG:0", "EPSG:1"]


# Documents


def test_kind_of_document() -> None:
    assert kind_of_document(fixture("wms-1.3.0.xml")) == "wms"
    assert kind_of_document(b"<html><body>Geoportal</body></html>") is None


def test_kind_of_every_fixture() -> None:
    assert kind_of_document(fixture("wmts-1.0.0.xml")) == "wmts"
    assert kind_of_document(fixture("wmts-qgis-server.xml")) == "wmts"
    assert kind_of_document(fixture("wfs-1.1.0.xml")) == "wfs"
    assert kind_of_document(fixture("wfs-2.0.0.xml")) == "wfs"
    assert (
        kind_of_document(
            b'<!DOCTYPE WMT_MS_Capabilities SYSTEM "https://schemas.example.org/capabilities_1_1_1.dtd">'
            b'<WMT_MS_Capabilities version="1.1.1"/>'
        )
        == "wms"
    )
    # A Capabilities root outside the WMTS namespace is no WMTS.
    assert kind_of_document(b'<Capabilities xmlns="http://example.org/other"/>') is None
    assert kind_of_document(b"not xml at all") is None


def test_refused_document_propagates() -> None:
    with pytest.raises(DocumentRefused, match="entity"):
        kind_of_document(b'<!DOCTYPE x [<!ENTITY e "x">]><WMS_Capabilities/>')
    with pytest.raises(DocumentRefused, match="entity"):
        document_version(b'<!DOCTYPE x [<!ENTITY e "x">]><WMS_Capabilities/>')


def test_document_version() -> None:
    assert document_version(fixture("wms-1.3.0.xml")) == "1.3.0"
    assert document_version(fixture("wfs-2.0.0.xml")) == "2.0.0"
    assert document_version(b"<WMS_Capabilities/>") is None
    assert document_version(b"<html") is None


# The readers the adapters share


def test_local_name_and_kind_of_root() -> None:
    assert local_name("{http://www.opengis.net/wms}Layer") == "Layer"
    assert local_name("Layer") == "Layer"
    assert kind_of_root(parse_xml(fixture("wmts-1.0.0.xml"))) == "wmts"
    assert kind_of_root(parse_xml(fixture("wfs-1.0.0.xml"))) == "wfs"
    assert kind_of_root(parse_xml(b"<WMT_MS_Capabilities/>")) == "wms"
    assert (
        kind_of_root(parse_xml(b'<Capabilities xmlns="http://example.org"/>')) is None
    )


def test_text_readers() -> None:
    root = parse_xml(
        b'<r xmlns="http://example.org/a" xmlns:b="http://example.org/b">'
        b"<b:Title> own <i>inner</i> tail </b:Title><Title>second</Title>"
        b"<Empty>  </Empty></r>"
    )
    children = children_by_name(root)
    assert [local_name(child.tag) for child in children["Title"]] == ["Title"] * 2
    # findtext reads the element's own text; all_text everything in it.
    assert first_text(children, "Title") == "own"
    assert text_at(root, "{*}Title") == "own"
    assert all_text(root.find("{*}Title")) == "own inner tail"
    assert child_all_text(root, "Title") == "own inner tail"
    assert first_text(children, "Empty") is None and first_text(children, "No") is None
    assert text_at(root, "{*}Empty") is None and text_at(None, "{*}Title") is None
    assert all_text(None) == "" and child_all_text(root, "No") == ""


def test_href() -> None:
    root = parse_xml(
        b'<r xmlns:xlink="http://www.w3.org/1999/xlink">'
        b'<a xlink:href=" https://geo.example.org/x "/><b xlink:href=" "/>'
        b'<c onlineResource="https://geo.example.org/c"/></r>'
    )
    assert href(root.find("a")) == "https://geo.example.org/x"
    assert href(root.find("b")) is None and href(root.find("c")) is None
    assert href(root.find("c"), "onlineResource") == "https://geo.example.org/c"
    assert href(None) is None


def test_finite_number_and_box() -> None:
    assert finite_number("1.5") == 1.5 and finite_number(" 2 ") == 2.0
    # A decimal comma only where asked for (WMS and WFS, as QGIS reads them).
    assert finite_number("1,5") is None
    assert finite_number("1,5", decimal_comma=True) == 1.5
    for text in (None, "", "x", "nan", "inf", "-Infinity", "1e999"):
        assert finite_number(text, decimal_comma=True) is None, text
    assert finite_box(["5,8", "50.3", "9,5", "52.6"]) == (5.8, 50.3, 9.5, 52.6)
    assert finite_box(["5.8", "50.3", "nan", "52.6"]) is None
    assert finite_box(["5.8", None, "9.5", "52.6"]) is None


def test_request_value() -> None:
    assert request_value("image/png") == "image/png"
    assert request_value("ws:roads") == "ws:roads"
    assert request_value("a+b c&d#e=f") == "a%2Bb%20c%26d%23e%3Df"
    assert request_value("Köln") == "K%C3%B6ln"


def test_query_segments_replaced_in_place() -> None:
    url = "https://geo.example.org/wms?map=/a.map&LAYER=g&La%79er&=x&#LAYER=f"
    found = list(query_segments(url))
    assert [name for name, _, _ in found] == ["map", "layer", "layer", "", ""]
    _, name_end, stop = found[1]
    assert segment_value(url, name_end, stop) == "g"
    # A segment without "=" has the value "".
    assert segment_value(url, *found[2][1:]) == ""
    replaced = replace_segment_value(url, name_end, stop, "roads")
    assert replaced == (
        "https://geo.example.org/wms?map=/a.map&LAYER=roads&La%79er&=x&#LAYER=f"
    )
    assert len(replaced) == name_end + 1 + len("roads") + len(url) - stop
    assert list(query_segments("https://geo.example.org/wms")) == []
    assert list(query_segments("https://geo.example.org/wms#?a=1")) == []


def test_request_base_first_usable() -> None:
    start = "https://geo.example.org/wms?map="
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    assert request_base([at_cap]) == at_cap
    unusable = [
        None,
        "",
        "  ",
        "/relative?",
        "ftp://geo.example.org/wms",
        "https://geo.example.org:port/wms",
        at_cap + "x",
        # Short as written, but each "/" is encoded as "%2F" again.
        start + "/" * 1_500,
    ]
    for href_ in unusable:
        assert request_base([href_]) is None, href_
    # The first usable one wins over a later usable one.
    hrefs = [
        *unusable,
        "https://geo.example.org/ows?SERVICE=WMS&map=a",
        "x",
        "https://later.example.org/ows",
    ]
    assert request_base(hrefs) == "https://geo.example.org/ows?map=a"
    # Measured as given: whitespace around an address counts.
    assert request_base([at_cap + " "]) is None
    assert request_base([]) is None


def test_operation_gets_every_operation_in_order() -> None:
    root = parse_xml(
        b'<Capabilities xmlns:ows="http://www.opengis.net/ows/1.1">'
        b"<ows:OperationsMetadata>"
        b'<ows:Operation name="GetTile"><ows:DCP><ows:HTTP><ows:Get n="1"/>'
        b'<ows:Get n="2"/><ows:Post n="x"/></ows:HTTP></ows:DCP></ows:Operation>'
        b'<ows:Operation name="GetCapabilities"><ows:DCP><ows:HTTP><ows:Get n="x"/>'
        b"</ows:HTTP></ows:DCP></ows:Operation>"
        b'<ows:Operation name="GetTile"><ows:DCP><ows:HTTP><ows:Get n="3"/>'
        b"</ows:HTTP></ows:DCP></ows:Operation>"
        b"</ows:OperationsMetadata></Capabilities>"
    )
    assert [get.get("n") for get in operation_gets(root, "GetTile")] == ["1", "2", "3"]


def test_is_http() -> None:
    assert is_http("https://geo.example.org/wms")
    for address in ("/wms", "ftp://geo.example.org", "https://geo.example.org:x/"):
        assert not is_http(address), address
