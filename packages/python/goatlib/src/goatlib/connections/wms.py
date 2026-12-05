"""WMS: the layers a capabilities document offers and the GetMap requests the
map draws them with.

Ports of the web's ``parseWms`` and ``wmsTileUrl``
(``lib/utils/externalService.ts``) and of ``generateWmsUrl`` and
``generateLayerGetLegendGraphicUrl`` (``lib/transformers/wms.ts``), for WMS
1.3.0 and 1.1.1. A tile template built here is the one the web built for the
same layers but for its tile size: it asks for 512 px images where the web
asked for 256 px ones (``TILE_SIZE``), and values the web passed on unencoded
(a ``+`` or a space in a format or a layer name) are percent-encoded here. The
map draws a template at the size it carries (``MapRequest.tile_size``); one
stored by the web keeps drawing at 256 px. Unlike the web, the
GetLegendGraphic fallback keeps the server's own parameters (MapServer's
``map=``), as the GetMap template does, and a style's legend address is read
only when it is absolute http or https.

What a layer inherits (CRS codes, styles and their legends, its group's id and
title) is copied into every layer below it, and the GetMap address into every
layer's template. Each field is bounded by ``limits`` as it is read, and what
every named layer holds is charged to a ``DescriptionBudget`` as the layer is
built, so a small document cannot describe or request much more than it
holds.

Standard library and goatlib.connections only; the documents are parsed with
``documents.parse_xml``, which imports defusedxml when it runs.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar
from xml.etree.ElementTree import Element

from pydantic import BaseModel

from goatlib.connections.address import host_of
from goatlib.connections.documents import DocumentRefused, parse_xml
from goatlib.connections.limits import (
    CRS_CODE_MAX_CHARS,
    CRS_LIST_MAX,
    MAX_LAYERS,
    NAME_MAX_CHARS,
    STYLES_MAX,
    URL_MAX_CHARS,
    DescriptionBudget,
    check_description_size,
)
from goatlib.connections.model import (
    AlsoWfs,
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
from goatlib.connections.ogc import (
    Bbox,
    capabilities_request_url,
    children_by_name,
    crs_list,
    finite_box,
    first_text,
    href,
    http_address,
    is_http,
    is_web_mercator,
    local_name,
    query_segments,
    replace_segment_value,
    request_base,
    request_value,
    segment_value,
    text_at,
    url_hostname,
)
from goatlib.connections.resources import LayerResource, WmsResource
from goatlib.connections.wfs import ADAPTER as _WFS_ADAPTER

DEFAULT_VERSION = "1.3.0"
DEFAULT_FORMAT = "image/png"
# The width and height of the images a GetMap template asks for. The map draws
# each at this size, so one 512 px image covers the area of four 256 px ones:
# a screen takes a quarter of the requests at the same sharpness, which
# matters to services that limit how many requests they answer. A service
# whose MaxWidth or MaxHeight is smaller is asked for 256 px images.
TILE_SIZE = 512
SMALL_TILE_SIZE = 256
# As generateWmsUrl asks: 90 DPI, in Web Mercator.
_DPI = 90
_CRS = "EPSG:3857"
_SLD_VERSION = "1.1.0"
# Joins the titles of a layer's parents into its group title, as the web did.
GROUP_SEPARATOR = " › "

_TITLE = "{*}Service/{*}Title"
_PROVIDER = (
    "{*}Service/{*}ContactInformation/{*}ContactPersonPrimary/{*}ContactOrganization"
)
_GET_MAP = (
    "{*}Capability/{*}Request/{*}GetMap/{*}DCPType/{*}HTTP/{*}Get/{*}OnlineResource"
)
# WMS 1.3.0 only; a 1.1.1 document names no largest image.
_MAX_WIDTH = "{*}Service/{*}MaxWidth"
_MAX_HEIGHT = "{*}Service/{*}MaxHeight"


@dataclass(frozen=True)
class WmsVersion:
    """The element names one WMS version uses: the root element, the element
    naming a layer's CRS and its WGS84 bounding box."""

    root: str
    crs: str
    bbox: str


WMS_VERSIONS: dict[str, WmsVersion] = {
    "1.3.0": WmsVersion(
        root="WMS_Capabilities", crs="CRS", bbox="EX_GeographicBoundingBox"
    ),
    "1.1.1": WmsVersion(
        root="WMT_MS_Capabilities", crs="SRS", bbox="LatLonBoundingBox"
    ),
}


def _geographic_box(element: Element) -> Bbox | None:
    # 1.3.0: four child elements.
    children = children_by_name(element)
    return finite_box(
        first_text(children, name)
        for name in (
            "westBoundLongitude",
            "southBoundLatitude",
            "eastBoundLongitude",
            "northBoundLatitude",
        )
    )


def _lat_lon_box(element: Element) -> Bbox | None:
    # 1.1.1: four attributes.
    return finite_box(element.get(name) for name in ("minx", "miny", "maxx", "maxy"))


_BOX_READERS = {
    "EX_GeographicBoundingBox": _geographic_box,
    "LatLonBoundingBox": _lat_lon_box,
}


def _legend_url(legends: Iterable[Element]) -> str | None:
    """The first of a style's ``LegendURL`` elements whose format is an image
    and whose address is absolute http or https, at most ``URL_MAX_CHARS``
    long.

    Any other address is dropped, for both deliveries: a relative one would
    load from GOAT's own origin, a scheme-relative one names no scheme to
    check, and ``javascript:`` or ``data:`` are no addresses to load. The
    legend then falls back to GetLegendGraphic.
    """
    for legend in legends:
        children = children_by_name(legend)
        if not (first_text(children, "Format") or "").lower().startswith("image/"):
            continue
        resources = children.get("OnlineResource")
        url = href(resources[0]) if resources else None
        if url is not None and len(url) <= URL_MAX_CHARS and is_http(url):
            return url
    return None


def _name(children: Mapping[str, list[Element]]) -> str | None:
    """The ``Name``; None without one or with one longer than
    ``NAME_MAX_CHARS``, which skips the layer or style it names."""
    name = first_text(children, "Name")
    return name if name is not None and len(name) <= NAME_MAX_CHARS else None


def _cut_text(children: Mapping[str, list[Element]], name: str) -> str | None:
    """The text of the first child of this name, cut to ``NAME_MAX_CHARS``."""
    text = first_text(children, name)
    return None if text is None else text[:NAME_MAX_CHARS]


def _style(element: Element) -> LayerStyle | None:
    children = children_by_name(element)
    name = _name(children)
    if name is None:
        return None
    return LayerStyle(
        name=name,
        title=_cut_text(children, "Title") or name,
        legend_url=_legend_url(children.get("LegendURL", [])),
    )


def _layer_segment(url: str) -> tuple[int, int] | None:
    """Where the value of the one ``LAYER`` parameter of a GetLegendGraphic
    URL goes: the end of the parameter's name and the end of the parameter.
    None for any other URL, and for one with no ``LAYER`` or several (which
    of them names the group cannot be told). Names match decoded, in any case.
    """
    found: tuple[int, int] | None = None
    legend = False
    for name, name_end, stop in query_segments(url):
        if name == "layer":
            if found is not None:
                return None
            found = (name_end, stop)
        elif name == "request" and not legend:
            legend = segment_value(url, name_end, stop).lower() == "getlegendgraphic"
    return found if legend else None


@dataclass
class _Legends:
    """What a parse has worked out about inherited legends, so that each is
    worked on once, not once per layer below the group that declares it:
    each URL's ``_layer_segment``, and each style with its legend dropped.
    Scanning a URL per layer would cost its length each time, uncharged when
    the rewrite is dropped."""

    segments: dict[str, tuple[int, int] | None] = field(default_factory=dict)
    dropped: dict[LayerStyle, LayerStyle] = field(default_factory=dict)


def _inherited_style(
    style: LayerStyle, value: str, budget: DescriptionBudget, legends: _Legends
) -> LayerStyle:
    """An inherited style as the named layer whose encoded name is ``value``
    holds it, charged to the budget.

    A GetLegendGraphic legend with one ``LAYER`` is rewritten to the layer's
    name (MapServer and GeoServer write a group's legend as a request for the
    group), charged at its length worked out before it is built; one that
    would be longer than ``URL_MAX_CHARS`` is dropped instead. Every other
    legend is inherited as it is. Each URL is scanned once per parse; a
    rewritten one is never scanned, its ``LAYER`` is where it was put.
    """
    legend = style.legend_url
    if legend is None:
        budget.charge(style.name, style.title)
        return style
    try:
        segment = legends.segments[legend]
    except KeyError:
        segment = legends.segments[legend] = _layer_segment(legend)
    if segment is None:
        budget.charge(style.name, style.title, legend)
        return style
    name_end, stop = segment
    rewritten = name_end + 1 + len(value) + len(legend) - stop
    if rewritten > URL_MAX_CHARS:
        budget.charge(style.name, style.title)
        without = legends.dropped.get(style)
        if without is None:
            without = style.model_copy(update={"legend_url": None})
            legends.dropped[style] = without
        return without
    budget.charge_size(len(style.name) + len(style.title or "") + rewritten, entries=1)
    url = replace_segment_value(legend, name_end, stop, value)
    # The encoded name holds no "&", "#" or "=": still one LAYER, right here.
    legends.segments[url] = (name_end, name_end + 1 + len(value))
    return style.model_copy(update={"legend_url": url})


def _inherit_styles(
    inherited: tuple[LayerStyle, ...],
    elements: Iterable[Element],
    name: str | None,
    budget: DescriptionBudget,
    legends: _Legends,
) -> tuple[LayerStyle, ...]:
    """The layer's own styles in document order, the first of each name, then
    the inherited styles whose names it does not declare, in their order (the
    order OpenLayers gave the web): the first ``STYLES_MAX`` of them, so what
    a layer passes down never grows past that either.

    WMS styles are inherited down the tree. A named layer holds its styles:
    each is charged to the budget with its entry as it is added, an
    inherited legend rewritten to the layer's name (``_inherited_style``). An
    unnamed one holds nothing and passes its merge on as it is.
    """
    own: dict[str, LayerStyle] = {}
    for element in elements:
        if len(own) == STYLES_MAX:
            break
        style = _style(element)
        if style is not None:
            own.setdefault(style.name, style)
    if name is None:
        if not own:
            return inherited
        merged = (*own.values(), *(s for s in inherited if s.name not in own))
        return merged[:STYLES_MAX]
    styles = list(own.values())
    for style in styles:
        budget.charge(style.name, style.title, style.legend_url)
    value = request_value(name)
    for style in inherited:
        if len(styles) == STYLES_MAX:
            break
        if style.name not in own:
            styles.append(_inherited_style(style, value, budget, legends))
    return tuple(styles)


def _extend_crs(
    first: tuple[str, ...], web_mercator: tuple[str, ...], own: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The first ``CRS_LIST_MAX`` codes of the inherited chain and its first
    ``CRS_LIST_MAX`` Web Mercator codes, after the layer's own.

    Exact without the whole chain: while a list is shorter than the cap it
    holds every code of its kind so far, and once full nothing enters it.
    """
    if not own:
        return first, web_mercator
    codes, mercator = list(first), list(web_mercator)
    for code in own:
        if len(codes) < CRS_LIST_MAX and code not in codes:
            codes.append(code)
        if (
            len(mercator) < CRS_LIST_MAX
            and code not in mercator
            and is_web_mercator(code)
        ):
            mercator.append(code)
    return tuple(codes), tuple(mercator)


def _layer_crs(first: tuple[str, ...], web_mercator: tuple[str, ...]) -> list[str]:
    """At most ``CRS_LIST_MAX`` codes in chain order: every Web Mercator code
    kept, the room left filled with the first other codes."""
    room = CRS_LIST_MAX - len(web_mercator)
    kept: list[str] = []
    for code in first:
        if code in web_mercator:
            kept.append(code)
        elif room > 0:
            kept.append(code)
            room -= 1
    # Web Mercator codes past the first ones come later in the chain.
    return kept + [code for code in web_mercator if code not in first]


@dataclass(frozen=True)
class _Inherited:
    """What a layer passes down to its children."""

    crs: tuple[str, ...] = ()
    web_mercator: tuple[str, ...] = ()
    bbox: Bbox | None = None
    styles: tuple[LayerStyle, ...] = ()
    # The parents' titles joined, cut to NAME_MAX_CHARS (None for no parent),
    # and the pieces of the group id after "root".
    path: str | None = None
    group: tuple[str, ...] = ()


def _extend_path(path: str | None, title: str) -> str:
    """The group title with one more parent title, cut to ``NAME_MAX_CHARS``
    without building the longer one: a deep tree would build it per layer."""
    if path is None:
        return title[:NAME_MAX_CHARS]
    if len(path) >= NAME_MAX_CHARS:
        return path
    return f"{path}{GROUP_SEPARATOR}{title}"[:NAME_MAX_CHARS]


def _read_layers(
    root_layer: Element,
    version: WmsVersion,
    template_fixed: int | None,
    budget: DescriptionBudget,
) -> list[ServiceLayer]:
    """The named layers of the tree under the root layer, in list order.

    Layers straight under the root come first, in group ``root``: listed after
    a titled group, they would read as part of it. Every other layer is in the
    group of its parent, titled with the path of parent titles. Groups are
    told apart by id, as the web's are: two paths with the same id (a group
    named ``a/b`` and a group ``b`` in ``a``) are one group, titled by the
    first. CRS, bounding box and styles are inherited down the whole tree, as
    the WMS specification has them; the projection refusal is judged on the
    whole chain.

    Each field is bounded as it is read: a layer or style name longer than
    ``NAME_MAX_CHARS`` skips it (a layer is then read as one without a name),
    titles and group titles are cut to it (an abstract, the layer's own text
    held once, is kept whole, as WMTS and WFS keep it), longer CRS codes than
    ``CRS_CODE_MAX_CHARS`` are dropped and a layer keeps ``CRS_LIST_MAX``
    codes and ``STYLES_MAX`` styles. ``template_fixed`` is the length of the
    layer's default GetMap template less its layer and style: a layer whose
    template would be longer than ``URL_MAX_CHARS`` is refused ``format``.
    It is None without a usable GetMap address, and every layer is then
    refused ``no_tiles``, a layer outside Web Mercator too: the service has
    nothing to request. What a named layer holds is charged to ``budget`` as
    it is built, its template too (the browser's form of the description
    holds one per layer).

    The tree is walked without recursion, and a group id is built once per
    path, when a named layer first needs it, so the walk stays linear;
    ``DocumentRefused("too_large")`` ends it past ``MAX_LAYERS`` elements or
    past the budget.
    """
    others = [entry for entry in WMS_VERSIONS.values() if entry != version]
    # This version's elements first; servers mix them, so the others count too.
    crs_tags = (version.crs, *(other.crs for other in others))
    box_tags = (version.bbox, *(other.bbox for other in others))

    # Group ids by path pieces, and by id the group's title and its layers.
    group_ids: dict[tuple[str, ...], str] = {(): "root"}
    groups: dict[str, tuple[str | None, list[ServiceLayer]]] = {"root": (None, [])}
    stack: list[tuple[Element, _Inherited, bool]] = [(root_layer, _Inherited(), True)]
    legends = _Legends()
    seen = 0
    while stack:
        element, parent, is_root = stack.pop()
        seen += 1
        if seen > MAX_LAYERS:
            raise DocumentRefused("too_large")
        children = children_by_name(element)
        name = _name(children)
        title = _cut_text(children, "Title")

        own_crs = [
            code
            for tag in crs_tags
            for child in children.get(tag, [])
            for code in crs_list(child.text)
            if len(code) <= CRS_CODE_MAX_CHARS
        ]
        crs, web_mercator = _extend_crs(parent.crs, parent.web_mercator, own_crs)
        bbox = next(
            (
                box
                for tag in box_tags
                for child in children.get(tag, [])
                if (box := _BOX_READERS[tag](child))
            ),
            parent.bbox,
        )
        styles = _inherit_styles(
            parent.styles, children.get("Style", []), name, budget, legends
        )

        if name is not None:
            group_id = group_ids.get(parent.group)
            if group_id is None:
                group_id = group_ids[parent.group] = "/".join(("root", *parent.group))
            if group_id not in groups:
                groups[group_id] = (parent.path or None, [])
            group_title, members = groups[group_id]
            layer_crs = _layer_crs(crs, web_mercator)
            # The layer's own text, never inherited: kept whole, charged below.
            abstract = first_text(children, "Abstract")
            refusal: Refusal | None = None
            template = None
            if template_fixed is None:
                # No GetMap address: nothing to request, whatever the projection.
                refusal = Refusal(reason="no_tiles")
            elif crs and not web_mercator:
                # A document that lists no CRS at all cannot be judged.
                refusal = Refusal(reason="projection", crs=layer_crs)
            else:
                # As default_resource asks for it: the layer in its first style.
                first = styles[0].name if styles else ""
                template = (
                    template_fixed
                    + len(request_value(name))
                    + len(request_value(first))
                )
                if template > URL_MAX_CHARS:
                    refusal, template = Refusal(reason="format"), None
            budget.charge(name, title or name, abstract, group_id, group_title)
            budget.charge(*layer_crs, *(refusal.crs if refusal else ()), entries=0)
            if template is not None:
                budget.charge_size(template)
            members.append(
                ServiceLayer(
                    name=name,
                    title=title or name,
                    abstract=abstract,
                    bbox=bbox,
                    crs=layer_crs,
                    styles=list(styles),
                    group_id=group_id,
                    group_title=group_title,
                    refusal=refusal,
                )
            )

        layers = children.get("Layer")
        if not layers:
            continue
        # The root is the service itself; its title is already the service's name.
        if is_root:
            path, group = parent.path, parent.group
        else:
            path = _extend_path(parent.path, title or name or "")
            group = (*parent.group, name if name is not None else title or "")
        passed = _Inherited(crs, web_mercator, bbox, styles, path, group)
        stack.extend((child, passed, False) for child in reversed(layers))

    return [layer for _, members in groups.values() for layer in members]


def _is_static(address: str) -> bool:
    """Whether the capabilities are a static file (a path ending in ``.xml``),
    which has no GetMap behind it."""
    return http_address(address).path.lower().endswith(".xml")


def _get_map_base(address: str, root: Element) -> str | None:
    """The address GetMap requests are built on (``request_base``): the
    capabilities address less GOAT's own parameters, or for a static file
    the first usable GetMap ``Get`` address the document names, in document
    order and on whatever host, as WMTS and WFS read theirs.

    None when there is none, or none is http or https and at most
    ``URL_MAX_CHARS`` long before and after its parameters are encoded
    again: every layer's template is built on it, so every layer is then
    refused ``no_tiles`` (``_read_layers``).
    """
    if not _is_static(address):
        return request_base([address])
    return request_base(href(resource) for resource in root.iterfind(_GET_MAP))


def _positive_int(text: str | None) -> int | None:
    """The text as a whole number above zero; None for anything else."""
    if text is None:
        return None
    try:
        number = int(text)
    except ValueError:
        return None
    return number if number > 0 else None


def tile_size(max_width: int | None, max_height: int | None) -> int:
    """The size of the images a service's GetMap templates ask for:
    ``TILE_SIZE``, or ``SMALL_TILE_SIZE`` when the service's MaxWidth or
    MaxHeight is below it."""
    if any(m is not None and m < TILE_SIZE for m in (max_width, max_height)):
        return SMALL_TILE_SIZE
    return TILE_SIZE


def _template_fixed(base: str | None, version: str | None, size: int) -> int | None:
    """The length of a one-layer default GetMap template on the base less its
    layer and style values; None without a base."""
    if base is None:
        return None
    return len(
        _get_map_url(base, [""], [""], DEFAULT_FORMAT, version or DEFAULT_VERSION, size)
    )


def _wfs_address(address: str) -> str | None:
    """The address the WFS of the same service is read from, the GetMap base
    (its capabilities request is ``capabilities_request_url(base, "wfs")``).
    None for a static file, which is no service to ask, and for an address
    no request can be built on (``request_base``), whose WFS the WFS adapter
    would refuse whatever it answered."""
    return None if _is_static(address) else request_base([address])


def _wfs_capabilities_url(address: str) -> str | None:
    """Where the WFS capabilities of the same address are asked for; None for
    a static file."""
    wfs = _wfs_address(address)
    return None if wfs is None else capabilities_request_url(wfs, "wfs")


def _also_wfs(address: str, documents: Mapping[str, FetchedDocument]) -> AlsoWfs | None:
    """The WFS the same service offers as ``WfsAdapter.parse`` reads its
    capabilities: the version and how many feature types it offers. None for
    a static file, and for every answer the WFS adapter refuses (failed, no
    WFS capabilities, none offered, too large), so one WFS reader decides."""
    wfs = _wfs_address(address)
    if wfs is None:
        return None
    try:
        description = _WFS_ADAPTER.parse(wfs, documents)
    except (ServiceRefused, DocumentRefused):
        return None
    return AlsoWfs(version=description.version, count=len(description.layers))


def _joined_length(values: Sequence[str]) -> int:
    """The length of the values joined with commas, as they are."""
    return sum(map(len, values)) + max(len(values) - 1, 0)


def _first_style(layer: ServiceLayer | None) -> str:
    return layer.styles[0].name if layer is not None and layer.styles else ""


def _on_base(base: str, request: str) -> str:
    """A request on the base: its path, the base's own query, then the request."""
    path, _, server_query = base.partition("?")
    return f"{path}?{server_query}&{request}" if server_query else f"{path}?{request}"


def _get_map_url(
    base: str,
    layers: Sequence[str],
    styles: Sequence[str],
    format_: str,
    version: str,
    size: int,
) -> str:
    """generateWmsUrl on the base's path, the base's own parameters in front,
    asking for images ``size`` px wide and high."""
    request = (
        "bbox={bbox-epsg-3857}&service=WMS&REQUEST=GetMap"
        f"&layers={','.join(map(request_value, layers))}"
        f"&FORMAT={request_value(format_)}"
        f"&TRANSPARENT=true&WIDTH={size}&HEIGHT={size}"
        f"&SRS={_CRS}&CRS={_CRS}&VERSION={request_value(version)}"
        f"&STYLES={','.join(map(request_value, styles))}"
        f"&DPI={_DPI}&MAP_RESOLUTION={_DPI}&FORMAT_OPTIONS=dpi:{_DPI}"
    )
    return _on_base(base, request)


def _legend_graphic_url(base: str, layer: str, style: str, version: str) -> str:
    """generateLayerGetLegendGraphicUrl on the base, its own parameters in
    front: MapServer draws no legend without its ``map=``."""
    return _on_base(
        base,
        f"service=WMS&REQUEST=GetLegendGraphic&layer={request_value(layer)}"
        f"&FORMAT={DEFAULT_FORMAT}&TRANSPARENT=true"
        f"&VERSION={request_value(version)}"
        f"&STYLE={request_value(style or 'default')}&SLD_VERSION={_SLD_VERSION}",
    )


class WmsAdapter:
    kind: ClassVar[Kind] = "wms"
    resource_model: ClassVar[type[BaseModel]] = WmsResource

    def detect(self, address: str) -> ServiceDescription | None:
        return None

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        """The capabilities, then once the WFS capabilities of the same
        address, to learn whether it also offers WFS."""
        capabilities = capabilities_request_url(address, "wms")
        if capabilities not in have:
            return [capabilities]
        wfs = _wfs_capabilities_url(address)
        return [] if wfs is None or wfs in have else [wfs]

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The description the capabilities give.

        ``ServiceRefused("unreachable")`` without a capabilities body,
        ``"unrecognised"`` for a document that is no WMS capabilities,
        ``"empty"`` for one without a named layer; ``DocumentRefused``
        propagates, and ``DocumentRefused("too_large")`` comes for a document
        with more than ``MAX_LAYERS`` layer elements, for layers past the
        ``DescriptionBudget`` while they are built, and for a description that
        fails ``check_description_size``. A WFS answer that
        ``WfsAdapter.parse`` refuses leaves ``also_wfs`` None.
        """
        document = documents.get(capabilities_request_url(address, "wms"))
        if document is None or document.body is None:
            raise ServiceRefused(
                "unreachable", upstream_status=document.status if document else None
            )
        root = parse_xml(document.body)
        version = next(
            (
                entry
                for entry in WMS_VERSIONS.values()
                if entry.root == local_name(root.tag)
            ),
            None,
        )
        if version is None:
            raise ServiceRefused("unrecognised")
        root_layer = root.find("{*}Capability/{*}Layer")
        get_map_base = _get_map_base(address, root)
        service_version = root.get("version")
        max_width = _positive_int(text_at(root, _MAX_WIDTH))
        max_height = _positive_int(text_at(root, _MAX_HEIGHT))
        layers = (
            []
            if root_layer is None
            else _read_layers(
                root_layer,
                version,
                _template_fixed(
                    get_map_base, service_version, tile_size(max_width, max_height)
                ),
                DescriptionBudget(),
            )
        )
        if not layers:
            raise ServiceRefused("empty")
        description = ServiceDescription(
            kind="wms",
            address=address.strip(),
            title=text_at(root, _TITLE) or url_hostname(http_address(address)),
            multiple=True,
            mode="live",
            direct=False,
            version=service_version,
            provider=text_at(root, _PROVIDER),
            layers=layers,
            get_map_base=get_map_base,
            max_width=max_width,
            max_height=max_height,
            also_wfs=_also_wfs(address, documents),
        )
        check_description_size(description)
        return description

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        """The named layers in their first style each ("" when they have
        none), as PNG in Web Mercator."""
        return WmsResource(
            layers=list(names),
            styles=[_first_style(description.layer(name)) for name in names],
            version=description.version,
            format=DEFAULT_FORMAT,
            crs=_CRS,
        )

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """One GetMap template for every layer of the resource, and a legend
        per layer: the chosen style's, else a GetLegendGraphic request. The
        template asks for images of the size ``tile_size`` gives for the
        service's MaxWidth and MaxHeight, and the request carries that size,
        which the map draws each image at.

        None when a layer is missing or refused, or there is no GetMap
        address. A resource without styles gets each layer's first. None too
        for a template longer than ``URL_MAX_CHARS``: a stored resource can
        hold values of any length, so they are measured as stored before
        anything is looked up or encoded (encoding only lengthens them). A
        GetLegendGraphic request names one layer and style of the template
        and fewer fixed parameters, so it is shorter than the template.

        Server delivery: None unless the GetMap address is on
        ``connection_host``, and a legend on another host becomes a
        GetLegendGraphic request on the GetMap address.
        """
        base = description.get_map_base
        if not isinstance(resource, WmsResource) or base is None:
            return None
        format_ = resource.format or DEFAULT_FORMAT
        version = resource.version or DEFAULT_VERSION
        size = tile_size(description.max_width, description.max_height)
        stored = (
            len(_get_map_url(base, [], [], "", "", size))
            + _joined_length(resource.layers)
            + _joined_length(resource.styles)
            + len(format_)
            + len(version)
        )
        if stored > URL_MAX_CHARS:
            return None
        layers: list[ServiceLayer] = []
        for name in resource.layers:
            layer = description.layer(name)
            if layer is None or layer.refusal is not None:
                return None
            layers.append(layer)
        server = delivery == "server"
        if server and (connection_host is None or host_of(base) != connection_host):
            return None
        styles = resource.styles or [_first_style(layer) for layer in layers]
        if not resource.styles and stored + _joined_length(styles) > URL_MAX_CHARS:
            return None
        template = _get_map_url(base, resource.layers, styles, format_, version, size)
        if len(template) > URL_MAX_CHARS:
            return None

        legends: list[str] = []
        for layer, style in zip(layers, styles, strict=True):
            chosen = next((s for s in layer.styles if s.name == style), None)
            legend = chosen.legend_url if chosen else None
            if legend is None or (server and host_of(legend) != connection_host):
                legend = _legend_graphic_url(base, layer.name, style, version)
            legends.append(legend)

        return MapRequest(template=template, legend_urls=legends, tile_size=size)


ADAPTER = WmsAdapter()
