"""WMTS: what the capabilities offer, the tile grid the map can draw and the
XYZ-style template a layer is drawn from.

Ports of the web's ``lib/utils/externalService.ts`` (``parseWmts`` and its
helpers) and ``lib/transformers/wmts.ts``. The document is read as OpenLayers'
``WMTSCapabilities`` reads it, element names matched without their namespace.
A REST template naming neither ``{Style}`` nor ``{TileMatrixSet}`` is a direct
address: it is the layer. So is a z/x/y template, the form earlier layers
stored a WMTS layer in once its style and set were filled in: its
placeholders in the path and no ``REQUEST`` parameter. An address with a
``REQUEST`` (a pasted GetTile by KVP) has its capabilities read at its
endpoint.

What a document holds once and every layer refers to (a set's CRS and matrix
prefix, the GetTile address) is bounded by ``limits`` while the layers are
built and charged to a ``DescriptionBudget`` for every layer holding it, and
a template is measured before anything is filled in, so a small document
cannot describe or request much more than it holds.
"""

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from typing import ClassVar, Literal
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element

from pydantic import BaseModel

from goatlib.connections.address import host_of
from goatlib.connections.documents import DocumentRefused, parse_xml
from goatlib.connections.limits import (
    CRS_CODE_MAX_CHARS,
    CRS_LIST_MAX,
    MAX_LAYERS,
    NAME_MAX_CHARS,
    PLACEHOLDERS_MAX,
    STYLES_MAX,
    URL_MAX_CHARS,
    DescriptionBudget,
    check_description_size,
)
from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    Kind,
    LayerStyle,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
    TileGrid,
)
from goatlib.connections.ogc import (
    XLINK_HREF,
    all_text,
    capabilities_request_url,
    child_all_text,
    direct_description,
    encode_query,
    finite_number,
    href,
    http_address,
    is_http,
    is_web_mercator,
    kind_of_root,
    normalise_crs,
    operation_gets,
    query_segments,
    request_base,
    url_hostname,
)
from goatlib.connections.resources import EmptyResource, LayerResource, WmtsResource

# Web Mercator's extent along the equator, and the pixel size OGC scale
# denominators assume.
WEB_MERCATOR_EXTENT = 2 * math.pi * 6378137
OGC_PIXEL_SIZE = 0.00028
# How far a matrix's span may be from the zoom level its name ends in.
ZOOM_TOLERANCE = 0.01

# Tile formats the map can draw, in order of preference.
WMTS_TILE_FORMATS = ("image/png", "image/jpeg", "image/tiff", "image/png8")

# A GetTile request by KVP after its fixed parameters, written as a resource
# URL template so it is filled in the same way.
KVP_PLACEHOLDERS = (
    "STYLE={Style}&TILEMATRIXSET={TileMatrixSet}&TILEMATRIX={TileMatrix}"
    "&TILEROW={TileRow}&TILECOL={TileCol}"
)
# The placeholders a resource URL template is filled with, in lower case.
TEMPLATE_PLACEHOLDERS = frozenset(
    {"tilematrix", "tilerow", "tilecol", "style", "tilematrixset"}
)

# ASCII letters, digits and "_", as the web's \w.
_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_]+)\}")
_ANY_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_DIGITS = "0123456789"


@dataclass(frozen=True)
class TileMatrix:
    identifier: str
    scale_denominator: float | None
    # None when the document names none: 256 px.
    tile_width: float | None = None


@dataclass(frozen=True)
class TileMatrixSet:
    identifier: str
    supported_crs: str
    matrices: tuple[TileMatrix, ...]


def _xyz_values(
    style: str | None, tile_matrix_set: str | None, matrix_prefix: str
) -> dict[str, str]:
    """What ``convert_wmts_to_xyz`` fills each placeholder with, by its name
    in lower case; a style or set that is not given fills nothing."""
    values = {
        "tilematrix": f"{matrix_prefix}{{z}}",
        "tilerow": "{y}",
        "tilecol": "{x}",
    }
    if style is not None:
        values["style"] = style
    if tile_matrix_set is not None:
        values["tilematrixset"] = tile_matrix_set
    return values


def convert_wmts_to_xyz(
    resource_url: str,
    style: str | None = None,
    tile_matrix_set: str | None = None,
    matrix_prefix: str = "",
) -> str:
    """The resource URL template as a MapLibre XYZ template.

    Placeholders are matched whatever their case, as GeoServer writes
    ``{style}``; ``matrix_prefix`` is what the set names its tile matrices
    before the zoom level (GeoWebCache's ``EPSG:900913:``). A placeholder
    without a value (no style or set given, or any other name) stays.
    """
    values = _xyz_values(style, tile_matrix_set, matrix_prefix)

    def fill(match: re.Match[str]) -> str:
        return values.get(match.group(1).lower(), match.group(0))

    return _PLACEHOLDER.sub(fill, resource_url)


def _within_limits(template: str, values: Mapping[str, str]) -> bool:
    """Whether the template holds at most ``PLACEHOLDERS_MAX`` placeholders
    and is at most ``URL_MAX_CHARS`` long once each placeholder named in
    ``values`` (in lower case) is replaced. Worked out before anything is
    replaced, so a long value in many placeholders is never built."""
    found = list(islice(_ANY_PLACEHOLDER.finditer(template), PLACEHOLDERS_MAX + 1))
    if len(found) > PLACEHOLDERS_MAX:
        return False
    length = len(template)
    for match in found:
        value = values.get(match.group(1).lower())
        if value is not None:
            length += len(value) - len(match.group(0))
    return length <= URL_MAX_CHARS


def _zoom_of(matrix: TileMatrix) -> float | None:
    """The zoom level a matrix's tiles span, None without a usable scale."""
    if matrix.scale_denominator is None:
        return None
    width = 256 if matrix.tile_width is None else matrix.tile_width
    span = width * matrix.scale_denominator * OGC_PIXEL_SIZE
    if not (span > 0 and math.isfinite(span)):
        return None
    return math.log2(WEB_MERCATOR_EXTENT / span)


def zoom_matrix_prefix(tms: TileMatrixSet | None) -> str | None:
    """What a tile matrix set names its matrices before the zoom level
    (``EPSG:900913:`` for GeoWebCache's grid, "" for most), or None for a set
    the map cannot draw as z/x/y: another projection, no matrices, or a matrix
    whose tiles do not span the zoom level its name ends in.

    The span decides, not the scale, so 512 px tiles at twice the resolution
    draw too. Unlike the web, a matrix without a usable scale refuses the set,
    and so does a matrix identifier longer than ``NAME_MAX_CHARS``: its prefix
    would be copied into every layer drawn on the set.
    """
    if tms is None or not tms.matrices or not is_web_mercator(tms.supported_crs):
        return None
    prefix: str | None = None
    for matrix in tms.matrices:
        if len(matrix.identifier) > NAME_MAX_CHARS:
            return None
        # The trailing digits are the level; stripped, not matched with a
        # pattern, so a long served identifier costs linear time.
        name = matrix.identifier.rstrip(_DIGITS)
        level = matrix.identifier[len(name) :]
        zoom = _zoom_of(matrix)
        if not level or zoom is None or abs(zoom - float(level)) > ZOOM_TOLERANCE:
            return None
        if prefix is not None and name != prefix:
            return None
        prefix = name
    return prefix


def drawable_format(formats: Sequence[str]) -> str | None:
    """The first of the formats the map draws as imagery, in the order of
    ``WMTS_TILE_FORMATS``; as the web, a format containing a preferred one
    counts as it (``image/png8`` for ``image/png``)."""
    for preferred in WMTS_TILE_FORMATS:
        for candidate in formats:
            if preferred in candidate:
                return candidate
    return None


def kvp_template(base: str, layer: str, tile_format: str) -> str:
    """A GetTile request by KVP on ``base``, written as a resource URL template."""
    fixed = encode_query(
        [
            ("SERVICE", "WMTS"),
            ("REQUEST", "GetTile"),
            ("VERSION", "1.0.0"),
            ("LAYER", layer),
            ("FORMAT", tile_format),
        ]
    )
    return f"{base}{'&' if '?' in base else '?'}{fixed}&{KVP_PLACEHOLDERS}"


def default_style(layer: ServiceLayer) -> str:
    """The style a layer is drawn in when none is chosen: the one marked
    ``isDefault``, else the first (an empty identifier stays ""), else
    "default" for a layer that lists no style."""
    return _default_style(layer.styles)


def _default_style(styles: Sequence[LayerStyle]) -> str:
    marked = next((style for style in styles if style.is_default), None)
    if marked is not None:
        return marked.name
    return styles[0].name if styles else "default"


def _matrix_set(element: Element, identifier: str) -> TileMatrixSet:
    """The set with its CRS normalised, or "" for a code longer than
    ``CRS_CODE_MAX_CHARS``: a dropped code is in no projection GOAT draws."""
    crs = normalise_crs(child_all_text(element, "SupportedCRS"))
    return TileMatrixSet(
        identifier=identifier,
        supported_crs="" if len(crs) > CRS_CODE_MAX_CHARS else crs,
        matrices=tuple(
            TileMatrix(
                identifier=child_all_text(matrix, "Identifier"),
                scale_denominator=finite_number(
                    child_all_text(matrix, "ScaleDenominator")
                ),
                tile_width=finite_number(child_all_text(matrix, "TileWidth")),
            )
            for matrix in element.iterfind("{*}TileMatrix")
        ),
    )


def _takes_kvp(get: Element) -> bool:
    """Whether an endpoint's ``GetEncoding`` allows KVP; one that names no
    encoding is taken to."""
    encoding = next(
        (
            constraint
            for constraint in get.iterfind("{*}Constraint")
            if constraint.get("name") == "GetEncoding"
        ),
        None,
    )
    if encoding is None:
        return True
    values = encoding.iterfind("{*}AllowedValues/{*}Value")
    return any(all_text(value) == "KVP" for value in values)


def _kvp_base(root: Element) -> str | None:
    """The first usable GetTile endpoint for KVP requests, less the
    parameters GOAT sets itself (``request_base``), or None for a service
    that does not take them. An href that is no http or https address is
    skipped, and so is one longer than ``URL_MAX_CHARS`` (measured as
    written, whitespace included), before and after the parameters are
    encoded again: every layer's template is built on it."""
    return request_base(
        get.get(XLINK_HREF)
        for get in operation_gets(root, "GetTile")
        if _takes_kvp(get)
    )


def _style(element: Element) -> LayerStyle | None:
    """The style, None when its identifier is longer than ``NAME_MAX_CHARS``;
    a longer title is cut and a longer legend URL than ``URL_MAX_CHARS``
    dropped."""
    name = child_all_text(element, "Identifier")
    if len(name) > NAME_MAX_CHARS:
        return None
    legend = href(element.find("{*}LegendURL"))
    # As the web, a style without a title is titled with its identifier.
    title = (child_all_text(element, "Title") or name)[:NAME_MAX_CHARS]
    return LayerStyle(
        name=name,
        title=title or None,
        legend_url=legend if legend and len(legend) <= URL_MAX_CHARS else None,
        is_default=element.get("isDefault") == "true",
    )


def _corner(element: Element | None) -> tuple[float, float] | None:
    parts = all_text(element).split()
    if len(parts) != 2:
        return None
    x, y = finite_number(parts[0]), finite_number(parts[1])
    return None if x is None or y is None else (x, y)


def _wgs84_bbox(layer: Element) -> tuple[float, float, float, float] | None:
    box = layer.find("{*}WGS84BoundingBox")
    if box is None:
        return None
    lower = _corner(box.find("{*}LowerCorner"))
    upper = _corner(box.find("{*}UpperCorner"))
    if lower is None or upper is None:
        return None
    return (
        min(lower[0], upper[0]),
        min(lower[1], upper[1]),
        max(lower[0], upper[0]),
        max(lower[1], upper[1]),
    )


def _tile_resources(layer: Element) -> list[Element]:
    """The layer's resource URLs for tiles: not FeatureInfo, and a template
    that is an http or https address (any other is skipped, as a KVP address
    is)."""
    return [
        resource
        for resource in layer.iterfind("{*}ResourceURL")
        if resource.get("resourceType") != "FeatureInfo"
        and is_http(resource.get("template") or "")
    ]


def _formats(layer: Element, resources: list[Element]) -> list[str]:
    """The formats the layer's tiles can be requested in: those of its tile
    resource URLs, or its ``Format`` elements for a layer without any (drawn
    through KVP). So ``drawable_format`` of them is the format of the
    template ``_resource_template`` chooses."""
    texts = (
        [resource.get("format") or "" for resource in resources]
        if resources
        else [all_text(element) for element in layer.iterfind("{*}Format")]
    )
    return list(dict.fromkeys(text for text in texts if text))


def _resource_template(
    resources: list[Element], name: str, formats: list[str], kvp_base: str | None
) -> tuple[str | None, bool]:
    """Where the layer's tiles are requested, in the first format the map
    draws: its resource URL template, or a GetTile request by KVP for a layer
    without one. The flag is False when the tiles cannot be asked for at all,
    told apart from tiles in no format the map draws."""
    chosen = drawable_format(formats)
    if resources:
        resource = next(
            (r for r in resources if (r.get("format") or "") == chosen), None
        )
        return (None if resource is None else resource.get("template") or None), True
    if kvp_base is None:
        return None, False
    return (None if chosen is None else kvp_template(kvp_base, name, chosen)), True


def _with_dimensions(
    template: str, layer: Element, request: Mapping[str, str]
) -> str | None:
    """The template with each placeholder a ``Dimension`` names filled with
    its ``Default``.

    None when a placeholder remains that is neither one
    ``convert_wmts_to_xyz`` fills nor a dimension's with a default, or when
    the template is not ``_within_limits`` once filled with the defaults and
    ``request`` (what the layer's default request fills in), measured before
    anything is filled.
    """
    defaults: dict[str, str] = {}
    for dimension in layer.iterfind("{*}Dimension"):
        default = dimension.find("{*}Default")
        if default is not None:
            identifier = child_all_text(dimension, "Identifier").lower()
            # The placeholders convert_wmts_to_xyz fills win over a dimension.
            if identifier not in TEMPLATE_PLACEHOLDERS:
                defaults.setdefault(identifier, all_text(default))
    if not _within_limits(template, {**defaults, **request}):
        return None

    def fill(match: re.Match[str]) -> str:
        return defaults.get(match.group(1).lower(), match.group(0))

    filled = _PLACEHOLDER.sub(fill, template)
    # A default may itself hold braces; nothing unknown may stay.
    remaining = list(islice(_ANY_PLACEHOLDER.finditer(filled), PLACEHOLDERS_MAX + 1))
    if len(remaining) > PLACEHOLDERS_MAX or any(
        match.group(1).lower() not in TEMPLATE_PLACEHOLDERS for match in remaining
    ):
        return None
    return filled


def _refusal(
    web_mercator: bool, crs: list[str], requestable: bool, template: str | None
) -> Refusal:
    """Why a layer cannot be drawn, the most fundamental reason first:
    without Web Mercator, how the tiles are requested does not matter."""
    if not web_mercator:
        return Refusal(reason="projection", crs=crs)
    if not requestable:
        return Refusal(reason="no_tiles")
    if template is None:
        return Refusal(reason="format")
    return Refusal(reason="grid")


@dataclass(frozen=True)
class _Set:
    """What a layer reads of a tile matrix set it links."""

    # Its place in the document.
    position: int
    # Normalised; "" when the code was dropped.
    crs: str
    web_mercator: bool
    # The grid the map draws it as, shared by every layer linking it.
    grid: TileGrid | None


class _Contents:
    """The tile matrix sets of a document by identifier (the first of a name
    counts). Each set's CRS, whether it is Web Mercator and its grid are
    worked out once, so a layer linking it only looks them up."""

    def __init__(self, contents: Element) -> None:
        self._sets: dict[str, _Set] = {}
        for element in contents.iterfind("{*}TileMatrixSet"):
            identifier = child_all_text(element, "Identifier")
            if identifier in self._sets:
                continue
            tms = _matrix_set(element, identifier)
            prefix = zoom_matrix_prefix(tms)
            self._sets[identifier] = _Set(
                position=len(self._sets),
                crs=tms.supported_crs,
                web_mercator=is_web_mercator(tms.supported_crs),
                grid=None
                if prefix is None
                else TileGrid(tile_matrix_set=identifier, prefix=prefix),
            )

    def grids(self, linked: list[str]) -> list[TileGrid]:
        """The linked sets the map draws as z/x/y, in link order."""
        return [
            found.grid
            for identifier in linked
            if (found := self._sets.get(identifier)) is not None
            and found.grid is not None
        ]

    def crs(self, linked: list[str]) -> tuple[list[str], bool]:
        """The linked sets' CRS, each once, in document order (as the web
        filters the sets, not in link order), and whether one is Web
        Mercator. At most ``CRS_LIST_MAX`` codes are kept, the Web Mercator
        ones first, as a WMS layer keeps them."""
        found = sorted(
            (entry.position, entry.crs, entry.web_mercator)
            for identifier in linked
            if (entry := self._sets.get(identifier)) is not None and entry.crs
        )
        codes = dict.fromkeys(code for _, code, _ in found)
        mercator = list(
            dict.fromkeys(code for _, code, is_mercator in found if is_mercator)
        )[:CRS_LIST_MAX]
        room = CRS_LIST_MAX - len(mercator)
        others = [code for code in codes if code not in mercator][:room]
        kept = {*mercator, *others}
        return [code for code in codes if code in kept], bool(mercator)


def _styles(layer: Element) -> list[LayerStyle]:
    """The first ``STYLES_MAX`` styles, the first of each name."""
    styles: dict[str, LayerStyle] = {}
    for element in layer.iterfind("{*}Style"):
        if len(styles) == STYLES_MAX:
            break
        style = _style(element)
        if style is not None:
            styles.setdefault(style.name, style)
    return list(styles.values())


def _layer(
    element: Element,
    contents: _Contents,
    kvp_base: str | None,
    budget: DescriptionBudget,
) -> ServiceLayer | None:
    """The layer, None without an identifier or with one longer than
    ``NAME_MAX_CHARS``; a longer link is skipped, so a set with such an
    identifier is never linked, and a longer title is cut. What the layer
    holds is charged to ``budget`` before it is built, shared text included."""
    name = child_all_text(element, "Identifier")
    if not name or len(name) > NAME_MAX_CHARS:
        return None
    linked = list(
        dict.fromkeys(
            text
            for text in (
                child_all_text(link, "TileMatrixSet")
                for link in element.iterfind("{*}TileMatrixSetLink")
            )
            if text and len(text) <= NAME_MAX_CHARS
        )
    )
    styles = _styles(element)
    grids = contents.grids(linked)
    crs, web_mercator = contents.crs(linked)
    resources = _tile_resources(element)
    formats = _formats(element, resources)
    template, requestable = _resource_template(resources, name, formats, kvp_base)
    if template is not None:
        # Measured as the default request fills it: the default style on
        # the first grid.
        request = (
            _xyz_values(
                _default_style(styles), grids[0].tile_matrix_set, grids[0].prefix
            )
            if grids
            else {}
        )
        template = _with_dimensions(template, element, request)
    title = (child_all_text(element, "Title") or name)[:NAME_MAX_CHARS]
    abstract = child_all_text(element, "Abstract") or None
    refusal = (
        None
        if template is not None and grids
        else _refusal(web_mercator, crs, requestable, template)
    )
    # Every copy the JSON holds: a refusal repeats the CRS codes, and
    # ``grid`` the first of ``grids``.
    copied_grids = [*grids[:1], *grids]
    budget.charge(name, title, abstract, template)
    budget.charge(*linked, *formats, *crs, *(refusal.crs if refusal else ()), entries=0)
    budget.charge(
        *(text for style in styles for text in (style.name, style.title)),
        *(style.legend_url for style in styles),
        entries=len(styles),
    )
    budget.charge(
        *(
            text
            for grid in copied_grids
            for text in (grid.tile_matrix_set, grid.prefix)
        ),
        entries=len(copied_grids),
    )
    return ServiceLayer(
        name=name,
        title=title,
        abstract=abstract,
        bbox=_wgs84_bbox(element),
        crs=crs,
        styles=styles,
        formats=formats,
        tile_matrix_sets=linked,
        grid=grids[0] if grids else None,
        grids=grids,
        resource_template=template,
        refusal=refusal,
    )


def _direct_form(address: str) -> Literal["rest", "xyz"] | None:
    """Which template that is itself the layer the address is, its
    placeholders looked for in the text as typed, in this case.

    "rest": ``{TileMatrix}``, ``{TileRow}`` and ``{TileCol}``. "xyz": ``{z}``,
    ``{x}`` and ``{y}`` (or the TMS ``{-y}``) in the path, no ``{TileRow}``
    or ``{TileCol}`` anywhere, and no ``REQUEST`` parameter
    (``_names_a_request``). An address with a ``REQUEST``, a pasted GetTile
    included, is a request on the service's endpoint, where its capabilities
    are read, and placeholders in the query fill in a request's parameters.
    None for any other address, and for one naming ``{Style}`` or
    ``{TileMatrixSet}``, which only the capabilities fill in.
    """

    def has(token: str, text: str = address) -> bool:
        return f"{{{token}}}" in text

    if has("Style") or has("TileMatrixSet"):
        return None
    if has("TileMatrix") and has("TileRow") and has("TileCol"):
        return "rest"
    path = _path(address)
    if (
        has("z", path)
        and has("x", path)
        and (has("y", path) or has("-y", path))
        and not has("TileRow")
        and not has("TileCol")
        and not _names_a_request(address)
    ):
        return "xyz"
    return None


def _path(address: str) -> str:
    """The address's path as ``urlsplit`` reads it; "" for an address it
    cannot read."""
    try:
        return urlsplit(address.strip()).path
    except ValueError:
        return ""


def _names_a_request(address: str) -> bool:
    """Whether the address's query has a ``REQUEST`` parameter, whatever its
    value; the name is decoded and matched in any case, as
    ``capabilities_request_url`` reads a pasted request."""
    return any(name == "request" for name, _, _ in query_segments(address))


def _served(
    request: MapRequest, delivery: Delivery, connection_host: str | None
) -> MapRequest | None:
    """The request as the delivery sends it. Server delivery: None without a
    ``connection_host`` or when the template is on another host; a legend on
    another host is dropped, as WMTS has no GetLegendGraphic to fall back to."""
    if delivery != "server":
        return request
    if connection_host is None or host_of(request.template) != connection_host:
        return None
    return MapRequest(
        template=request.template,
        legend_urls=[
            url for url in request.legend_urls if host_of(url) == connection_host
        ],
    )


class WmtsAdapter:
    kind: ClassVar[Kind] = "wmts"
    resource_model: ClassVar[type[BaseModel]] = WmtsResource

    def detect(self, address: str) -> ServiceDescription | None:
        """An http or https address that is a template of the layer itself
        (``_direct_form``), named after its host: a REST template, or a z/x/y
        one such as earlier layers stored for a WMTS layer."""
        try:
            split = http_address(address)
        except ServiceRefused:
            return None
        if _direct_form(address) is not None:
            return direct_description("wmts", address, url_hostname(split))
        return None

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        """The capabilities, until they are fetched; nothing for a direct address."""
        if self.detect(address) is not None:
            return []
        url = capabilities_request_url(address, "wmts")
        return [] if url in have else [url]

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The description the capabilities give, or the direct description
        of a REST or z/x/y template.

        ``ServiceRefused``: ``unreachable`` without the document's body,
        ``unrecognised`` for a document that is no WMTS capabilities,
        ``empty`` when it lists no layer with an identifier.
        ``DocumentRefused`` propagates, and ``DocumentRefused("too_large")``
        comes for a document with more than ``MAX_LAYERS`` layer elements, for
        layers past the ``DescriptionBudget`` while they are built, and for a
        description that fails ``check_description_size``.
        """
        direct = self.detect(address)
        if direct is not None:
            return direct
        url = capabilities_request_url(address, "wmts")
        document = documents.get(url)
        if document is None or document.body is None:
            raise ServiceRefused(
                "unreachable", upstream_status=document.status if document else None
            )
        root = parse_xml(document.body)
        if kind_of_root(root) != "wmts":
            raise ServiceRefused("unrecognised")
        kvp_base = _kvp_base(root)
        layers: list[ServiceLayer] = []
        contents_element = root.find("{*}Contents")
        if contents_element is not None:
            elements = contents_element.findall("{*}Layer")
            if len(elements) > MAX_LAYERS:
                raise DocumentRefused("too_large")
            contents = _Contents(contents_element)
            budget = DescriptionBudget()
            for element in elements:
                found = _layer(element, contents, kvp_base, budget)
                if found is not None:
                    layers.append(found)
        if not layers:
            raise ServiceRefused("empty")
        version = (root.get("version") or "").strip()
        description = ServiceDescription(
            kind="wmts",
            address=address.strip(),
            title=all_text(root.find("{*}ServiceIdentification/{*}Title"))
            or url_hostname(http_address(address)),
            multiple=False,
            mode="live",
            direct=False,
            version=version or None,
            provider=all_text(root.find("{*}ServiceProvider/{*}ProviderName")) or None,
            layers=layers,
            tile_kvp_base=kvp_base,
        )
        check_description_size(description)
        return description

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        """The first named layer on its first drawable grid, in
        ``default_style`` and the format of its template (``formats`` holds
        the tile resource URLs' formats when it has any); ``EmptyResource``
        for a direct address. A layer the service does not list keeps only
        its name."""
        if description.direct:
            return EmptyResource()
        if not names:
            raise ValueError("a WMTS resource names one layer")
        layer = description.layer(names[0])
        if layer is None:
            return WmtsResource(layer=names[0])
        return WmtsResource(
            layer=layer.name,
            tile_matrix_set=None if layer.grid is None else layer.grid.tile_matrix_set,
            style=default_style(layer),
            format=drawable_format(layer.formats),
        )

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """The XYZ template of the resource and the legend of its style.

        None when the layer is missing or refused, or its stored tile matrix
        set is not one of the grids the map draws; a resource without a set
        takes the first grid, without a style ``default_style``. The stored
        format is not used: the template was chosen in the first drawable
        format when the capabilities were read. A direct REST template takes
        ``EmptyResource``. None too for a template that is not
        ``_within_limits`` once filled, measured before it is filled, as the
        stored style can be of any length.

        A direct z/x/y template is the template as written, without legends,
        for ``EmptyResource`` and for any ``WmtsResource``: the layer, set and
        style the resource an earlier layer's fields give names were filled
        into the template when it was built, and a direct description lists
        no layer to check them against.

        Server delivery (``_served``): None without a ``connection_host`` or
        when the template is on another host; a legend on another host is
        dropped, as WMTS has no GetLegendGraphic to fall back to.
        """
        if description.direct and _direct_form(description.address) == "xyz":
            if not isinstance(resource, (EmptyResource, WmtsResource)):
                return None
            return _served(
                MapRequest(template=description.address), delivery, connection_host
            )
        if isinstance(resource, EmptyResource):
            if not description.direct:
                return None
            source, style, grid = description.address, None, None
            legend_urls: list[str] = []
        elif isinstance(resource, WmtsResource):
            layer = description.layer(resource.layer)
            if (
                layer is None
                or layer.refusal is not None
                or layer.resource_template is None
            ):
                return None
            grid = (
                layer.grid
                if resource.tile_matrix_set is None
                else next(
                    (
                        entry
                        for entry in layer.grids
                        if entry.tile_matrix_set == resource.tile_matrix_set
                    ),
                    None,
                )
            )
            if grid is None:
                return None
            source = layer.resource_template
            style = default_style(layer) if resource.style is None else resource.style
            chosen = next(
                (entry for entry in layer.styles if entry.name == style), None
            )
            legend_urls = [chosen.legend_url] if chosen and chosen.legend_url else []
        else:
            return None
        tile_matrix_set = None if grid is None else grid.tile_matrix_set
        prefix = "" if grid is None else grid.prefix
        if not _within_limits(source, _xyz_values(style, tile_matrix_set, prefix)):
            return None
        template = convert_wmts_to_xyz(source, style, tile_matrix_set, prefix)
        return _served(
            MapRequest(template=template, legend_urls=legend_urls),
            delivery,
            connection_host,
        )


ADAPTER = WmtsAdapter()
