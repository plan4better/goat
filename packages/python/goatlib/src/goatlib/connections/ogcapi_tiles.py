"""OGC API Tiles: the vector tilesets of an OGC API's collections, one layer
per source layer.

An OGC API is read from its root (the landing page; an address ending in
``/collections`` is read from the root above it): the landing page, the
conformance classes and the collections, then the tilesets list of every
collection that links vector tilesets, and, only for a WebMercatorQuad
vector tileset whose list entry names no source layers, that tileset's own
metadata. Every request is built on the root as the address names it, its
own query parameters kept and ``f=json`` set, never on a link the documents
name, so every document is asked from the address's host. Three rounds at
most, the most ``inspect.MAX_ROUNDS`` allows.

Only WebMercatorQuad vector tiles are drawn. Per collection the
WebMercatorQuad vector tileset gives the layers (``<collection>/<source
layer>``); without one, the source layers of a vector tileset in another
tile matrix set are listed refused ``projection``, and a collection with map
tilesets only is listed once, refused ``format``: a collection linking only
map tilesets (served at ``.../map/tiles``) without any request, one whose
``.../tiles`` names map tilesets only after reading it. The read stops at
``limits.INSPECT_MAX_BYTES`` fetched; a read cut short is refused as too
large. The template the tiles are loaded from is the tileset's ``item``
link; ``map_request`` turns its ``{tileMatrix}``, ``{tileRow}`` and
``{tileCol}`` into ``{z}``, ``{y}`` and ``{x}``.

Documents are read with ``documents.parse_json`` (``check_document``'s size
cap), each field bounded by ``limits`` and what each layer holds charged to
a ``DescriptionBudget`` as it is built. Standard library, pydantic and
goatlib.connections only.
"""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal
from urllib.parse import parse_qsl, quote, urljoin, urlsplit, urlunsplit

from pydantic import BaseModel

from goatlib.connections.address import host_of
from goatlib.connections.documents import (
    DocumentRefused,
    fetch_refusal,
    parse_json,
)
from goatlib.connections.limits import (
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
from goatlib.connections.ogc import (
    Bbox,
    encode_query,
    finite_number,
    http_address,
    url_hostname,
)
from goatlib.connections.resources import LayerResource, OgcApiTilesResource

WEB_MERCATOR_QUAD = "WebMercatorQuad"
# The most collections whose vector tilesets are asked for; a service with
# more is refused as too large rather than shown in part.
TILESET_LISTS_MAX = 40
# The most fields a source layer keeps, the first ones its schema lists.
FIELDS_MAX = 256

# Link relations, by their last path segment: the OGC URI
# (``http://www.opengis.net/def/rel/ogc/1.0/tilesets-vector``) or the bare
# name. ``tiles`` is the drafts' name for the tilesets at ``.../tiles``.
_VECTOR_RELS = frozenset({"tilesets-vector", "tiles"})
_MAP_REL = "tilesets-map"
_TEMPLATE_PLACEHOLDERS = {
    "{tileMatrix}": "{z}",
    "{tileRow}": "{y}",
    "{tileCol}": "{x}",
}
_MVT_TYPES = ("mapbox-vector-tile", "protobuf", "mvt")
_GEOMETRY: dict[str, GeometryType] = {
    "point": "point",
    "points": "point",
    "multipoint": "point",
    "line": "line",
    "lines": "line",
    "linestring": "line",
    "multilinestring": "line",
    "polygon": "polygon",
    "polygons": "polygon",
    "multipolygon": "polygon",
}
_DIMENSION: dict[int, GeometryType] = {0: "point", 1: "line", 2: "polygon"}
_DataType = Literal["vector", "map", "other"]


@dataclass(frozen=True)
class OgcApi:
    """An OGC API root: its address without query, and the query parameters
    the address carries (``f`` left out), which every request keeps."""

    base: str
    pairs: tuple[tuple[str, str], ...]

    @property
    def address(self) -> str:
        """The root as the description names it."""
        query = encode_query(self.pairs)
        return f"{self.base}?{query}" if query else self.base

    def url(self, path: str = "") -> str:
        """The JSON form of the document at ``path`` under the root."""
        return f"{self.base}{path}?{encode_query([*self.pairs, ('f', 'json')])}"


def ogc_api(address: str) -> OgcApi:
    """The root an address names: a trailing ``/`` and a final
    ``/collections`` left out, the fragment dropped, the query parameters
    kept but ``f``. ``ServiceRefused("invalid")`` for an address that is not
    http or https."""
    split = http_address(address)
    path = split.path.rstrip("/")
    if path.lower().endswith("/collections"):
        path = path[: -len("/collections")]
    pairs = tuple(
        (name, value)
        for name, value in parse_qsl(split.query, keep_blank_values=True)
        if name.lower() != "f"
    )
    return OgcApi(urlunsplit((split.scheme, split.netloc, path, "", "")), pairs)


def landing_url(address: str) -> str:
    """Where the landing page of the OGC API at this address is read."""
    return ogc_api(address).url()


def _segment(text: str) -> str:
    """An identifier as one path segment."""
    return quote(text, safe=":@!$'()*+,;=")


def _answered(document: FetchedDocument | None) -> bool:
    """Whether the request was answered with a body and a status below 400."""
    return (
        document is not None
        and document.failure is None
        and document.body is not None
        and (document.status or 200) < 400
    )


def _json(document: FetchedDocument | None) -> Any:
    """The JSON value of an answered document, None for one not answered;
    ``ServiceRefused("unrecognised")`` for one that is not JSON,
    ``DocumentRefused`` past the size cap."""
    if document is None or not _answered(document) or document.body is None:
        return None
    return parse_json(document.body)


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _objects(value: Any) -> list[dict[str, Any]]:
    """The objects of a JSON list, at most ``MAX_LAYERS`` of them
    (``DocumentRefused("too_large")`` for more entries)."""
    if not isinstance(value, list):
        return []
    if len(value) > MAX_LAYERS:
        raise DocumentRefused("too_large")
    return [entry for entry in value if isinstance(entry, dict)]


def _text(value: Any, cut: bool = True) -> str | None:
    """A non-blank string, stripped, cut to ``NAME_MAX_CHARS`` when ``cut``."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    return text[:NAME_MAX_CHARS] if cut else text


def _name(value: Any) -> str | None:
    """An identifier of at most ``NAME_MAX_CHARS``; None for any other."""
    if not isinstance(value, str) or not value or len(value) > NAME_MAX_CHARS:
        return None
    return value


def _rel(link: dict[str, Any]) -> str:
    rel = link.get("rel")
    return rel.rstrip("/").rpartition("/")[2] if isinstance(rel, str) else ""


def is_landing(document: FetchedDocument | None) -> bool:
    """Whether the document is an OGC API landing page: JSON with links of
    the relations ``conformance`` and ``data`` (by name or OGC URI). Never
    raises: a document refused or not JSON is no landing page."""
    try:
        value = _json(document)
    except (ServiceRefused, DocumentRefused):
        return False
    rels = {_rel(link) for link in _objects(_object(value).get("links"))}
    return {"conformance", "data"} <= rels


@dataclass(frozen=True)
class _Collection:
    id: str
    title: str
    bbox: Bbox | None
    # Linking map tilesets only (relation ``tilesets-map``; the standard's
    # example path is ``.../map/tiles``, vector tilesets ``.../tiles``): the
    # relation alone says GOAT cannot draw them, so nothing is asked and the
    # collection is listed once, refused ``format``.
    map_only: bool = False


def _bbox(collection: dict[str, Any]) -> Bbox | None:
    """The collection's first spatial extent when it is four finite numbers
    inside the WGS84 ranges."""
    boxes = _object(_object(collection.get("extent")).get("spatial")).get("bbox")
    if not isinstance(boxes, list) or not boxes or not isinstance(boxes[0], list):
        return None
    numbers = [
        float(value)
        for value in boxes[0]
        if isinstance(value, int | float) and not isinstance(value, bool)
    ]
    if len(numbers) != 4 or not all(math.isfinite(number) for number in numbers):
        return None
    west, south, east, north = numbers
    if max(abs(west), abs(east)) > 180 or max(abs(south), abs(north)) > 90:
        return None
    return (west, south, east, north)


def _tiled_collections(value: Any) -> list[_Collection]:
    """The collections whose links name vector or map tilesets, in order;
    ``DocumentRefused("too_large")`` past ``TILESET_LISTS_MAX`` of them with
    vector tilesets or ``MAX_LAYERS`` collections."""
    found: list[_Collection] = []
    asked = 0
    for entry in _objects(_object(value).get("collections")):
        collection_id = _name(entry.get("id"))
        if collection_id is None:
            continue
        rels = {_rel(link) for link in _objects(entry.get("links"))}
        vector = bool(rels & _VECTOR_RELS)
        if not vector and _MAP_REL not in rels:
            continue
        found.append(
            _Collection(
                collection_id,
                _text(entry.get("title")) or collection_id,
                _bbox(entry),
                map_only=not vector,
            )
        )
        asked += vector
        if asked > TILESET_LISTS_MAX:
            raise DocumentRefused("too_large")
    return found


def _tiles_url(api: OgcApi, collection: str) -> str:
    return api.url(f"/collections/{_segment(collection)}/tiles")


def _metadata_url(api: OgcApi, collection: str, tileset: str) -> str:
    return api.url(f"/collections/{_segment(collection)}/tiles/{_segment(tileset)}")


def _tileset_id(tileset: dict[str, Any]) -> str | None:
    """The tile matrix set's id: ``tileMatrixSetId``, else the last path
    segment of ``tileMatrixSetURI`` or of the ``tiling-scheme`` link."""
    named = _name(tileset.get("tileMatrixSetId"))
    if named is not None:
        return named
    uris = [tileset.get("tileMatrixSetURI")]
    uris += [
        link.get("href")
        for link in _objects(tileset.get("links"))
        if _rel(link) == "tiling-scheme"
    ]
    for uri in uris:
        if isinstance(uri, str) and uri.strip():
            path = urlsplit(uri.strip()).path.rstrip("/")
            found = _name(path.rpartition("/")[2])
            if found is not None:
                return found
    return None


def _data_type(tileset: dict[str, Any]) -> _DataType:
    kind = tileset.get("dataType")
    if kind == "vector":
        return "vector"
    return "map" if kind in ("map", "coverage") else "other"


@dataclass(frozen=True)
class _Chosen:
    """The tileset a collection is listed from, and how it is refused."""

    tileset: dict[str, Any]
    tms: str
    refusal: Literal["projection", "format"] | None


def _choose(listing: Any) -> _Chosen | None:
    """The WebMercatorQuad vector tileset, else the first vector tileset of
    another tile matrix set (``projection``), else the first map tileset
    (``format``); None without any."""
    tilesets = [
        (tileset, tms)
        for tileset in _objects(_object(listing).get("tilesets"))
        if (tms := _tileset_id(tileset)) is not None
    ]
    vector = [entry for entry in tilesets if _data_type(entry[0]) == "vector"]
    for tileset, tms in vector:
        # By id only in 2a: a set named otherwise (EPSG:3857, EPSG:900913)
        # is refused even when its URI is OGC's WebMercatorQuad.
        if tms == WEB_MERCATOR_QUAD:
            return _Chosen(tileset, tms, None)
    if vector:
        return _Chosen(*vector[0], "projection")
    maps = [entry for entry in tilesets if _data_type(entry[0]) == "map"]
    return _Chosen(*maps[0], "format") if maps else None


def _template(tileset: dict[str, Any], listing_url: str) -> tuple[str | None, bool]:
    """The tiles template of the tileset's MVT ``item`` link, resolved
    against the list it came from, and whether it can be drawn: (None, True)
    without an ``item`` link, (template or None, False) for one that is no
    MVT, not http or https, longer than ``URL_MAX_CHARS`` once mapped, or
    holding another placeholder."""
    items = [
        link
        for link in _objects(tileset.get("links"))
        if _rel(link) == "item" and isinstance(link.get("href"), str)
    ]
    if not items:
        return None, True
    mvt = [
        link
        for link in items
        if any(name in str(link.get("type", "")).lower() for name in _MVT_TYPES)
    ]
    if not mvt:
        return None, False
    template = urljoin(listing_url, mvt[0]["href"].strip())
    mapped = _mapped(template)
    if (
        len(mapped) > URL_MAX_CHARS
        or not template.lower().startswith(("http://", "https://"))
        or not host_of(mapped)
    ):
        return None, False
    rest = mapped
    for placeholder in ("{z}", "{y}", "{x}"):
        if placeholder not in rest:
            return None, False
        rest = rest.replace(placeholder, "")
    if "{" in rest or "}" in rest:
        return None, False
    return template, True


def _mapped(template: str) -> str:
    for placeholder, standard in _TEMPLATE_PLACEHOLDERS.items():
        template = template.replace(placeholder, standard)
    return template


def _zoom(value: Any) -> int | None:
    """A tile matrix id read as a zoom level (0 to 30)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number: float | None = float(value)
    elif isinstance(value, str):
        number = finite_number(value.strip())
    else:
        return None
    if number is None or number != math.floor(number) or not 0 <= number <= 30:
        return None
    return int(number)


def _limits_zooms(tileset: dict[str, Any]) -> tuple[int | None, int | None]:
    zooms = [
        zoom
        for entry in _objects(tileset.get("tileMatrixSetLimits"))
        if (zoom := _zoom(entry.get("tileMatrix"))) is not None
    ]
    return (min(zooms), max(zooms)) if zooms else (None, None)


def _geometry(layer: dict[str, Any]) -> GeometryType | None:
    kind = layer.get("geometryType")
    if isinstance(kind, str) and kind.strip().lower() in _GEOMETRY:
        return _GEOMETRY[kind.strip().lower()]
    dimension = layer.get("geometryDimension")
    if isinstance(dimension, int) and not isinstance(dimension, bool):
        return _DIMENSION.get(dimension)
    return None


def _field_type(schema: Any) -> str:
    """A property's JSON schema type as written, the first that is not
    ``null`` when it lists several; ``unknown`` without one."""
    kind = _object(schema).get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if isinstance(k, str) and k != "null"), None)
    return _text(kind) or "unknown"


def _fields(layer: dict[str, Any]) -> tuple[dict[str, str], bool]:
    """The fields the layer's ``propertiesSchema`` names, at most
    ``FIELDS_MAX``, a name longer than ``NAME_MAX_CHARS`` skipped; and
    whether it names any schema at all."""
    schema = layer.get("propertiesSchema")
    properties = _object(schema).get("properties")
    if not isinstance(properties, dict):
        return {}, False
    fields: dict[str, str] = {}
    for name, value in properties.items():
        if len(fields) == FIELDS_MAX:
            break
        if _name(name) is not None:
            fields[name] = _field_type(value)
    return fields, True


def _source_layers(
    collection: _Collection,
    chosen: _Chosen,
    entries: list[dict[str, Any]],
    template: str | None,
    template_ok: bool,
    budget: DescriptionBudget,
) -> Iterator[ServiceLayer]:
    """One layer per source layer the tileset names, refused as the tileset
    is, or ``no_tiles`` / ``format`` for a template that cannot be drawn."""
    reason = chosen.refusal or (
        None if template is not None else "no_tiles" if template_ok else "format"
    )
    refusal = None if reason is None else Refusal(reason=reason)
    minzoom, maxzoom = _limits_zooms(chosen.tileset)
    for entry in entries:
        source = _name(entry.get("id"))
        name = f"{collection.id}/{source}" if source is not None else None
        if name is None or len(name) > NAME_MAX_CHARS:
            continue
        title = _text(entry.get("title")) or source
        abstract = _text(entry.get("description"), cut=False)
        fields, fields_known = _fields(entry)
        stored = template if refusal is None else None
        budget.charge(
            name, title, abstract, stored, collection.id, collection.title, chosen.tms
        )
        budget.charge(*fields, *fields.values(), entries=0)
        layer_min = _zoom(entry.get("minTileMatrix"))
        layer_max = _zoom(entry.get("maxTileMatrix"))
        yield ServiceLayer(
            name=name,
            title=title or name,
            abstract=abstract,
            bbox=collection.bbox,
            group_id=collection.id,
            group_title=collection.title,
            resource_template=stored,
            refusal=refusal,
            geometry_type=_geometry(entry),
            fields=fields,
            fields_known=fields_known,
            minzoom=layer_min if layer_min is not None else minzoom,
            maxzoom=layer_max if layer_max is not None else maxzoom,
            tileset=chosen.tms,
        )


def _refused_collection(
    collection: _Collection, chosen: _Chosen | None, budget: DescriptionBudget
) -> ServiceLayer:
    """A collection listed once, for tiles GOAT cannot draw: map tilesets
    (``format``, also without a tileset read) or another tile matrix set."""
    reason = chosen.refusal if chosen is not None and chosen.refusal else "format"
    tms = chosen.tms if chosen is not None else None
    budget.charge(collection.id, collection.title, tms)
    return ServiceLayer(
        name=collection.id,
        title=collection.title,
        bbox=collection.bbox,
        group_id=collection.id,
        group_title=collection.title,
        refusal=Refusal(reason=reason),
        tileset=tms,
    )


def _entries(chosen: _Chosen, metadata: Any) -> list[dict[str, Any]] | None:
    """The source layers of the chosen tileset: its list entry's ``layers``,
    else those of its metadata; None when neither names any."""
    for value in (chosen.tileset.get("layers"), _object(metadata).get("layers")):
        entries = _objects(value)
        if entries:
            return entries
    return None


def _needs_metadata(chosen: _Chosen) -> bool:
    """Whether the source layers are read from the tileset's own metadata:
    a drawable tileset whose list entry names none."""
    return chosen.refusal is None and not _objects(chosen.tileset.get("layers"))


def _wanted(api: OgcApi, have: Mapping[str, FetchedDocument]) -> list[str]:
    """The documents still missing for a whole read (``documents`` without
    the read budget)."""
    first = [api.url(), api.url("/conformance"), api.url("/collections")]
    missing = [url for url in first if url not in have]
    if missing:
        return missing
    try:
        collections = _tiled_collections(_json(have[api.url("/collections")]))
    except (ServiceRefused, DocumentRefused):
        return []
    wanted: list[str] = []
    for collection in collections:
        if collection.map_only:
            continue
        listing_url = _tiles_url(api, collection.id)
        if listing_url not in have:
            wanted.append(listing_url)
            continue
        try:
            chosen = _choose(_json(have[listing_url]))
        except (ServiceRefused, DocumentRefused):
            continue
        if chosen is not None and _needs_metadata(chosen):
            url = _metadata_url(api, collection.id, chosen.tms)
            if url not in have:
                wanted.append(url)
    return wanted


class OgcApiTilesAdapter:
    kind: ClassVar[Kind] = "ogcapi_tiles"
    resource_model: ClassVar[type[BaseModel]] = OgcApiTilesResource

    def detect(self, address: str) -> ServiceDescription | None:
        """None: an OGC API is always read from its documents."""
        return None

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        """The landing page, conformance and collections; then the tilesets
        list of each collection that links vector tilesets; then the
        metadata of a WebMercatorQuad vector tileset whose list entry names
        no source layers. Unreadable collections ask for nothing more, an
        unreadable tilesets list for nothing more for its collection:
        ``parse`` refuses or leaves them out. Nothing once the documents
        fetched hold more than ``INSPECT_MAX_BYTES``."""
        if fetched_bytes(have) > INSPECT_MAX_BYTES:
            return []
        return _wanted(ogc_api(address), have)

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The source layers of every collection's tiles.

        ``ServiceRefused``: the collections' failed fetch as
        ``documents.fetch_refusal`` reads it (``refused_address``,
        ``refused_sign_in``, ``unreachable``), ``unrecognised`` for
        collections that are not JSON, ``empty`` when no collection lists a layer. A
        collection whose tilesets list failed, is not JSON or names no
        tileset is left out. ``DocumentRefused`` propagates, and
        ``DocumentRefused("too_large")`` comes when the read stopped at
        ``INSPECT_MAX_BYTES`` before every document was fetched, past
        ``TILESET_LISTS_MAX`` collections with vector tilesets, past
        ``MAX_LAYERS`` entries of a list or layers in all, past the
        ``DescriptionBudget`` and for a description that fails
        ``check_description_size``.
        """
        api = ogc_api(address)
        if fetched_bytes(documents) > INSPECT_MAX_BYTES and _wanted(api, documents):
            raise DocumentRefused("too_large")
        listed = documents.get(api.url("/collections"))
        refusal = fetch_refusal(listed)
        if refusal is not None:
            raise refusal
        collections = _tiled_collections(_json(listed))
        try:
            landing = _object(_json(documents.get(api.url())))
        except ServiceRefused:
            landing = {}
        budget = DescriptionBudget()
        layers: list[ServiceLayer] = []
        for collection in collections:
            if collection.map_only:
                layers.append(_refused_collection(collection, None, budget))
                continue
            listing_url = _tiles_url(api, collection.id)
            try:
                chosen = _choose(_json(documents.get(listing_url)))
            except ServiceRefused:
                continue
            if chosen is None:
                continue
            metadata, metadata_url = None, _metadata_url(api, collection.id, chosen.tms)
            if _needs_metadata(chosen):
                try:
                    metadata = _json(documents.get(metadata_url))
                except ServiceRefused:
                    metadata = None
            entries = _entries(chosen, metadata)
            if entries is None:
                if chosen.refusal is not None:
                    layers.append(_refused_collection(collection, chosen, budget))
                continue
            template, template_ok = _template(chosen.tileset, listing_url)
            if template is None and template_ok and metadata is not None:
                template, template_ok = _template(_object(metadata), metadata_url)
            layers.extend(
                _source_layers(
                    collection, chosen, entries, template, template_ok, budget
                )
            )
            if len(layers) > MAX_LAYERS:
                raise DocumentRefused("too_large")
        if not layers:
            raise ServiceRefused("empty")
        description = ServiceDescription(
            kind="ogcapi_tiles",
            address=api.address,
            title=_text(landing.get("title")) or url_hostname(http_address(api.base)),
            multiple=True,
            mode="live",
            direct=False,
            layers=layers,
            tile_format="mvt",
        )
        check_description_size(description)
        return description

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        """The first named source layer in the tileset it was listed from."""
        if not names:
            raise ValueError("an OGC API Tiles resource names one source layer")
        layer = description.layer(names[0])
        if layer is None or layer.tileset is None:
            raise ValueError("the service lists no such source layer")
        prefix = f"{layer.group_id}/"
        source = layer.name[len(prefix) :] if layer.name.startswith(prefix) else ""
        return OgcApiTilesResource(
            collection=layer.group_id, tileset=layer.tileset, source_layer=source
        )

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """The tileset's template with ``{tileMatrix}``, ``{tileRow}`` and
        ``{tileCol}`` as ``{z}``, ``{y}`` and ``{x}``. None for another
        resource, a source layer the service does not list in that tileset
        or refuses, and for server delivery on another host than
        ``connection_host`` (or without one)."""
        if not isinstance(resource, OgcApiTilesResource):
            return None
        name = (
            f"{resource.collection}/{resource.source_layer}"
            if resource.collection is not None
            else resource.source_layer
        )
        layer = description.layer(name)
        if (
            layer is None
            or layer.refusal is not None
            or layer.tileset != resource.tileset
            or layer.resource_template is None
        ):
            return None
        template = _mapped(layer.resource_template)
        if delivery == "server" and (
            connection_host is None or host_of(template) != connection_host
        ):
            return None
        return MapRequest(template=template)


ADAPTER = OgcApiTilesAdapter()
