"""The capabilities documents the adapter tests read.

Copies of the web's fixtures with every host rewritten to example.org, plus
the WFS documents the copy tests need. The XML here is trusted test data, so
the standard library parses it directly.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"

_HOST = re.compile(rb"https?://([^/\s\"'<>?#:]+)", re.IGNORECASE)
# Namespace and schema URIs, the only hosts besides the placeholders.
_ALLOWED = ("example.org", "opengis.net", "w3.org")


def _is_allowed(host: str) -> bool:
    return any(host == allowed or host.endswith("." + allowed) for allowed in _ALLOWED)


def test_fixtures_use_example_hosts() -> None:
    files = sorted(path for path in FIXTURES.rglob("*") if path.is_file())
    assert any(path.name == "wms-1.3.0.xml" for path in files)
    for path in files:
        hosts = {match.decode().lower() for match in _HOST.findall(path.read_bytes())}
        assert all(_is_allowed(host) for host in hosts), (path.name, hosts)


def test_web_fixtures_copied() -> None:
    names = {path.name for path in FIXTURES.glob("*.xml")}
    assert {
        "wfs-1.1.0.xml",
        "wfs-2.0.0.xml",
        "wfs-2.0.0-no-operations.xml",
        "wms-1.3.0.xml",
        "wmts-1.0.0.xml",
        "wmts-geowebcache.xml",
        "wmts-qgis-server.xml",
    } <= names


def _feature_types(root: ET.Element) -> dict[str | None, list[str | None]]:
    return {
        feature_type.findtext("{*}Name"): [
            crs.text for crs in feature_type.findall("{*}OtherCRS")
        ]
        for feature_type in root.iterfind(".//{*}FeatureType")
    }


def _output_formats(root: ET.Element) -> list[str | None]:
    path = "{*}OperationsMetadata/{*}Operation[@name='GetFeature']/{*}Parameter[@name='outputFormat']"
    return [
        value.text
        for parameter in root.findall(path)
        for value in parameter.iterfind(".//{*}Value")
    ]


def test_wfs_fixture_set() -> None:
    plain_body = (FIXTURES / "wfs-2.0.0-no-operations.xml").read_bytes()
    plain = ET.fromstring(plain_body)
    assert plain.find("{*}OperationsMetadata") is None
    assert _feature_types(plain) == {"ave:Flurstueck": [], "ave:GebaeudeBauwerk": []}

    body = (FIXTURES / "wfs-2.0.0.xml").read_bytes()
    root = ET.fromstring(body)
    # ElementTree drops namespace declarations, so the bytes are checked.
    assert b'xmlns:ave="http://example.org/ave"' in body
    assert _feature_types(root) == {
        "ave:Flurstueck": ["urn:ogc:def:crs:EPSG::4326"],
        "ave:GebaeudeBauwerk": [],
    }
    paging = root.find(
        "{*}OperationsMetadata/{*}Constraint[@name='ImplementsResultPaging']"
    )
    assert paging is not None and paging.findtext("{*}DefaultValue") == "TRUE"
    assert b"CountDefault" not in body
    assert _output_formats(root) == [
        "application/gml+xml; version=3.2",
        "application/json",
    ]

    v11_body = (FIXTURES / "wfs-1.1.0.xml").read_bytes()
    v11 = ET.fromstring(v11_body)
    assert _output_formats(v11) == ["text/xml; subtype=gml/3.1.1"]
    assert (
        b"ImplementsResultPaging" not in v11_body
        and b"DefaultMaxFeatures" not in v11_body
    )
    assert [
        feature_type.findtext("{*}Name")
        for feature_type in v11.iterfind(".//{*}FeatureType")
    ] == ["app:baeume"]
