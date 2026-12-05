"""The rules every OGC adapter shares: projections, the capabilities request,
the GetMap base and what kind of document came back, and the readers every
adapter reads a capabilities document with (names without their namespace,
text, links, numbers, the addresses requests are built on).

Ports of the web's ``lib/utils/externalService.ts``. Standard library and
goatlib.connections only, so core can import it on the slim image; the
documents are parsed with ``documents.parse_xml``, which imports defusedxml
when it runs.

Query strings built here are encoded the way the web's ``URLSearchParams``
encodes them (``encode_query``), so a template built here is byte-equal to the
one the web built for the same layer. Unlike ``address.normalize_address``,
which keeps every kept parameter exactly as typed, these functions decode the
query and encode it again: ``map=/srv/city.map`` becomes
``map=%2Fsrv%2Fcity.map``. A static capabilities file is the exception: no
request is built on it, so ``capabilities_request_url`` keeps its query as
typed.
"""

import math
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Literal
from urllib.parse import (
    SplitResult,
    parse_qsl,
    quote,
    quote_plus,
    unquote,
    unquote_plus,
    urlsplit,
    urlunsplit,
)
from xml.etree.ElementTree import Element

from goatlib.connections.address import OGC_REQUEST_PARAMS
from goatlib.connections.documents import parse_xml
from goatlib.connections.limits import URL_MAX_CHARS
from goatlib.connections.model import Kind, ServiceDescription, ServiceRefused

OgcKind = Literal["wms", "wmts", "wfs"]
# West, south, east, north.
Bbox = tuple[float, float, float, float]

# The attribute OGC documents write a link in.
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

# Parameters GOAT sets itself on a capabilities or GetMap request; anything
# else on an address belongs to the server. outputFormat too: GeoServer applies
# it to GetMap and answers every tile with XML (GeoLibre).
CAPABILITIES_PARAMS: frozenset[str] = frozenset(
    {"service", "request", "version", "acceptversions", "outputformat"}
)

_DEFAULT_PORTS = {"http": 80, "https": 443}
_EPSG = re.compile(r"EPSG[:/]", re.IGNORECASE)
# The code after the authority: the last number, behind a ":" or "/". Every
# attempt starts at a separator, so the search stays linear. ASCII digits
# only, as the web's \d.
_EPSG_CODE = re.compile(r"[:/]([0-9]+)$")
# What the web's URL parser refuses in a host: whitespace, C0 controls, DEL
# and <>"\^|. Braces stay allowed ({s}.tile.example.org).
_FORBIDDEN_HOST = re.compile(r'[\s\x00-\x1f\x7f<>"\\^|]')
_WEB_MERCATOR = re.compile(r"(?:^|:)(?:3857|900913|102100|102113)$")
_EXTENSION = re.compile(r"\.[^/.]+$")


def normalise_crs(crs: str) -> str:
    """Any EPSG spelling as ``EPSG:<code>``, the code being the last number.

    ``EPSG:3857``, ``urn:ogc:def:crs:EPSG::3857``, the versioned
    ``urn:ogc:def:crs:EPSG:6.18:3:3857`` and
    ``http://www.opengis.net/def/crs/EPSG/0/3857`` all give ``EPSG:3857``.
    Anything else (``CRS:84``) comes back stripped and otherwise unchanged.
    """
    text = crs.strip()
    authority = _EPSG.search(text)
    if authority:
        code = _EPSG_CODE.search(text, authority.end() - 1)
        if code:
            return f"EPSG:{code.group(1)}"
    return text


def is_web_mercator(crs: str) -> bool:
    """Whether the CRS is Web Mercator under one of its codes (3857, 900913,
    102100, 102113), in any spelling."""
    return _WEB_MERCATOR.search(normalise_crs(crs)) is not None


def crs_list(text: str | None) -> list[str]:
    """The CRS a CRS or SRS element names, normalised, each once, in order.

    Some services list several in one element, separated by whitespace (QGIS
    and OWSLib split them too).
    """
    return list(
        dict.fromkeys(crs for crs in map(normalise_crs, (text or "").split()) if crs)
    )


def encode_query(pairs: Iterable[tuple[str, str]]) -> str:
    """The query ``URLSearchParams.toString()`` gives for these pairs.

    Letters, digits and ``*-._`` stay, a space becomes ``+`` and everything
    else is percent-encoded from UTF-8 in upper case (``/`` is ``%2F``, ``,``
    is ``%2C``, ``~`` is ``%7E``).
    """
    return "&".join(
        f"{_form_encode(name)}={_form_encode(value)}" for name, value in pairs
    )


def _form_encode(text: str) -> str:
    # quote_plus also keeps "~", which the form encoding escapes.
    return quote_plus(text, safe="*").replace("~", "%7E")


def request_value(text: str) -> str:
    """A value as GOAT writes it into a request by hand (the WMS GetMap and
    GetLegendGraphic templates): percent-encoded from UTF-8, with ``/`` and
    ``:`` kept, so ``image/png`` and ``ws:roads`` read as the web wrote them
    while a ``+``, a space, ``&`` or ``#`` cannot change the query."""
    return quote(text, safe="/:")


def _query_pairs(query: str) -> list[tuple[str, str]]:
    """The decoded pairs of a raw query, as ``URLSearchParams`` reads them:
    ``+`` is a space, empty segments are skipped, a bare name has value ""."""
    return parse_qsl(query, keep_blank_values=True)


def query_segments(url: str) -> Iterator[tuple[str, int, int]]:
    """Each raw ``&`` segment of the URL's query, in order: its name decoded
    and in lower case, where the name ends (the ``=``, or the segment's end
    without one) and where the segment ends. The fragment is not read.

    The URL is scanned once and never decoded or encoded as a whole, so a
    segment found here is replaced in place (``replace_segment_value``) with
    every other byte kept as written.
    """
    end = url.find("#")
    if end < 0:
        end = len(url)
    start = url.find("?", 0, end) + 1
    if not start:
        return
    while start <= end:
        stop = url.find("&", start, end)
        if stop < 0:
            stop = end
        name_end = url.find("=", start, stop)
        if name_end < 0:
            name_end = stop
        yield unquote_plus(url[start:name_end]).lower(), name_end, stop
        start = stop + 1


def segment_value(url: str, name_end: int, stop: int) -> str:
    """The decoded value of a ``query_segments`` segment; "" for a segment
    without ``=``."""
    # Empty for a parameter without "=": the slice starts past its end.
    return unquote_plus(url[name_end + 1 : stop])


def replace_segment_value(url: str, name_end: int, stop: int, value: str) -> str:
    """The URL with a ``query_segments`` segment's value replaced by ``value``
    as given (already encoded): ``name_end + 1 + len(value) + len(url) -
    stop`` characters long."""
    return f"{url[:name_end]}={value}{url[stop:]}"


def http_address(address: str) -> SplitResult:
    """The parts of an http or https address with a host, or
    ``ServiceRefused("invalid")``; also for a host with whitespace, a control
    character or one of ``<>"\\^|``."""
    try:
        split = urlsplit(address.strip())
        split.port  # raises ValueError for a port that is no number
    except ValueError:
        raise ServiceRefused("invalid") from None
    host = split.hostname
    if split.scheme not in _DEFAULT_PORTS or not host or _FORBIDDEN_HOST.search(host):
        raise ServiceRefused("invalid")
    return split


def is_http(address: str) -> bool:
    """Whether ``http_address`` accepts the address."""
    try:
        http_address(address)
    except ServiceRefused:
        return False
    return True


def url_hostname(split: SplitResult) -> str:
    """The host as the web's ``url.hostname`` gives it: lower case, an IPv6
    literal in brackets; "" when there is none."""
    host = split.hostname or ""
    return f"[{host}]" if ":" in host else host


def _origin_and_path(split: SplitResult) -> str:
    """The address without query and fragment, close to the web's
    ``url.origin + url.pathname``: host in lower case, the default port and
    any user info dropped, an empty path as ``/``. Unlike the web's ``URL``,
    path and host are kept as typed, neither percent-encoded nor resolved
    (``/kärten/``, ``/../``, an IDN host); httpx encodes them on send."""
    host = url_hostname(split)
    port = split.port
    if port is not None and port != _DEFAULT_PORTS.get(split.scheme):
        host = f"{host}:{port}"
    return f"{split.scheme}://{host}{split.path or '/'}"


def _with_query(base: str, pairs: list[tuple[str, str]]) -> str:
    return f"{base}?{encode_query(pairs)}" if pairs else base


def get_map_base_of(address: str) -> str:
    """The address GetMap (and GetTile, GetFeature) requests are built on.

    The parameters in ``CAPABILITIES_PARAMS`` are removed, in any case; the
    server's own (MapServer's ``map=``, or a ``LAYERS=`` the user typed) stay
    in order, or every tile request would reach another map than the one that
    was browsed. The query is encoded again with ``encode_query``. Expects an
    http or https address.
    """
    split = urlsplit(address.strip())
    kept = [
        (name, value)
        for name, value in _query_pairs(split.query)
        if name.lower() not in CAPABILITIES_PARAMS
    ]
    return _with_query(_origin_and_path(split), kept)


def request_base(hrefs: Iterable[str | None]) -> str | None:
    """``get_map_base_of`` the first usable of these addresses, None when
    none is: usable is http or https with a host (``http_address``), not
    blank, and at most ``URL_MAX_CHARS`` long both as given and once its
    query is encoded again, as every layer's template is built on it.

    An address is measured as given: whether whitespace around it counts is
    the caller's choice. Each address is read only once the ones before it
    were refused.
    """
    for href in hrefs:
        if href is None or not href.strip() or len(href) > URL_MAX_CHARS:
            continue
        try:
            http_address(href)
            base = get_map_base_of(href)
        except (ServiceRefused, ValueError):
            continue
        if len(base) <= URL_MAX_CHARS:
            return base
    return None


def _static_file(split: SplitResult) -> str:
    """A static file's address without the OGC request parameters a pasted
    request left on it and without a fragment. Every other query segment
    stays exactly as typed, never decoded or encoded again, and so do host
    and path (the scheme comes back in lower case): the server answers the
    file as it is named, and may refuse it with a request's parameters on
    it. An empty segment is dropped."""
    kept = [
        segment
        for segment in split.query.split("&")
        if segment
        and unquote_plus(segment.partition("=")[0]).lower() not in OGC_REQUEST_PARAMS
    ]
    return urlunsplit(split._replace(query="&".join(kept), fragment=""))


def capabilities_request_url(address: str, kind: OgcKind | None = None) -> str:
    """The address a service's capabilities are read from.

    One that already asks for them (``REQUEST=GetCapabilities``, in any case)
    is used as typed. One that asks for something else (a pasted GetMap,
    GetTile or GetFeature) loses every OGC request parameter first
    (``OGC_REQUEST_PARAMS``, matched by decoded name in any case).

    A static ``.xml`` document is read as the file: used as typed, or for a
    pasted request without its OGC request parameters and its fragment
    (``_static_file``), and nothing is appended. Any other address then gets
    ``SERVICE`` (``kind``, or the guess on the address as typed: WFS when it
    mentions "wfs", WMTS when "wmts", else WMS) and
    ``REQUEST=GetCapabilities``, a typed ``SERVICE`` replaced. No version is
    added: some services refuse an ``ACCEPTVERSIONS`` list outright, and
    without one each answers its default version, which the adapters read
    (WFS 1.0, 1.1 and 2.0 alike); a ``VERSION`` or ``ACCEPTVERSIONS`` the
    address names stays as typed. ``ServiceRefused("invalid")`` for an
    address that is not http or https.
    """
    typed = address.strip()
    split = http_address(typed)
    pairs = _query_pairs(split.query)
    request = next((value for name, value in pairs if name.lower() == "request"), None)
    if request is not None and request.lower() == "getcapabilities":
        return typed
    if split.path.lower().endswith(".xml"):
        return typed if request is None else _static_file(split)
    if request is not None:
        pairs = [
            (name, value)
            for name, value in pairs
            if name.lower() not in OGC_REQUEST_PARAMS
        ]
    hint = f"{split.path}?{split.query}".lower()
    guess: OgcKind = "wfs" if "wfs" in hint else "wmts" if "wmts" in hint else "wms"
    service = kind or guess
    pairs = [(name, value) for name, value in pairs if name.lower() != "service"]
    pairs += [("SERVICE", service.upper()), ("REQUEST", "GetCapabilities")]
    return _with_query(_origin_and_path(split), pairs)


def _root(body: bytes) -> Element | None:
    """The root element, None for a document that is not XML.
    ``DocumentRefused`` propagates."""
    try:
        return parse_xml(body)
    except ServiceRefused:
        return None


def kind_of_root(root: Element) -> OgcKind | None:
    """Which capabilities document this root element starts, by its name in
    any namespace (a WMTS one in an opengis.net/wmts namespace); None for any
    other. For an adapter that has the parsed root already."""
    # "{namespace}name", or the bare name of a document without a namespace.
    namespace, _, name = root.tag.rpartition("}")
    if name in ("WMS_Capabilities", "WMT_MS_Capabilities"):
        return "wms"
    if name == "WFS_Capabilities":
        return "wfs"
    if name == "Capabilities" and "opengis.net/wmts" in namespace:
        return "wmts"
    return None


def kind_of_document(body: bytes) -> OgcKind | None:
    """Which capabilities document this is, by its root element
    (``kind_of_root``); None for anything else, a document that is not XML
    included.

    ``DocumentRefused`` (``documents.check_document``) propagates.
    """
    root = _root(body)
    return None if root is None else kind_of_root(root)


def document_version(body: bytes) -> str | None:
    """The root element's ``version`` attribute; None when it has none or the
    document is not XML. ``DocumentRefused`` propagates."""
    root = _root(body)
    return None if root is None else root.get("version")


def file_stem(split: SplitResult) -> str:
    """The decoded name of the file the path ends in, without its extension;
    the host when there is none."""
    name = split.path.rsplit("/", 1)[-1]
    return unquote(_EXTENSION.sub("", name)) or url_hostname(split)


def direct_description(kind: Kind, address: str, title: str) -> ServiceDescription:
    """The description of an address that is itself the layer (a tile
    template, a COG): no documents, no layers to pick."""
    return ServiceDescription(
        kind=kind,
        address=address.strip(),
        title=title,
        multiple=False,
        mode="live",
        direct=True,
    )


# Reading a capabilities document. Elements are matched by their name in any
# namespace, as OpenLayers and QGIS read them: servers mix the namespaces of
# versions and vendors.


def local_name(tag: str) -> str:
    """An element's name without its namespace."""
    return tag.rpartition("}")[2]


def children_by_name(element: Element) -> dict[str, list[Element]]:
    """An element's children by name without namespace, each list in document
    order. One pass instead of an ElementPath lookup per name, which a large
    layer tree would pay for every layer."""
    children: dict[str, list[Element]] = {}
    for child in element:
        if isinstance(child.tag, str):
            children.setdefault(local_name(child.tag), []).append(child)
    return children


def first_text(children: Mapping[str, list[Element]], name: str) -> str | None:
    """The stripped text of the first child of this name in
    ``children_by_name``, as ``findtext`` reads it; None when there is none
    or it is empty."""
    found = children.get(name)
    text = (found[0].text or "").strip() if found else ""
    return text or None


def text_at(element: Element | None, path: str) -> str | None:
    """The stripped text of the first element at ``path``, as ``findtext``
    reads it (the element's own text, not its children's); None when there
    is none or it is empty."""
    if element is None:
        return None
    text = (element.findtext(path) or "").strip()
    return text or None


def all_text(element: Element | None) -> str:
    """The text of the element and of everything in it, joined and stripped,
    as OpenLayers reads WMTS capabilities; "" for no element."""
    return "" if element is None else "".join(element.itertext()).strip()


def child_all_text(parent: Element, name: str) -> str:
    """``all_text`` of the first child of this name."""
    return all_text(parent.find(f"{{*}}{name}"))


def href(element: Element | None, attribute: str = XLINK_HREF) -> str | None:
    """The stripped link an element names in ``xlink:href`` (or in another
    attribute, as WFS 1.0's ``onlineResource``); None when there is none or
    it is empty."""
    link = (element.get(attribute) or "").strip() if element is not None else ""
    return link or None


def operation_gets(root: Element, operation: str) -> Iterator[Element]:
    """The ``Get`` endpoints of every OWS ``Operation`` of this name, in
    document order (``OperationsMetadata/Operation/DCP/HTTP/Get``): where
    WMTS and WFS 1.1 and 2.0 name the addresses their requests go to."""
    return root.iterfind(
        f"{{*}}OperationsMetadata/{{*}}Operation[@name='{operation}']"
        "/{*}DCP/{*}HTTP/{*}Get"
    )


def finite_number(text: str | None, *, decimal_comma: bool = False) -> float | None:
    """The text as a finite number; None for anything else. With
    ``decimal_comma`` a comma reads as a point, as QGIS reads WMS and WFS
    bounding boxes; WMTS numbers are read as OpenLayers reads them, without."""
    if text is None:
        return None
    if decimal_comma:
        text = text.strip().replace(",", ".")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def finite_box(values: Iterable[str | None]) -> Bbox | None:
    """West, south, east, north from four texts read by ``finite_number``
    with a decimal comma; None unless all four are numbers."""
    west, south, east, north = (
        finite_number(value, decimal_comma=True) for value in values
    )
    if west is None or south is None or east is None or north is None:
        return None
    return (west, south, east, north)
