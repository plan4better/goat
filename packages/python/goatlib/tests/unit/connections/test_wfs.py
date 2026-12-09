"""The WFS adapter: the web's WFS and refusals blocks of "parseCapabilities",
plus what a copy needs (paging, caps, namespaces, GetFeature requests) and
the limits a document is read within."""

import re
import time
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from goatlib.connections import limits, wfs
from goatlib.connections.base import Adapter
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.limits import (
    CRS_CODE_MAX_CHARS,
    CRS_LIST_MAX,
    MAX_LAYERS,
    NAME_MAX_CHARS,
    URL_MAX_CHARS,
)
from goatlib.connections.model import (
    FetchedDocument,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import capabilities_request_url
from goatlib.connections.registry import adapter_for
from goatlib.connections.resources import EmptyResource, WfsResource
from goatlib.connections.wfs import PAGE_SIZE, WfsAdapter, get_feature_url

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"

ADDRESS = (
    "https://geo.example.org/geobasis/wfs_alkis?SERVICE=WFS&REQUEST=GetCapabilities"
)

# Checked by mypy against the protocol, parameter names and keywords included.
ADAPTERS: tuple[Adapter, ...] = (WfsAdapter(),)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def parse_body(body: bytes, address: str = ADDRESS) -> ServiceDescription:
    url = capabilities_request_url(address, "wfs")
    return WfsAdapter().parse(
        address, {url: FetchedDocument(url=url, status=200, body=body)}
    )


def parse(name: str, address: str = ADDRESS) -> ServiceDescription:
    return parse_body(fixture(name), address)


def query(url: str) -> dict[str, str]:
    return {name.upper(): value for name, value in parse_qsl(urlsplit(url).query)}


def names(url: str) -> list[str]:
    return [name.upper() for name, _ in parse_qsl(urlsplit(url).query)]


def flurstueck_url(
    description: ServiceDescription,
    *,
    output_format: str | None = None,
    start_index: int | None = None,
    count: int | None = None,
    srs_name: str | None = None,
) -> str:
    return get_feature_url(
        description,
        WfsResource(type_name="ave:Flurstueck"),
        output_format=output_format,
        start_index=start_index,
        count=count,
        srs_name=srs_name,
    )


# parseCapabilities, WFS


def test_wfs_20() -> None:
    d = parse("wfs-2.0.0.xml")
    assert (d.kind, d.version, d.title, d.provider, d.multiple, d.mode) == (
        "wfs",
        "2.0.0",
        "ALKIS vereinfacht NRW",
        "Geobasis NRW",
        False,
        "copy",
    )
    assert (d.address, d.direct) == (ADDRESS, False)
    assert [layer.name for layer in d.layers] == [
        "ave:Flurstueck",
        "ave:GebaeudeBauwerk",
    ]
    # Features are reprojected on import, so no projection is refused.
    assert all(layer.refusal is None for layer in d.layers)
    assert d.layers[0].bbox == (5.8, 50.3, 9.5, 52.6)
    assert d.layers[1].bbox is None


def test_wfs_20_layer_fields() -> None:
    flurstueck, gebaeude = parse("wfs-2.0.0.xml").layers
    assert (flurstueck.title, flurstueck.abstract) == ("Flurstück", "Land parcels.")
    assert flurstueck.default_crs == "urn:ogc:def:crs:EPSG::25832"
    assert flurstueck.crs == ["EPSG:25832", "EPSG:4326"]
    assert (gebaeude.title, gebaeude.abstract) == ("Gebäude / Bauwerk", None)
    assert gebaeude.crs == ["EPSG:25832"]


def test_padded_version_stripped() -> None:
    body = fixture("wfs-2.0.0.xml").replace(b'version="2.0.0"', b'version=" 2.0.0 "')
    d = parse_body(body)
    assert (d.version, d.paging) == ("2.0.0", True)
    q = query(flurstueck_url(d, start_index=0, count=10))
    assert (q["VERSION"], q["TYPENAMES"], q["STARTINDEX"]) == (
        "2.0.0",
        "ave:Flurstueck",
        "0",
    )
    assert "TYPENAME" not in q


def test_wfs_11() -> None:
    d = parse("wfs-1.1.0.xml", "https://example.org/wfs")
    assert [layer.name for layer in d.layers] == ["app:baeume"]
    assert d.layers[0].crs == ["EPSG:25833"]
    assert d.layers[0].default_crs == "EPSG:25833"
    assert (d.version, d.title, d.provider) == ("1.1.0", "Bäume", None)
    assert d.output_formats == ["text/xml; subtype=gml/3.1.1"]


def test_wfs_11_other_srs() -> None:
    body = fixture("wfs-1.1.0.xml").replace(
        b"<wfs:DefaultSRS>EPSG:25833</wfs:DefaultSRS>",
        b"<wfs:DefaultSRS>EPSG:25833</wfs:DefaultSRS>"
        b"<wfs:OtherSRS>EPSG:4326</wfs:OtherSRS>",
    )
    layer = parse_body(body).layers[0]
    assert (layer.default_crs, layer.crs) == ("EPSG:25833", ["EPSG:25833", "EPSG:4326"])


def test_default_crs_first_of_a_list() -> None:
    body = fixture("wfs-1.0.0.xml").replace(
        b"<SRS>EPSG:25832</SRS>", b"<SRS> EPSG:25832 EPSG:4326 </SRS>"
    )
    layer = parse_body(body, "https://geo.example.org/wfs").layers[0]
    assert (layer.default_crs, layer.crs) == ("EPSG:25832", ["EPSG:25832", "EPSG:4326"])
    urn = fixture("wfs-2.0.0.xml").replace(
        b"<wfs:DefaultCRS>urn:ogc:def:crs:EPSG::25832</wfs:DefaultCRS><wfs:OtherCRS>",
        b"<wfs:DefaultCRS>urn:ogc:def:crs:EPSG::25832 EPSG:3044</wfs:DefaultCRS>"
        b"<wfs:OtherCRS>",
    )
    flurstueck = parse_body(urn).layers[0]
    assert flurstueck.default_crs == "urn:ogc:def:crs:EPSG::25832"
    assert flurstueck.crs == ["EPSG:25832", "EPSG:3044", "EPSG:4326"]


def test_wfs_10() -> None:
    d = parse("wfs-1.0.0.xml", "https://geo.example.org/wfs")
    assert (d.version, d.title, d.provider, d.mode) == (
        "1.0.0",
        "Stadtgrenzen",
        None,
        "copy",
    )
    (layer,) = d.layers
    assert (layer.name, layer.default_crs, layer.crs) == (
        "stadt:grenzen",
        "EPSG:25832",
        ["EPSG:25832"],
    )
    assert layer.bbox == (6.7, 51.3, 7.1, 51.6)
    assert d.output_formats == ["GML2", "GML3", "GEOJSON"]
    assert d.json_format == "GEOJSON"

    u = get_feature_url(
        d,
        WfsResource(type_name="stadt:grenzen"),
        output_format="GML2",
        start_index=500,
        count=500,
        srs_name="EPSG:25832",
    )
    q = query(u)
    assert (q["SERVICE"], q["VERSION"], q["REQUEST"]) == ("WFS", "1.0.0", "GetFeature")
    assert (q["TYPENAME"], q["MAXFEATURES"]) == ("stadt:grenzen", "500")
    assert q["NAMESPACE"] == "xmlns(stadt=http://example.org/stadt)"
    assert not {"TYPENAMES", "STARTINDEX", "COUNT", "NAMESPACES"} & set(q)


def test_json_format_detected() -> None:
    assert parse("wfs-2.0.0.xml").json_format == "application/json"
    assert parse("wfs-2.0.0.xml").output_formats == [
        "application/gml+xml; version=3.2",
        "application/json",
    ]
    assert parse("wfs-1.1.0.xml").json_format is None


def test_default_resource_keeps_service_srs() -> None:
    d = parse("wfs-2.0.0.xml")
    assert WfsAdapter().default_resource(d, ["ave:Flurstueck"]) == WfsResource(
        type_name="ave:Flurstueck", srs="urn:ogc:def:crs:EPSG::25832"
    )


def test_default_resource_of_unknown_type() -> None:
    d = parse("wfs-2.0.0.xml")
    assert WfsAdapter().default_resource(d, ["ave:gone"]) == WfsResource(
        type_name="ave:gone"
    )
    with pytest.raises(ValueError):
        WfsAdapter().default_resource(d, [])


def test_copies_are_not_drawn() -> None:
    d = parse("wfs-2.0.0.xml")
    resource = WfsAdapter().default_resource(d, ["ave:Flurstueck"])
    adapter = WfsAdapter()
    assert (
        adapter.map_request(d, resource, delivery="browser", connection_host=None)
        is None
    )
    assert (
        adapter.map_request(
            d, resource, delivery="server", connection_host="geo.example.org"
        )
        is None
    )
    assert (
        adapter.map_request(
            d, EmptyResource(), delivery="browser", connection_host=None
        )
        is None
    )


def test_never_direct() -> None:
    assert WfsAdapter().detect("https://geo.example.org/wfs") is None
    assert WfsAdapter().detect("https://tile.example.org/{z}/{x}/{y}.png") is None


def test_documents_capabilities_first() -> None:
    a = "https://geo.example.org/wfs"
    url = "https://geo.example.org/wfs?SERVICE=WFS&REQUEST=GetCapabilities"
    assert WfsAdapter().documents(a, {}) == [url]
    have = {url: FetchedDocument(url=url, status=200, body=fixture("wfs-2.0.0.xml"))}
    assert WfsAdapter().documents(a, have) == []
    assert [layer.name for layer in WfsAdapter().parse(a, have).layers] == [
        "ave:Flurstueck",
        "ave:GebaeudeBauwerk",
    ]


def test_registered() -> None:
    adapter = adapter_for("wfs")
    assert isinstance(adapter, WfsAdapter)
    assert adapter.kind == "wfs" and adapter.resource_model is WfsResource


# GetFeature requests


def test_page_size() -> None:
    assert PAGE_SIZE == 10_000


def test_get_feature_20_paged() -> None:
    d = parse("wfs-2.0.0.xml")
    u = flurstueck_url(
        d,
        output_format="application/json",
        start_index=10000,
        count=10000,
        srs_name="EPSG:4326",
    )
    q = query(u)
    assert q["TYPENAMES"] == "ave:Flurstueck"
    assert q["STARTINDEX"] == "10000"
    assert q["COUNT"] == "10000"
    assert q["SRSNAME"] == "EPSG:4326"
    assert (q["SERVICE"], q["VERSION"], q["REQUEST"]) == ("WFS", "2.0.0", "GetFeature")
    assert q["OUTPUTFORMAT"] == "application/json"
    assert not {"TYPENAME", "MAXFEATURES", "NAMESPACE"} & set(q)
    # Encoded the way every other request GOAT builds is (URLSearchParams).
    assert u == (
        "https://geo.example.org/geobasis/wfs_alkis?SERVICE=WFS&VERSION=2.0.0"
        "&REQUEST=GetFeature&TYPENAMES=ave%3AFlurstueck"
        "&NAMESPACES=xmlns%28ave%2Chttp%3A%2F%2Fexample.org%2Fave%29"
        "&OUTPUTFORMAT=application%2Fjson&SRSNAME=EPSG%3A4326"
        "&STARTINDEX=10000&COUNT=10000"
    )


def test_get_feature_20_unpaged_count() -> None:
    q = query(flurstueck_url(parse("wfs-2.0.0.xml"), count=500001))
    assert q["COUNT"] == "500001"
    assert not {"STARTINDEX", "OUTPUTFORMAT", "SRSNAME", "MAXFEATURES"} & set(q)


def test_get_feature_11_maxfeatures() -> None:
    d = parse("wfs-1.1.0.xml", "https://example.org/wfs")
    u = get_feature_url(
        d,
        WfsResource(type_name="app:baeume"),
        output_format=None,
        start_index=10000,
        count=10000,
        srs_name="EPSG:25833",
    )
    q = query(u)
    assert (q["VERSION"], q["TYPENAME"], q["MAXFEATURES"], q["SRSNAME"]) == (
        "1.1.0",
        "app:baeume",
        "10000",
        "EPSG:25833",
    )
    # app: is declared nowhere in the document, so no namespace is sent.
    assert d.layers[0].namespace is None
    assert not {"TYPENAMES", "STARTINDEX", "COUNT", "NAMESPACE", "NAMESPACES"} & set(q)
    assert u.startswith("https://example.org/wfs?SERVICE=WFS&VERSION=1.1.0&")


def test_get_feature_keeps_server_params() -> None:
    a = (
        "https://geo.example.org/ows?map=/srv/city.map&SERVICE=WFS"
        "&REQUEST=GetCapabilities&typeName=other&count=5"
    )
    u = flurstueck_url(parse("wfs-2.0.0.xml", a), start_index=0, count=1000)
    assert urlsplit(u).path == "/ows"
    assert query(u)["MAP"] == "/srv/city.map"
    # A parameter the request sets itself is never sent twice.
    assert names(u) == [
        "MAP",
        "SERVICE",
        "VERSION",
        "REQUEST",
        "TYPENAMES",
        "NAMESPACES",
        "STARTINDEX",
        "COUNT",
    ]
    assert query(u)["COUNT"] == "1000"


def test_get_feature_carries_namespaces() -> None:
    d = parse("wfs-2.0.0.xml")
    layer = d.layer("ave:Flurstueck")
    assert layer is not None and layer.namespace == ("ave", "http://example.org/ave")
    assert query(flurstueck_url(d))["NAMESPACES"] == "xmlns(ave,http://example.org/ave)"
    v11 = d.model_copy(update={"version": "1.1.0"})
    q = query(flurstueck_url(v11, count=10))
    assert q["NAMESPACE"] == "xmlns(ave=http://example.org/ave)"
    assert (q["TYPENAME"], q["MAXFEATURES"]) == ("ave:Flurstueck", "10")
    assert "NAMESPACES" not in q


def test_get_feature_for_a_vanished_type() -> None:
    q = query(
        get_feature_url(
            parse("wfs-2.0.0.xml"),
            WfsResource(type_name="ave:gone"),
            output_format=None,
            start_index=None,
            count=None,
            srs_name=None,
        )
    )
    assert q["TYPENAMES"] == "ave:gone" and "NAMESPACES" not in q


def test_namespace_declared_on_the_feature_type() -> None:
    body = fixture("wfs-1.1.0.xml").replace(
        b"<wfs:FeatureType>",
        b'<wfs:FeatureType xmlns:app="http://example.org/app">',
    )
    assert parse_body(body).layers[0].namespace == ("app", "http://example.org/app")


def test_unprefixed_type_has_no_namespace() -> None:
    # The 1.0 fixture declares a default namespace; no type name maps to it.
    v10 = "https://geo.example.org/wfs"
    for name in (b"grenzen", b":grenzen"):
        body = fixture("wfs-1.0.0.xml").replace(b"stadt:grenzen", name)
        d = parse_body(body, v10)
        assert d.layers[0].namespace is None
        q = query(
            get_feature_url(
                d,
                WfsResource(type_name=name.decode()),
                output_format=None,
                start_index=None,
                count=None,
                srs_name=None,
            )
        )
        assert q["TYPENAME"] == name.decode() and "NAMESPACE" not in q


def test_redeclared_prefix_first_declaration_wins() -> None:
    body = fixture("wfs-2.0.0.xml").replace(
        b"<wfs:FeatureType>",
        b'<wfs:FeatureType xmlns:ave="http://example.org/other">',
    )
    layers = parse_body(body).layers
    assert [layer.namespace for layer in layers] == [
        ("ave", "http://example.org/ave"),
        ("ave", "http://example.org/ave"),
    ]


@pytest.mark.parametrize(
    "subset",
    ['<!ATTLIST wfs:FeatureType a CDATA "v">', "<!ELEMENT wfs:Name ANY>"],
    ids=["attlist", "element"],
)
def test_namespaces_refuse_a_subset_on_their_own(subset: str) -> None:
    # The namespace reader parses with the parser parse_xml uses, so a UTF-16
    # document (whose DOCTYPE the byte check cannot read) with an internal
    # subset is refused there too, without parse_xml running first.
    text = wfs_document(
        feature_type("p:a"), namespaces=' xmlns:p="http://example.org/p"'
    ).decode()
    text = text.replace('encoding="UTF-8"', 'encoding="UTF-16"').replace(
        "?>", f"?><!DOCTYPE wfs:WFS_Capabilities [{subset}]>", 1
    )
    body = text.encode("utf-16")
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        wfs._namespaces(body, {"p"})
    # Without the subset, the same document is read.
    plain = text.replace(f"<!DOCTYPE wfs:WFS_Capabilities [{subset}]>", "")
    assert wfs._namespaces(plain.encode("utf-16"), {"p"}) == {
        "p": "http://example.org/p"
    }


# Paging and caps


def test_paging_and_cap_read() -> None:
    d = parse("wfs-2.0.0.xml")
    assert (d.paging, d.count_default) == (True, None)
    capped = parse("wfs-2.0.0-capped.xml")
    assert (capped.paging, capped.count_default) == (True, 1000)
    v11 = parse("wfs-1.1.0-capped.xml")
    assert (v11.paging, v11.count_default) == (False, 500)
    assert (parse("wfs-1.1.0.xml").paging, parse("wfs-1.1.0.xml").count_default) == (
        False,
        None,
    )


def test_paging_under_get_feature() -> None:
    body = fixture("wfs-2.0.0-no-operations.xml").replace(
        b"<wfs:FeatureTypeList>",
        b'<ows:OperationsMetadata><ows:Operation name="GetFeature">'
        b'<ows:Constraint name="ImplementsResultPaging"><ows:NoValues/>'
        b"<ows:DefaultValue> true </ows:DefaultValue></ows:Constraint>"
        b'<ows:Constraint name="CountDefault"><ows:NoValues/>'
        b"<ows:DefaultValue>250</ows:DefaultValue></ows:Constraint>"
        b"</ows:Operation></ows:OperationsMetadata><wfs:FeatureTypeList>",
    )
    d = parse_body(body)
    assert (d.paging, d.count_default) == (True, 250)


def test_paging_false_or_unreadable_cap() -> None:
    body = (
        fixture("wfs-2.0.0-capped.xml")
        .replace(b"<ows:DefaultValue>TRUE<", b"<ows:DefaultValue>FALSE<")
        .replace(b"<ows:DefaultValue>1000<", b"<ows:DefaultValue>many<")
    )
    assert (parse_body(body).paging, parse_body(body).count_default) == (False, None)
    zero = fixture("wfs-2.0.0-capped.xml").replace(
        b"<ows:DefaultValue>1000<", b"<ows:DefaultValue>0<"
    )
    assert parse_body(zero).count_default is None


def test_default_value_wins_over_value() -> None:
    body = fixture("wfs-2.0.0-capped.xml").replace(
        b"<ows:NoValues/><ows:DefaultValue>1000<",
        b"<ows:AllowedValues><ows:Value>5000</ows:Value></ows:AllowedValues>"
        b"<ows:DefaultValue>1000<",
    )
    assert parse_body(body).count_default == 1000


def test_no_paging_for_1x() -> None:
    # A 1.x GetFeature carries no STARTINDEX (get_feature_url), so a 1.1
    # document that claims paging is copied in one request.
    body = fixture("wfs-1.1.0-capped.xml").replace(
        b'<ows:Constraint name="DefaultMaxFeatures">',
        b'<ows:Constraint name="ImplementsResultPaging"><ows:Value>TRUE</ows:Value>'
        b'</ows:Constraint><ows:Constraint name="DefaultMaxFeatures">',
    )
    d = parse_body(body)
    assert (d.paging, d.count_default) == (False, 500)


def test_without_operations_metadata() -> None:
    d = parse("wfs-2.0.0-no-operations.xml")
    assert [layer.name for layer in d.layers] == [
        "ave:Flurstueck",
        "ave:GebaeudeBauwerk",
    ]
    assert (d.output_formats, d.json_format, d.paging, d.count_default) == (
        [],
        None,
        False,
        None,
    )


# Bounds


def test_wfs10_projected_latlong_bbox_ignored() -> None:
    body = fixture("wfs-1.0.0.xml").replace(
        b'minx="6.7" miny="51.3" maxx="7.1" maxy="51.6"',
        b'minx="350000" miny="5600000" maxx="360000" maxy="5610000"',
    )
    assert parse_body(body).layers[0].bbox is None


def test_unreadable_bbox_ignored() -> None:
    latlong = fixture("wfs-1.0.0.xml").replace(b'maxy="51.6"', b'maxy="north"')
    assert parse_body(latlong).layers[0].bbox is None
    corners = fixture("wfs-2.0.0.xml").replace(
        b"<ows:UpperCorner>9.5 52.6<", b"<ows:UpperCorner>9.5<"
    )
    assert parse_body(corners).layers[0].bbox is None
    projected = fixture("wfs-2.0.0.xml").replace(
        b"<ows:UpperCorner>9.5 52.6<", b"<ows:UpperCorner>360000 5610000<"
    )
    assert parse_body(projected).layers[0].bbox is None


def test_bbox_decimal_comma() -> None:
    body = fixture("wfs-1.0.0.xml").replace(
        b'minx="6.7" miny="51.3"', b'minx="6,7" miny=" 51,3 "'
    )
    assert parse_body(body).layers[0].bbox == (6.7, 51.3, 7.1, 51.6)


def test_bbox_rounding_past_the_bounds_kept() -> None:
    body = fixture("wfs-1.0.0.xml").replace(
        b'minx="6.7" miny="51.3" maxx="7.1" maxy="51.6"',
        b'minx="-180.00000000000003" miny="-90.00000000000001"'
        b' maxx="180.00000000000003" maxy="90.00000000000001"',
    )
    assert parse_body(body).layers[0].bbox == (-180.0, -90.0, 180.0, 90.0)
    beyond = fixture("wfs-1.0.0.xml").replace(b'maxx="7.1"', b'maxx="180.001"')
    assert parse_body(beyond).layers[0].bbox is None


def test_latitude_out_of_range_ignored() -> None:
    body = fixture("wfs-1.0.0.xml").replace(b'maxy="51.6"', b'maxy="95"')
    assert parse_body(body).layers[0].bbox is None
    for text in (b"nan", b"inf", b"-inf"):
        odd = fixture("wfs-1.0.0.xml").replace(b'maxx="7.1"', b'maxx="' + text + b'"')
        assert parse_body(odd).layers[0].bbox is None


# Titles


def test_title_falls_back() -> None:
    body = re.sub(
        rb"<ows:ServiceIdentification>.*?</ows:ServiceIdentification>",
        b"",
        fixture("wfs-2.0.0.xml"),
    ).replace(b"<wfs:Title>Flurst\xc3\xbcck</wfs:Title>", b"")
    d = parse_body(body)
    assert d.title == "geo.example.org"
    assert d.layers[0].title == "ave:Flurstueck"


# Refusals


def test_html_unrecognised() -> None:
    with pytest.raises(ServiceRefused, match="unrecognised"):
        parse_body(b"<html><body>Geoportal</body></html>")
    with pytest.raises(ServiceRefused, match="unrecognised"):
        parse_body(b"Geoportal")


def test_other_capabilities_unrecognised() -> None:
    with pytest.raises(ServiceRefused, match="unrecognised"):
        parse("wms-1.3.0.xml")


def test_empty_refused() -> None:
    empty = re.sub(
        rb"<wfs:FeatureTypeList>.*</wfs:FeatureTypeList>",
        b"",
        fixture("wfs-2.0.0.xml"),
        flags=re.DOTALL,
    )
    with pytest.raises(ServiceRefused, match="empty"):
        parse_body(empty)
    unnamed = re.sub(rb"<wfs:Name>[^<]*</wfs:Name>", b"", fixture("wfs-2.0.0.xml"))
    with pytest.raises(ServiceRefused, match="empty"):
        parse_body(unnamed)


def test_missing_document_unreachable() -> None:
    with pytest.raises(ServiceRefused, match="unreachable"):
        WfsAdapter().parse(ADDRESS, {})
    failed = FetchedDocument(url=ADDRESS, failure="timeout")
    with pytest.raises(ServiceRefused, match="unreachable"):
        WfsAdapter().parse(ADDRESS, {ADDRESS: failed})


def test_error_status_with_body_unreachable() -> None:
    error = FetchedDocument(url=ADDRESS, status=500, body=fixture("wfs-2.0.0.xml"))
    with pytest.raises(ServiceRefused, match="unreachable") as refused:
        WfsAdapter().parse(ADDRESS, {ADDRESS: error})
    assert refused.value.upstream_status == 500


def test_entity_refused() -> None:
    body = fixture("wfs-2.0.0.xml").replace(
        b"<wfs:WFS_Capabilities", b'<!DOCTYPE x [<!ENTITY e "e">]><wfs:WFS_Capabilities'
    )
    with pytest.raises(DocumentRefused):
        parse_body(body)


# A static capabilities file


STATIC = "https://geo.example.org/caps/wfs.xml"


def test_static_file_uses_dcp_get_feature() -> None:
    d = parse("wfs-2.0.0.xml", STATIC)
    assert d.address == STATIC
    assert d.get_map_base == "https://geo.example.org/geobasis/wfs_alkis"
    u = flurstueck_url(d, count=10)
    assert u.startswith("https://geo.example.org/geobasis/wfs_alkis?SERVICE=WFS&")
    v10 = parse("wfs-1.0.0.xml", "https://geo.example.org/caps/wfs-1.0.0.XML")
    assert v10.get_map_base == "https://geo.example.org/wfs"


def test_static_file_dcp_on_another_host() -> None:
    body = fixture("wfs-2.0.0.xml").replace(
        b'xlink:href="https://geo.example.org/geobasis/wfs_alkis?"',
        b'xlink:href="https://maps.example.com/wfs?map=/srv/x.map&amp;SERVICE=WFS"',
    )
    d = parse_body(body, STATIC)
    assert d.get_map_base == "https://maps.example.com/wfs?map=%2Fsrv%2Fx.map"
    u = flurstueck_url(d)
    assert urlsplit(u).hostname == "maps.example.com"
    assert names(u)[:2] == ["MAP", "SERVICE"]


def test_static_file_without_usable_dcp() -> None:
    d = parse("wfs-2.0.0-no-operations.xml", STATIC)
    assert d.get_map_base is None
    assert flurstueck_url(d).startswith(f"{STATIC}?SERVICE=WFS&")
    for href in (b"https://geo.example.org:port/wfs", b"ftp://geo.example.org/wfs"):
        body = fixture("wfs-2.0.0.xml").replace(
            b'xlink:href="https://geo.example.org/geobasis/wfs_alkis?"',
            b'xlink:href="' + href + b'"',
        )
        assert parse_body(body, STATIC).get_map_base is None


def test_static_file_first_usable_dcp_wins() -> None:
    # Every GetFeature Get address is read in document order, the 1.1 and 2.0
    # ones before the 1.0 one, and the first usable one wins, as WMTS reads
    # its GetTile addresses.
    usable = b'<ows:Get xlink:href="https://maps.example.com/wfs?map=x"/>'
    # Usable too, but after the first usable one.
    later = b'<ows:Get xlink:href="https://later.example.org/wfs"/>'
    unusable = (
        b'<ows:Get xlink:href=""/><ows:Get xlink:href="/relative?"/>'
        b'<ows:Get xlink:href="https://geo.example.org:port/wfs"/>'
    )
    body = fixture("wfs-2.0.0.xml").replace(
        b'<ows:Get xlink:href="https://geo.example.org/geobasis/wfs_alkis?"/>',
        unusable + usable + later,
    )
    assert parse_body(body, STATIC).get_map_base == "https://maps.example.com/wfs?map=x"
    # A second GetFeature operation counts too.
    second = (
        fixture("wfs-2.0.0.xml")
        .replace(
            b'<ows:Get xlink:href="https://geo.example.org/geobasis/wfs_alkis?"/>',
            unusable,
        )
        .replace(
            b"</ows:OperationsMetadata>",
            b'<ows:Operation name="GetFeature"><ows:DCP><ows:HTTP>'
            + usable
            + b"</ows:HTTP></ows:DCP></ows:Operation>"
            + b'<ows:Operation name="GetFeature"><ows:DCP><ows:HTTP>'
            + later
            + b"</ows:HTTP></ows:DCP></ows:Operation></ows:OperationsMetadata>",
        )
    )
    assert (
        parse_body(second, STATIC).get_map_base == "https://maps.example.com/wfs?map=x"
    )
    # 1.0: an unusable address first, a usable one in a later DCPType.
    v10 = fixture("wfs-1.0.0.xml").replace(
        b'<DCPType><HTTP><Get onlineResource="https://geo.example.org/wfs?"/></HTTP></DCPType>\n'
        b"      </GetFeature>",
        b'<DCPType><HTTP><Get onlineResource="ftp://geo.example.org/wfs"/></HTTP></DCPType>'
        b'<DCPType><HTTP><Get onlineResource="https://maps.example.com/wfs10"/></HTTP></DCPType>'
        b'<DCPType><HTTP><Get onlineResource="https://later.example.org/wfs10"/></HTTP></DCPType>'
        b"</GetFeature>",
    )
    assert b"wfs10" in v10
    d = parse_body(v10, "https://geo.example.org/caps/wfs-1.0.0.xml")
    assert d.get_map_base == "https://maps.example.com/wfs10"
    # Both kinds usable: the 1.1 and 2.0 one wins, even when the 1.0 one comes
    # first in the document.
    both = fixture("wfs-2.0.0.xml").replace(
        b"<ows:OperationsMetadata>",
        b"<wfs:Capability><wfs:Request><wfs:GetFeature><wfs:DCPType><wfs:HTTP>"
        b'<wfs:Get onlineResource="https://v10.example.org/wfs"/>'
        b"</wfs:HTTP></wfs:DCPType></wfs:GetFeature></wfs:Request></wfs:Capability>"
        b"<ows:OperationsMetadata>",
    )
    assert both.index(b"v10.example.org") < both.index(b"geobasis/wfs_alkis?")
    assert (
        parse_body(both, STATIC).get_map_base
        == "https://geo.example.org/geobasis/wfs_alkis"
    )


def test_service_address_ignores_dcp() -> None:
    body = fixture("wfs-2.0.0.xml").replace(
        b'xlink:href="https://geo.example.org/geobasis/wfs_alkis?"',
        b'xlink:href="https://maps.example.com/wfs"',
    )
    d = parse_body(body)
    assert d.get_map_base is None
    assert urlsplit(flurstueck_url(d)).hostname == "geo.example.org"


# Limits: what a document describes is bounded while it is read


def wfs_document(
    feature_types: str, *, namespaces: str = "", operations: str = ""
) -> bytes:
    """A WFS 2.0 capabilities document listing these feature types."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<wfs:WFS_Capabilities version="2.0.0"'
        ' xmlns:wfs="http://www.opengis.net/wfs/2.0"'
        ' xmlns:ows="http://www.opengis.net/ows/1.1"'
        f' xmlns:xlink="http://www.w3.org/1999/xlink"{namespaces}>'
        f"{operations}<wfs:FeatureTypeList>{feature_types}</wfs:FeatureTypeList>"
        "</wfs:WFS_Capabilities>"
    ).encode()


def feature_type(
    name: str,
    *,
    title: str | None = None,
    crs: Sequence[str] = ("EPSG:25832",),
    extra: str = "",
) -> str:
    """A feature type whose first code is its DefaultCRS, the rest OtherCRS."""
    default, *others = crs
    return (
        f"<wfs:FeatureType><wfs:Name>{name}</wfs:Name>"
        + ("" if title is None else f"<wfs:Title>{title}</wfs:Title>")
        + f"<wfs:DefaultCRS>{default}</wfs:DefaultCRS>"
        + "".join(f"<wfs:OtherCRS>{code}</wfs:OtherCRS>" for code in others)
        + f"{extra}</wfs:FeatureType>"
    )


def output_formats(*values: str) -> str:
    """OperationsMetadata offering these GetFeature output formats."""
    listed = "".join(f"<ows:Value>{value}</ows:Value>" for value in values)
    return (
        '<ows:OperationsMetadata><ows:Operation name="GetFeature">'
        '<ows:Parameter name="outputFormat"><ows:AllowedValues>'
        f"{listed}</ows:AllowedValues></ows:Parameter></ows:Operation>"
        "</ows:OperationsMetadata>"
    )


def timed_parse(
    body: bytes, address: str = ADDRESS
) -> tuple[ServiceDescription, float]:
    start = time.monotonic()
    description = parse_body(body, address)
    return description, time.monotonic() - start


def json_size(description: ServiceDescription) -> int:
    return len(description.model_dump_json().encode())


def found(description: ServiceDescription, name: str) -> ServiceLayer:
    layer = description.layer(name)
    assert layer is not None, name
    return layer


def test_feature_type_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    named = feature_type("a")
    at_cap = parse_body(wfs_document(named + "<wfs:FeatureType/>" * (MAX_LAYERS - 1)))
    assert [layer.name for layer in at_cap.layers] == ["a"]

    def read(*args: object) -> None:
        raise AssertionError("a feature type was read")

    # Refused before any feature type is read; every list counts.
    monkeypatch.setattr(wfs, "_layer", read)
    half = "<wfs:FeatureType/>" * (MAX_LAYERS // 2)
    for types in (
        named + "<wfs:FeatureType/>" * MAX_LAYERS,
        f"{named}{half}</wfs:FeatureTypeList><wfs:FeatureTypeList>{half}",
    ):
        with pytest.raises(DocumentRefused) as refused:
            parse_body(wfs_document(types))
        assert refused.value.reason == "too_large"


def test_type_name_cap() -> None:
    longest = "n" * NAME_MAX_CHARS
    d = parse_body(
        wfs_document(
            feature_type(longest) + feature_type(longest + "x") + feature_type("b")
        )
    )
    # A feature type whose name is too long is skipped.
    assert [layer.name for layer in d.layers] == [longest, "b"]
    assert found(d, longest).title == longest


def test_long_type_names_skipped() -> None:
    types = "".join(feature_type(f"{'n' * 5_000}{i}") for i in range(2_000))
    start = time.monotonic()
    with pytest.raises(ServiceRefused, match="empty"):
        parse_body(wfs_document(types))
    assert time.monotonic() - start < 5


def test_title_cut_abstract_kept() -> None:
    d = parse_body(
        wfs_document(
            feature_type(
                "a",
                title="T" * (NAME_MAX_CHARS + 88),
                extra=f"<wfs:Abstract>{'A' * 600}</wfs:Abstract>",
            )
        )
    )
    a = found(d, "a")
    assert a.title == "T" * NAME_MAX_CHARS
    # The abstract is the feature type's own text, held once: kept whole, as
    # a WMTS layer keeps it, and charged to the budget.
    assert a.abstract == "A" * 600


def test_long_titles_cut() -> None:
    types = "".join(feature_type(f"t{i}", title="T" * 4_000) for i in range(2_500))
    d, seconds = timed_parse(wfs_document(types))
    assert all(layer.title == "T" * NAME_MAX_CHARS for layer in d.layers)
    assert json_size(d) < 3_000_000
    assert seconds < 5


def test_namespace_uri_cap() -> None:
    start = "http://example.org/ns/"
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    body = wfs_document(
        feature_type("a:one") + feature_type("b:two"),
        namespaces=f' xmlns:a="{at_cap}" xmlns:b="{at_cap}x"',
    )
    d = parse_body(body)
    assert found(d, "a:one").namespace == ("a", at_cap)
    # A longer namespace is dropped, and the request names none.
    assert found(d, "b:two").namespace is None
    q = query(
        get_feature_url(
            d,
            WfsResource(type_name="b:two"),
            output_format=None,
            start_index=None,
            count=None,
            srs_name=None,
        )
    )
    assert q["TYPENAMES"] == "b:two" and "NAMESPACES" not in q
    # Dropped as the prefix's first declaration: a later one does not win.
    redeclared = wfs_document(
        feature_type("b:two").replace(
            "<wfs:FeatureType>",
            '<wfs:FeatureType xmlns:b="http://example.org/b">',
        ),
        namespaces=f' xmlns:b="{at_cap}x"',
    )
    assert found(parse_body(redeclared), "b:two").namespace is None


def test_long_namespace_not_copied_into_every_feature_type() -> None:
    uri = "http://example.org/" + "x" * 1_000_000
    types = "".join(feature_type(f"p:t{i}") for i in range(5_000))
    d, seconds = timed_parse(wfs_document(types, namespaces=f' xmlns:p="{uri}"'))
    assert len(d.layers) == 5_000
    assert all(layer.namespace is None for layer in d.layers)
    assert json_size(d) < 2_000_000
    assert seconds < 5


def test_shared_namespace_trips_the_running_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A namespace URI just under the cap, declared once and copied into
    # thousands of feature types: refused while they are built, before the
    # finished description is measured.
    uri = "http://example.org/" + "x" * 3_900
    namespaces = f' xmlns:p="{uri}"'
    types = [feature_type(f"p:t{i}") for i in range(3_000)]
    # Each copy is within the cap: only the copies add up.
    few = parse_body(wfs_document("".join(types[:30]), namespaces=namespaces))
    assert all(layer.namespace == ("p", uri) for layer in few.layers)

    def finished(description: ServiceDescription) -> None:
        raise AssertionError("the finished description was built")

    monkeypatch.setattr(wfs, "check_description_size", finished)
    body = wfs_document("".join(types), namespaces=namespaces)
    start = time.monotonic()
    with pytest.raises(DocumentRefused) as refused:
        parse_body(body)
    assert refused.value.reason == "too_large"
    assert time.monotonic() - start < 5


def test_crs_code_cap() -> None:
    kept = "x" * (CRS_CODE_MAX_CHARS - 5) + ":2154"
    dropped = "x" * (CRS_CODE_MAX_CHARS - 4) + ":2154"
    # Normalised to EPSG:25832, but too long as the service writes it.
    long_urn = "urn:ogc:def:crs:EPSG:" + "9." * 60 + ":25832"
    d = parse_body(
        wfs_document(
            feature_type("a", crs=(kept, dropped, "EPSG:4326"))
            + feature_type("b", crs=(dropped, "EPSG:25833"))
            + feature_type("c", crs=(long_urn,))
        )
    )
    a = found(d, "a")
    assert (a.default_crs, a.crs) == (kept, [kept, "EPSG:4326"])
    # A default code that is dropped leaves no default.
    b = found(d, "b")
    assert (b.default_crs, b.crs) == (None, ["EPSG:25833"])
    c = found(d, "c")
    assert len(long_urn) > CRS_CODE_MAX_CHARS
    assert (c.default_crs, c.crs) == (None, ["EPSG:25832"])


def test_crs_list_cap_keeps_the_srsname_codes() -> None:
    # A copy asks for CRS84, else EPSG:4326, else the default CRS, so those
    # are kept wherever the service lists them, as a WMS layer keeps Web
    # Mercator; the other codes fill the room left, in document order.
    others = [f"EPSG:{2000 + n}" for n in range(40)]
    crs84 = "urn:ogc:def:crs:OGC:1.3:CRS84"
    d = parse_body(
        wfs_document(
            feature_type("a", crs=(*others, crs84, "urn:ogc:def:crs:EPSG::4326"))
            + feature_type("b", crs=others)
            + feature_type("c", crs=("EPSG:25832", "EPSG:4326", *others, "CRS:84"))
        )
    )
    a = found(d, "a")
    assert a.crs == [*others[: CRS_LIST_MAX - 2], crs84, "EPSG:4326"]
    assert a.default_crs == "EPSG:2000"
    assert found(d, "b").crs == others[:CRS_LIST_MAX]
    c = found(d, "c")
    assert c.crs == [
        "EPSG:25832",
        "EPSG:4326",
        *others[: CRS_LIST_MAX - 3],
        "CRS:84",
    ]
    # Only the first CRS84 spelling is kept beyond the cap; the list never
    # grows past it.
    spellings = [f"x{n}:CRS84" for n in range(100)]
    many = parse_body(wfs_document(feature_type("d", crs=("EPSG:25832", *spellings))))
    assert found(many, "d").crs == ["EPSG:25832", *spellings[: CRS_LIST_MAX - 1]]
    # Each code once, whatever its spelling, repeated ones taking no room.
    repeated = (
        ["EPSG:25832", "urn:ogc:def:crs:EPSG::25832"] * 20
        + ["EPSG:4326", "urn:ogc:def:crs:EPSG::4326"] * 20
        + others
    )
    e = found(parse_body(wfs_document(feature_type("e", crs=repeated))), "e")
    assert e.crs == ["EPSG:25832", "EPSG:4326", *others[: CRS_LIST_MAX - 2]]


def test_srs_list_cap_in_1x() -> None:
    others = [f"EPSG:{2000 + n}" for n in range(40)]
    body = fixture("wfs-1.0.0.xml").replace(
        b"<SRS>EPSG:25832</SRS>",
        f"<SRS>{' '.join(others)} CRS:84</SRS>".encode(),
    )
    layer = parse_body(body, "https://geo.example.org/wfs").layers[0]
    assert layer.crs == [*others[: CRS_LIST_MAX - 1], "CRS:84"]
    assert layer.default_crs == "EPSG:2000"


def test_long_crs_list_in_every_feature_type() -> None:
    codes = [f"urn:ogc:def:crs:EPSG::{3000 + n}" for n in range(200)]
    types = "".join(feature_type(f"t{i}", crs=codes) for i in range(1_000))
    d, seconds = timed_parse(wfs_document(types))
    assert all(len(layer.crs) == CRS_LIST_MAX for layer in d.layers)
    assert json_size(d) < 1_000_000
    # Linear in the document: a few seconds even on a busy CI runner (5.9 s
    # seen); a parse that grows with the square of it takes minutes.
    assert seconds < 15


def test_output_formats_cap() -> None:
    # Capped at CRS_LIST_MAX; the first JSON format is kept wherever it is
    # listed, so the copy can still take the JSON path.
    others = [f"format/{n}" for n in range(40)]
    d = parse_body(
        wfs_document(
            feature_type("a"),
            operations=output_formats(*others, "application/geo+json", "json/2"),
        )
    )
    assert d.output_formats == [*others[: CRS_LIST_MAX - 1], "application/geo+json"]
    assert d.json_format == "application/geo+json"
    plain = parse_body(
        wfs_document(feature_type("a"), operations=output_formats(*others))
    )
    assert (plain.output_formats, plain.json_format) == (others[:CRS_LIST_MAX], None)
    # The 1.0 ResultFormat children too.
    children = "".join(f"<F{n}/>" for n in range(40))
    v10 = fixture("wfs-1.0.0.xml").replace(
        b"<GML2/><GML3/><GEOJSON/>", f"{children}<GEOJSON/>".encode()
    )
    d10 = parse_body(v10, "https://geo.example.org/wfs")
    assert d10.output_formats == [
        *(f"F{n}" for n in range(CRS_LIST_MAX - 1)),
        "GEOJSON",
    ]
    assert d10.json_format == "GEOJSON"


def static_body(href: str) -> bytes:
    return fixture("wfs-2.0.0.xml").replace(
        b'xlink:href="https://geo.example.org/geobasis/wfs_alkis?"',
        f'xlink:href="{href}"'.encode(),
    )


def test_get_feature_base_cap() -> None:
    start = "https://geo.example.org/wfs?map="
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    assert parse_body(static_body(at_cap), STATIC).get_map_base == at_cap
    # A longer GetFeature address is not used: requests go to the address.
    # So is one that grows past the cap once its query is encoded again.
    for href in (at_cap + "x", start + "/" * 1_500):
        d = parse_body(static_body(href), STATIC)
        assert d.get_map_base is None, href[:40]
        assert flurstueck_url(d).startswith(f"{STATIC}?SERVICE=WFS&")


def test_long_get_feature_base_in_a_static_file() -> None:
    href = "https://geo.example.org/wfs?map=" + "x" * 1_000_000
    d, seconds = timed_parse(static_body(href), STATIC)
    assert d.get_map_base is None
    assert json_size(d) < 10_000
    assert seconds < 5


def test_address_base_cap() -> None:
    # The address requests are built on when the document names none: the
    # service address, or a static file without a usable GetFeature address.
    start = "https://geo.example.org/wfs?map="
    at_cap = start + "x" * (URL_MAX_CHARS - len(start))
    assert parse("wfs-2.0.0.xml", at_cap).get_map_base is None
    assert flurstueck_url(parse("wfs-2.0.0.xml", at_cap)).startswith(f"{at_cap}&")
    # Short as typed, but each "/" is encoded as "%2F" again.
    expanding = start + "/" * 1_500
    with pytest.raises(ServiceRefused, match="invalid"):
        parse("wfs-2.0.0.xml", expanding)
    static = f"{STATIC}?map={'/' * 1_500}"
    with pytest.raises(ServiceRefused, match="invalid"):
        parse("wfs-2.0.0-no-operations.xml", static)
    # A usable GetFeature address in the document is used instead.
    assert parse("wfs-2.0.0.xml", static).get_map_base == (
        "https://geo.example.org/geobasis/wfs_alkis"
    )


def test_budget_charged_for_every_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    charged: list[str] = []
    real = limits.DescriptionBudget.charge

    def charge(
        self: limits.DescriptionBudget, *texts: str | None, entries: int = 1
    ) -> None:
        charged.extend(text for text in texts if text)
        real(self, *texts, entries=entries)

    monkeypatch.setattr(limits.DescriptionBudget, "charge", charge)
    uri = "http://example.org/shared-namespace"
    types = "".join(
        feature_type(
            f"p:t{n}",
            title="shared title",
            crs=("EPSG:25832", "CRS:84"),
            extra="<wfs:Abstract>shared abstract</wfs:Abstract>",
        )
        for n in range(20)
    )
    parse_body(
        wfs_document(
            types,
            namespaces=f' xmlns:p="{uri}"',
            operations=output_formats("application/json", "text/xml"),
        )
    )
    # What every feature type holds is charged once per feature type, shared
    # or not; the default CRS is held twice, in crs and default_crs.
    for text in (uri, "p", "shared title", "shared abstract", "CRS:84"):
        assert charged.count(text) == 20, text
    assert charged.count("EPSG:25832") == 40
    assert sum(text.startswith("p:t") for text in charged) == 20
    # The output formats are held once by the description, the JSON one again
    # as json_format.
    assert (charged.count("text/xml"), charged.count("application/json")) == (1, 2)


def test_finished_description_size_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    body = fixture("wfs-2.0.0.xml")
    size = json_size(parse_body(body))
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", size)
    parse_body(body)
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", size - 1)
    with pytest.raises(DocumentRefused) as refused:
        parse_body(body)
    assert refused.value.reason == "too_large"
