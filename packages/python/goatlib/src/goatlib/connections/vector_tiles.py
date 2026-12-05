"""Vector tiles: one layer per source layer of a TileJSON, a PMTiles file or
a bare tile template.

The address's shape says how it is read (``registry.kind_of_address`` sends
these addresses here): a path ending in ``.pmtiles`` is a PMTiles file, an
address holding ``{z}``, ``{x}`` and ``{y}`` (or the TMS ``{-y}``) a
template, anything else a TileJSON.

- TileJSON: one document. Source layers from ``vector_layers`` (fields
  included), geometry types from ``tilestats``, the template from
  ``tiles[0]`` (resolved against the TileJSON's address).
- PMTiles: two byte ranges, the header range (``PMTILES_HEADER_BYTES``) and
  then the metadata range the header names (at most
  ``PMTILES_METADATA_MAX``). A file of another tile type is listed once,
  refused ``format``, and so is metadata compressed in a way the standard
  library cannot read (brotli, zstd); neither range is asked for then.
- A template: one sample tile at zoom 14 at (0, 0), the only point known
  without bounds, read by ``mvt.mvt_layers`` (layer names and the first
  feature's geometry type; no field list, ``fields_known`` False). A sample
  answered with 204, 404 or no tile is ``empty``.

A byte range is named in the document URL as a ``RANGE_FRAGMENT`` fragment,
``<address>#range=<start>-<end>``; the adapter protocol stays the one every
kind uses. geoapi's fetch loops (inspect's and its description cache's)
send such a URL as a ``Range`` request without its fragment, and never
leave one to the browser; nothing in goatlib fetches one
(``source.load_description`` reads WFS only). A fetch that ignores the
fragment sends no ``Range`` and gets the whole file with 200, as does a
server that ignores ``Range``: each range is then cut from the body at its
offset, so the read still works for a file within the document size cap and
ends in a refusal past it. PMTiles are drawn through the gateway only, so
``map_request`` gives no template for them.

Documents are read with ``documents.parse_json`` (``check_document``'s size
cap), each field bounded by ``limits``, what each layer holds charged to a
``DescriptionBudget``, and nothing more is asked once the documents fetched
hold more than ``INSPECT_MAX_BYTES``. Standard library, pydantic and
goatlib.connections only.
"""

import math
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Literal
from urllib.parse import urljoin

from pydantic import BaseModel

from goatlib.connections.address import host_of, one_subdomain
from goatlib.connections.documents import (
    DocumentRefused,
    fetch_refusal,
    parse_json,
)
from goatlib.connections.limits import (
    FIELDS_MAX,
    INSPECT_MAX_BYTES,
    MAX_LAYERS,
    NAME_MAX_CHARS,
    URL_MAX_CHARS,
    DescriptionBudget,
    check_description_size,
    fetched_bytes,
)
from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    GeometryType,
    Kind,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.mvt import GZIP_MAGIC, SAMPLE_TILE_MAX, gunzip, mvt_layers
from goatlib.connections.ogc import Bbox, file_stem, http_address, url_hostname
from goatlib.connections.pmtiles_header import (
    COMPRESSION_GZIP,
    COMPRESSION_NONE,
    COMPRESSION_UNKNOWN,
    HEADER_LENGTH,
    PMTILES_HEADER_BYTES,
    PMTILES_METADATA_MAX,
    PmtilesHeader,
    bbox_or_none,
    read_pmtiles_header,
)
from goatlib.connections.resources import LayerResource, VectorTileResource

__all__ = [
    "ADAPTER",
    "PMTILES_HEADER_BYTES",
    "PMTILES_METADATA_MAX",
    "RANGE_FRAGMENT",
    "SAMPLE_TILE_MAX",
    "TILE_MAX",
    "VectorTilesAdapter",
    "tile_of",
]

# A document URL ending in ``#range=<start>-<end>`` asks for those bytes.
RANGE_FRAGMENT = "#range="
# The most bytes one tile the gateway serves may hold.
TILE_MAX = 10 * 2**20
# The zoom level of a template's sample tile.
SAMPLE_ZOOM = 14
# The most bytes PMTiles metadata may hold once decompressed: a small multiple
# of the range read (``PMTILES_METADATA_MAX``), as JSON compresses a few times.
PMTILES_METADATA_JSON_MAX = 8 * PMTILES_METADATA_MAX
# A longer attribution is cut.
ATTRIBUTION_MAX_CHARS = 1024
# The latitude Web Mercator tiles end at.
_MAX_LATITUDE = 85.0511287798066
# Metadata compressions the standard library reads.
_READABLE_COMPRESSIONS = frozenset(
    {COMPRESSION_UNKNOWN, COMPRESSION_NONE, COMPRESSION_GZIP}
)
_GEOMETRY: dict[str, GeometryType] = {
    "point": "point",
    "multipoint": "point",
    "linestring": "line",
    "multilinestring": "line",
    "polygon": "polygon",
    "multipolygon": "polygon",
}
_FRAGMENT_DETAIL = (
    "A tile template cannot hold a fragment (the part after #): remove it."
)
_Shape = Literal["pmtiles", "template", "tilejson"]
_TemplateRefusal = Literal["no_tiles", "format", "grid"]


def tile_of(lon: float, lat: float, z: int) -> tuple[int, int]:
    """The column and row of the Web Mercator tile at zoom ``z`` holding the
    point: ``x = floor((lon + 180) / 360 * 2^z)``, ``y = floor((1 -
    asinh(tan(lat)) / pi) / 2 * 2^z)``, the latitude cut to the grid's
    ±85.0511° and both kept inside it. (0, 0) is ``8192, 8192`` at 14."""
    n = 2**z
    lat = max(-_MAX_LATITUDE, min(_MAX_LATITUDE, lat))
    x = math.floor((lon + 180) / 360 * n)
    y = math.floor((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def _has_tile_placeholders(address: str) -> bool:
    """``{z}``, ``{x}`` and ``{y}``, or the TMS ``{-y}`` (as the XYZ adapter
    reads a template)."""
    return (
        "{z}" in address
        and "{x}" in address
        and ("{y}" in address or "{-y}" in address)
    )


def _shape(address: str) -> _Shape:
    """How the address is read; ``ServiceRefused("invalid")`` for one that
    is not http or https."""
    split = http_address(one_subdomain(address))
    if split.path.lower().endswith(".pmtiles"):
        return "pmtiles"
    if _has_tile_placeholders(address):
        return "template"
    return "tilejson"


def _base(address: str) -> str:
    """The address without its fragment."""
    return address.strip().partition("#")[0]


def _range_url(address: str, start: int, length: int) -> str:
    return f"{_base(address)}{RANGE_FRAGMENT}{start}-{start + length - 1}"


def _head_url(address: str) -> str:
    return _range_url(address, 0, PMTILES_HEADER_BYTES)


def _metadata_url(address: str, header: PmtilesHeader) -> str:
    return _range_url(address, header.metadata_offset, header.metadata_length)


def _range_body(document: FetchedDocument, start: int, length: int) -> bytes | None:
    """The ``length`` bytes from ``start`` in an answer to a range read: the
    body of a 206, cut at ``start`` from any other (a whole file). None when
    the body holds fewer."""
    body = document.body or b""
    chunk = body[:length] if document.status == 206 else body[start : start + length]
    return chunk if len(chunk) == length else None


def _drawable(template: str) -> bool:
    """Whether a tile template can be requested: http or https with a host,
    at most ``URL_MAX_CHARS``, ``{z}``, ``{x}`` and ``{y}`` (or the TMS
    ``{-y}``), no other placeholder but a subdomain one and no fragment (it
    means nothing in a template, and ``RANGE_FRAGMENT`` is the PMTiles range
    reads' alone)."""
    filled = one_subdomain(template)
    if "#" in filled or len(filled) > URL_MAX_CHARS or not host_of(filled):
        return False
    try:
        http_address(filled)
    except ServiceRefused:
        return False
    if not _has_tile_placeholders(filled):
        return False
    rest = filled
    for placeholder in ("{z}", "{x}", "{y}", "{-y}"):
        rest = rest.replace(placeholder, "")
    return "{" not in rest and "}" not in rest


def _sample_url(template: str) -> str:
    """The template's tile at ``SAMPLE_ZOOM`` holding (0, 0); a TMS
    ``{-y}`` gets the row counted from the south (``2^z - 1 - y``)."""
    x, y = tile_of(0.0, 0.0, SAMPLE_ZOOM)
    return (
        one_subdomain(template)
        .replace("{z}", str(SAMPLE_ZOOM))
        .replace("{x}", str(x))
        .replace("{-y}", str(2**SAMPLE_ZOOM - 1 - y))
        .replace("{y}", str(y))
    )


def _first_body(document: FetchedDocument | None) -> bytes:
    """The body of a document, or the refusal its fetch ended in
    (``documents.fetch_refusal``)."""
    refusal = fetch_refusal(document)
    if refusal is not None or document is None or document.body is None:
        raise refusal or ServiceRefused("unreachable")
    return document.body


def _header(document: FetchedDocument | None) -> PmtilesHeader | None:
    """The header the first range read gives; None for one not answered or
    no PMTiles v3 header."""
    try:
        return read_pmtiles_header(_first_body(document))
    except ServiceRefused:
        return None


def _metadata_placed(header: PmtilesHeader) -> bool:
    """Whether the metadata lies after the header and ends below 2^63, so
    no bogus range reaches a request."""
    return (
        header.metadata_offset >= HEADER_LENGTH
        and header.metadata_offset + header.metadata_length < 2**63
    )


def _metadata_wanted(header: PmtilesHeader) -> bool:
    """Whether the metadata range is read: MVT tiles, metadata of 1 to
    ``PMTILES_METADATA_MAX`` bytes placed after the header, in a
    compression the standard library reads."""
    return (
        header.is_mvt
        and 0 < header.metadata_length <= PMTILES_METADATA_MAX
        and _metadata_placed(header)
        and header.internal_compression in _READABLE_COMPRESSIONS
    )


def _wanted(address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
    """The documents still missing for a whole read (``documents`` without
    the read budget)."""
    shape = _shape(address)
    if shape == "tilejson":
        wanted = [_base(address)]
    elif shape == "template":
        template = address.strip()
        wanted = [_sample_url(template)] if _drawable(template) else []
    else:
        head_url = _head_url(address)
        if head_url not in have:
            return [head_url]
        header = _header(have[head_url])
        if header is None or not _metadata_wanted(header):
            return []
        wanted = [_metadata_url(address, header)]
    return [url for url in wanted if url not in have]


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _objects(value: Any) -> list[dict[str, Any]]:
    """The objects of a JSON list, at most ``MAX_LAYERS`` entries
    (``DocumentRefused("too_large")`` for more)."""
    if not isinstance(value, list):
        return []
    if len(value) > MAX_LAYERS:
        raise DocumentRefused("too_large")
    return [entry for entry in value if isinstance(entry, dict)]


def _text(value: Any, limit: int | None = NAME_MAX_CHARS) -> str | None:
    """A non-blank string, stripped, cut to ``limit`` characters."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    return text[:limit] if limit is not None else text


def _name(value: Any) -> str | None:
    """An identifier of 1 to ``NAME_MAX_CHARS`` characters."""
    if not isinstance(value, str) or not value or len(value) > NAME_MAX_CHARS:
        return None
    return value


def _zoom(value: Any) -> int | None:
    """A zoom level of 0 to 30."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value != math.floor(value) or not 0 <= value <= 30:
        return None
    return int(value)


def _bounds(value: Any) -> Bbox | None:
    """Four numbers ``pmtiles_header.bbox_or_none`` accepts."""
    if not isinstance(value, list) or len(value) != 4:
        return None
    if not all(
        isinstance(number, int | float) and not isinstance(number, bool)
        for number in value
    ):
        return None
    west, south, east, north = (float(number) for number in value)
    return bbox_or_none(west, south, east, north)


def _fields(value: Any) -> dict[str, str]:
    """A source layer's fields, name to type as the metadata names it
    (``unknown`` when it names none), at most ``FIELDS_MAX``; a name longer
    than ``NAME_MAX_CHARS`` is skipped, a type cut to it."""
    fields: dict[str, str] = {}
    for name, kind in _object(value).items():
        if len(fields) == FIELDS_MAX:
            break
        if _name(name) is not None:
            fields[name] = _text(kind) or "unknown"
    return fields


def _geometries(tilestats: Any) -> dict[str, GeometryType]:
    """The geometry type ``tilestats`` names per layer, the first entry of
    each layer winning."""
    found: dict[str, GeometryType] = {}
    for entry in _objects(_object(tilestats).get("layers")):
        name, kind = entry.get("layer"), entry.get("geometry")
        if isinstance(name, str) and isinstance(kind, str):
            geometry = _GEOMETRY.get(kind.strip().lower())
            if geometry is not None:
                found.setdefault(name, geometry)
    return found


def _source_layers(
    entries: list[dict[str, Any]],
    geometries: Mapping[str, GeometryType],
    *,
    bbox: Bbox | None,
    minzoom: int | None,
    maxzoom: int | None,
    refusal: Refusal | None,
    budget: DescriptionBudget,
) -> list[ServiceLayer]:
    """One layer per ``vector_layers`` entry with an id, the first of each."""
    layers: dict[str, ServiceLayer] = {}
    for entry in entries:
        name = _name(entry.get("id"))
        if name is None or name in layers:
            continue
        abstract = _text(entry.get("description"), None)
        fields = _fields(entry.get("fields"))
        budget.charge(name, name, abstract)
        budget.charge(*fields, *fields.values(), entries=0)
        layer_min, layer_max = _zoom(entry.get("minzoom")), _zoom(entry.get("maxzoom"))
        layers[name] = ServiceLayer(
            name=name,
            title=name,
            abstract=abstract,
            bbox=bbox,
            refusal=refusal,
            geometry_type=geometries.get(name),
            fields=fields,
            minzoom=layer_min if layer_min is not None else minzoom,
            maxzoom=layer_max if layer_max is not None else maxzoom,
        )
    return list(layers.values())


def _refused_layer(
    name: str, bbox: Bbox | None, budget: DescriptionBudget
) -> ServiceLayer:
    """A tileset GOAT cannot draw, listed once."""
    budget.charge(name, name)
    return ServiceLayer(
        name=name, title=name, bbox=bbox, refusal=Refusal(reason="format")
    )


def _description(address: str, title: str, **fields: Any) -> ServiceDescription:
    return ServiceDescription(
        kind="vector_tiles",
        address=_base(address),
        title=title,
        multiple=True,
        mode="live",
        direct=False,
        **fields,
    )


def _tiles_template(
    tilejson: dict[str, Any], url: str
) -> tuple[str | None, _TemplateRefusal | None]:
    """The template of ``tiles[0]`` resolved against the TileJSON's address
    and the reason its layers are refused: ``no_tiles`` without one,
    ``format`` for one that cannot be requested, ``grid`` for TMS rows."""
    tiles = tilejson["tiles"]
    if not tiles:
        return None, "no_tiles"
    first = tiles[0]
    if not isinstance(first, str) or not first.strip():
        return None, "format"
    # A fragment means nothing in a tile template and would read as a range.
    template = urljoin(url, first.strip()).partition("#")[0]
    if not template.lower().startswith(("http://", "https://")) or not _drawable(
        template
    ):
        return None, "format"
    if tilejson.get("scheme") == "tms":
        return None, "grid"
    return template, None


def _parse_tilejson(
    address: str, documents: Mapping[str, FetchedDocument], budget: DescriptionBudget
) -> ServiceDescription:
    url = _base(address)
    value = parse_json(_first_body(documents.get(url)))
    if not isinstance(value, dict) or not isinstance(value.get("tiles"), list):
        raise ServiceRefused("unrecognised")
    title = _text(value.get("name")) or url_hostname(http_address(url))
    template, reason = _tiles_template(value, url)
    refusal = Refusal(reason=reason) if reason is not None else None
    bbox = _bounds(value.get("bounds"))
    minzoom, maxzoom = _zoom(value.get("minzoom")), _zoom(value.get("maxzoom"))
    entries = _objects(value.get("vector_layers"))
    if entries:
        layers = _source_layers(
            entries,
            _geometries(value.get("tilestats")),
            bbox=bbox,
            minzoom=minzoom,
            maxzoom=maxzoom,
            refusal=refusal,
            budget=budget,
        )
    else:
        # No source layers named: a raster TileJSON, or one GOAT cannot read.
        layers = [_refused_layer(title, bbox, budget)]
        template = None
    if not layers:
        raise ServiceRefused("empty")
    return _description(
        address,
        title,
        version=_text(value.get("tilejson"), 32),
        layers=layers,
        tile_format="mvt",
        tile_template=template,
        minzoom=minzoom,
        maxzoom=maxzoom,
        attribution=_text(value.get("attribution"), ATTRIBUTION_MAX_CHARS),
    )


def _metadata(
    header: PmtilesHeader, document: FetchedDocument | None
) -> dict[str, Any]:
    """The metadata object the second range read gives; one converted from
    MBTiles keeps its layers in a ``json`` string, which is merged in.
    ``ServiceRefused("unrecognised")`` for a body holding less than the
    range."""
    _first_body(document)
    raw = None
    if document is not None:
        raw = _range_body(document, header.metadata_offset, header.metadata_length)
    if raw is None:
        raise ServiceRefused("unrecognised")
    if raw[: len(GZIP_MAGIC)] == GZIP_MAGIC or (
        header.internal_compression == COMPRESSION_GZIP
    ):
        raw = gunzip(raw, PMTILES_METADATA_JSON_MAX)
    metadata = _object(parse_json(raw))
    nested = metadata.get("json")
    if "vector_layers" not in metadata and isinstance(nested, str):
        metadata = {**metadata, **_object(parse_json(nested.encode()))}
    return metadata


def _parse_pmtiles(
    address: str, documents: Mapping[str, FetchedDocument], budget: DescriptionBudget
) -> ServiceDescription:
    header = read_pmtiles_header(_first_body(documents.get(_head_url(address))))
    stem = file_stem(http_address(_base(address)))[:NAME_MAX_CHARS]
    common: dict[str, Any] = {
        "version": str(header.spec_version),
        "tile_format": "pmtiles",
        "minzoom": _zoom(header.min_zoom),
        "maxzoom": _zoom(header.max_zoom),
    }
    if not header.is_mvt or header.internal_compression not in _READABLE_COMPRESSIONS:
        layer = _refused_layer(stem, header.bounds, budget)
        return _description(address, stem, layers=[layer], **common)
    if header.metadata_length > PMTILES_METADATA_MAX:
        raise DocumentRefused("too_large")
    if header.metadata_length == 0:
        raise ServiceRefused("empty")
    if not _metadata_placed(header):
        raise ServiceRefused("unrecognised")
    metadata = _metadata(header, documents.get(_metadata_url(address, header)))
    entries = _objects(metadata.get("vector_layers"))
    layers = _source_layers(
        entries,
        _geometries(metadata.get("tilestats")),
        bbox=header.bounds,
        minzoom=common["minzoom"],
        maxzoom=common["maxzoom"],
        refusal=None,
        budget=budget,
    )
    if not layers:
        raise ServiceRefused("empty")
    return _description(
        address,
        _text(metadata.get("name")) or stem,
        layers=layers,
        attribution=_text(metadata.get("attribution"), ATTRIBUTION_MAX_CHARS),
        **common,
    )


def _parse_template(
    address: str, documents: Mapping[str, FetchedDocument], budget: DescriptionBudget
) -> ServiceDescription:
    template = address.strip()
    if "#" in template:
        raise ServiceRefused("invalid", detail=_FRAGMENT_DETAIL)
    if not _drawable(template):
        raise ServiceRefused("unrecognised")
    sample = documents.get(_sample_url(template))
    if sample is not None and sample.failure is None and sample.status in (204, 404):
        raise ServiceRefused("empty")
    body = _first_body(sample)
    found = mvt_layers(body) if body else []
    if not found:
        raise ServiceRefused("empty")
    layers = []
    for name, geometry in found:
        budget.charge(name, name)
        layers.append(
            ServiceLayer(
                name=name, title=name, geometry_type=geometry, fields_known=False
            )
        )
    try:
        title = url_hostname(http_address(template))
    except ServiceRefused:
        title = url_hostname(http_address(one_subdomain(template)))
    return _description(
        address, title, layers=layers, tile_format="mvt", tile_template=template
    )


class VectorTilesAdapter:
    kind: ClassVar[Kind] = "vector_tiles"
    resource_model: ClassVar[type[BaseModel]] = VectorTileResource

    def detect(self, address: str) -> ServiceDescription | None:
        """None: vector tiles are always read from a document, a range or a
        sample tile."""
        return None

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        """The TileJSON; or the PMTiles header range, then the metadata range
        (``<address>#range=<start>-<end>``) for MVT tiles with metadata the
        standard library reads; or a template's sample tile. A failed or
        unreadable earlier document asks for nothing more: ``parse``
        refuses. Nothing once the documents fetched hold more than
        ``INSPECT_MAX_BYTES``."""
        if fetched_bytes(have) > INSPECT_MAX_BYTES:
            return []
        return _wanted(address, have)

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The source layers the documents name.

        ``ServiceRefused``: a failed first document as
        ``documents.fetch_refusal`` reads it (``refused_address``,
        ``refused_sign_in``, ``unreachable``), ``unrecognised`` for a TileJSON
        that is not JSON or has no ``tiles`` list, a file that is no PMTiles
        v3, metadata cut short or placed inside the header, a template that
        cannot be requested and a sample that is no vector tile; ``empty``
        for metadata naming no source layer, and a sample answered with 204,
        404, nothing or no layer; ``invalid`` for a template holding a
        fragment. ``DocumentRefused("too_large")`` for metadata past
        ``PMTILES_METADATA_MAX`` (or ``PMTILES_METADATA_JSON_MAX`` once
        decompressed), a sample past ``SAMPLE_TILE_MAX``, a read cut short
        at ``INSPECT_MAX_BYTES``, past ``MAX_LAYERS`` or the
        ``DescriptionBudget`` and for a description that fails
        ``check_description_size``.
        """
        if fetched_bytes(documents) > INSPECT_MAX_BYTES and _wanted(address, documents):
            raise DocumentRefused("too_large")
        budget = DescriptionBudget()
        shape = _shape(address)
        if shape == "tilejson":
            description = _parse_tilejson(address, documents, budget)
        elif shape == "pmtiles":
            description = _parse_pmtiles(address, documents, budget)
        else:
            description = _parse_template(address, documents, budget)
        check_description_size(description)
        return description

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        """The first named source layer."""
        if not names:
            raise ValueError("a vector tiles resource names one source layer")
        if description.layer(names[0]) is None:
            raise ValueError("the service lists no such source layer")
        return VectorTileResource(source_layer=names[0])

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """The tileset's template: as written for the browser, with one
        subdomain (``one_subdomain``) for the gateway. None for another
        resource, a source layer the service does not list or refuses, a
        PMTiles file (the gateway reads it by range) and for server delivery
        on another host than ``connection_host`` (or without one). A TMS
        ``{-y}`` stays for whoever fills the template, as for XYZ."""
        if not isinstance(resource, VectorTileResource):
            return None
        layer = description.layer(resource.source_layer)
        template = description.tile_template
        if layer is None or layer.refusal is not None or template is None:
            return None
        if delivery == "browser":
            return MapRequest(template=template)
        template = one_subdomain(template)
        if connection_host is None or host_of(template) != connection_host:
            return None
        return MapRequest(template=template)


ADAPTER = VectorTilesAdapter()
