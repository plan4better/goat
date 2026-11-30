"""Cases the live comparison of milestone 1b found
(``scripts/compare_live_capabilities.py``): layers in use today for which the
engine builds no request where the layer draws, or another one.

Each layer is read the way the backfill reads it: the kind is its
``data_type``, the address its ``url``, the resource ``resource_from_legacy``.
Hosts are example.org and names neutral; each test states the template
expected.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from goatlib.connections.inspect import MAX_ROUNDS, Described, inspect_step, resolve
from goatlib.connections.model import FetchedDocument, Kind, ServiceRefused
from goatlib.connections.resources import resource_from_legacy

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"


def _built_template(
    kind: Kind,
    url: str,
    other_properties: Mapping[str, Any],
    documents: Mapping[str, bytes],
) -> str | None:
    """The template the engine builds for a stored layer in browser
    delivery; None when it builds none or refuses the service. A document
    not in ``documents`` is answered with HTTP 400, as the live server
    answered the request the engine asked for."""
    fetched: dict[str, FetchedDocument] = {}
    for _ in range(MAX_ROUNDS):
        try:
            step = inspect_step(url, kind=kind, documents=fetched)
        except ServiceRefused:
            return None
        if isinstance(step, Described):
            resource = resource_from_legacy(kind, url, other_properties)
            request = resolve(
                step.description, resource, delivery="browser", connection_host=None
            )
            return None if request is None else request.template
        for wanted in step.urls:
            body = documents.get(wanted)
            fetched[wanted] = (
                FetchedDocument(url=wanted, status=400)
                if body is None
                else FetchedDocument(url=wanted, status=200, body=body)
            )
    return None


def test_stored_wmts_tile_template_draws_as_today() -> None:
    # Every WMTS layer in use stores only the z/x/y template the web built
    # from the service's ResourceURL, and no capabilities address. Asked as
    # a WMTS, the engine takes such a template as the layer itself, as it
    # takes a REST template, and draws it as stored, whatever layer the
    # stored resource names.
    template = (
        "https://tiles.example.org/wmts/1.0.0/roads/default/"
        "GLOBAL_WEBMERCATOR/{z}/{y}/{x}.png"
    )
    built = _built_template("wmts", template, {"layers": ["roads"]}, documents={})
    assert built == template


def test_static_file_with_a_pasted_getmap_is_read_without_its_parameters() -> None:
    # A WMS layer whose GetMap template was built on a static capabilities
    # file. The server answers the file with the template's parameters still
    # on it with HTTP 400; the file alone is answered.
    #
    # Expected: the file is read without the pasted request's parameters, as
    # a pasted request on any other address is reduced. The template is then
    # built on the GetMap address the file names, as for any static
    # capabilities file. Today's stored template asks the static file
    # itself, so it is not the expected one here.
    stored = (
        "https://geo.example.org/caps/wms-live-1.xml?bbox={bbox-epsg-3857}"
        "&service=WMS&REQUEST=GetMap&layers=ortho&FORMAT=image/png"
        "&TRANSPARENT=true&WIDTH=256&HEIGHT=256&SRS=EPSG:3857&CRS=EPSG:3857"
        "&VERSION=1.3.0&STYLES=normal&DPI=90&MAP_RESOLUTION=90"
        "&FORMAT_OPTIONS=dpi:90"
    )
    documents = {
        "https://geo.example.org/caps/wms-live-1.xml": (
            FIXTURES / "wms-live-1.xml"
        ).read_bytes()
    }
    # 512 px images, as every template built now asks for.
    expected = (
        "https://geo.example.org/raster/wms?bbox={bbox-epsg-3857}"
        "&service=WMS&REQUEST=GetMap&layers=ortho&FORMAT=image/png"
        "&TRANSPARENT=true&WIDTH=512&HEIGHT=512&SRS=EPSG:3857&CRS=EPSG:3857"
        "&VERSION=1.3.0&STYLES=normal&DPI=90&MAP_RESOLUTION=90"
        "&FORMAT_OPTIONS=dpi:90"
    )
    assert _built_template("wms", stored, {"layers": ["ortho"]}, documents) == expected
