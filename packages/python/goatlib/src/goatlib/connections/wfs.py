"""WFS: feature types are copied into GOAT, never drawn from the service.

Port of the web's ``parseWfs`` (``lib/utils/externalService.ts``), extended
with what a copy needs: the output formats, whether the service pages its
answers (``ImplementsResultPaging``) and how many features it returns at most
(``CountDefault``, ``DefaultMaxFeatures``), the namespace of each prefixed
type name, and the GetFeature requests themselves (``get_feature_url``).
Versions 2.0, 1.1 and 1.0 are read alike: elements are matched in any
namespace, and the 1.x spellings (``DefaultSRS``, ``SRS``,
``LatLongBoundingBox``, ``ResultFormat``) are read next to the 2.0 ones.

A static capabilities file (a path ending in ``.xml``) has no GetFeature
behind it, so its requests go to the GetFeature address the document names
(``get_map_base``). No DescribeFeatureType is requested: the copy never reads
a schema file. Documents are parsed only through ``documents.py``, which
imports defusedxml when it parses.

Each field is bounded by ``limits`` while the feature types are read, and
what each one holds is charged to a ``DescriptionBudget`` as it is built: a
namespace URI the document declares once is copied into every feature type
named with its prefix, so a small document cannot describe much more than it
holds.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from itertools import chain, islice
from typing import ClassVar
from urllib.parse import parse_qsl, urlsplit
from xml.etree.ElementTree import Element

from pydantic import BaseModel

from goatlib.connections.documents import (
    DocumentRefused,
    declared_namespaces,
    parse_xml,
)
from goatlib.connections.limits import (
    CRS_CODE_MAX_CHARS,
    CRS_LIST_MAX,
    MAX_LAYERS,
    NAME_MAX_CHARS,
    URL_MAX_CHARS,
    DescriptionBudget,
    check_description_size,
)
from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    Kind,
    MapRequest,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import (
    Bbox,
    capabilities_request_url,
    encode_query,
    finite_box,
    get_map_base_of,
    href,
    kind_of_root,
    local_name,
    normalise_crs,
    operation_gets,
    request_base,
    text_at,
    url_hostname,
)
from goatlib.connections.resources import LayerResource, WfsResource

# Features per GetFeature page: keeps one page under the object size DuckDB's
# read_json accepts.
PAGE_SIZE = 10_000

# How far past +-180 or +-90 a bound may lie and still count as on it.
_ROUNDING = 1e-9

# One code of a CRS or SRS element; several may be separated by whitespace.
_CRS_TOKEN = re.compile(r"\S+")
# CRS84 in any spelling: CRS:84, OGC:CRS84, the OGC URN and URL.
_CRS84 = re.compile(r"(?:^|[:/])CRS:?84$", re.IGNORECASE)

# What a GetFeature request sets itself; the same parameter typed into the
# address is dropped, so the server never sees it twice.
_GET_FEATURE_PARAMS = frozenset(
    {
        "service",
        "version",
        "request",
        "typename",
        "typenames",
        "namespace",
        "namespaces",
        "outputformat",
        "srsname",
        "startindex",
        "count",
        "maxfeatures",
    }
)


def _is_20(version: str | None) -> bool:
    return (version or "2.0.0").startswith("2")


def _coordinate(value: float, limit: float) -> float | None:
    """A longitude (``limit`` 180) or latitude (90); None outside its range.
    A value past the bound by no more than float rounding
    (``-180.00000000000003``) is the bound itself."""
    if abs(value) <= limit:
        return value
    if abs(value) <= limit + _ROUNDING:
        return limit if value > 0 else -limit
    return None


def _wgs84(values: Sequence[str | None]) -> Bbox | None:
    """West, south, east, north from four numbers (``finite_box``, a decimal
    comma read as a point as QGIS reads it); None unless all four are inside
    the longitude and latitude ranges."""
    box = finite_box(values)
    if box is None:
        return None
    west, south, east, north = (
        _coordinate(value, limit)
        for value, limit in zip(box, (180, 90, 180, 90), strict=True)
    )
    if west is None or south is None or east is None or north is None:
        return None
    return (west, south, east, north)


def _bbox(feature_type: Element) -> Bbox | None:
    """The WGS84 bounds: ``WGS84BoundingBox`` corners (1.1, 2.0), else the
    1.0 ``LatLongBoundingBox``. Some servers write the latter in the type's
    own projection, so either counts only inside the WGS84 ranges."""
    box = feature_type.find("{*}WGS84BoundingBox")
    if box is not None:
        lower = (text_at(box, "{*}LowerCorner") or "").split()
        upper = (text_at(box, "{*}UpperCorner") or "").split()
        if len(lower) < 2 or len(upper) < 2:
            return None
        return _wgs84([lower[0], lower[1], upper[0], upper[1]])
    box = feature_type.find("{*}LatLongBoundingBox")
    if box is None:
        return None
    return _wgs84([box.get(name) for name in ("minx", "miny", "maxx", "maxy")])


def _namespaces(body: bytes, prefixes: set[str]) -> dict[str, str]:
    """Prefix to URI of the namespaces the document declares for these
    prefixes (``declared_namespaces``: the first declaration of a prefix
    wins, read with the parser and the refusals of ``parse_xml``). A URI
    longer than ``URL_MAX_CHARS`` is dropped once here, not in every feature
    type that names its prefix, and no later declaration replaces it."""
    found = declared_namespaces(body, prefixes)
    return {prefix: uri for prefix, uri in found.items() if len(uri) <= URL_MAX_CHARS}


def _capped(
    raws: Iterable[str],
    slot: Callable[[str], str | None],
    *,
    read: Callable[[str], str | None] = lambda raw: raw,
    may_slot: Callable[[str], bool] = lambda raw: True,
) -> list[str]:
    """The values ``read`` makes of the raw values (None drops one), each
    once, in their order, at most ``CRS_LIST_MAX``.

    The first value of each ``slot`` is kept wherever it comes; the others
    fill the room left, first come first kept. Only what is kept is
    remembered, so a long list costs time, never memory, and a raw value is
    not read again once it was kept, nor once the list is full unless
    ``may_slot`` says its value could take a slot.
    """
    slots: dict[str, tuple[int, str]] = {}
    others: dict[str, int] = {}
    kept_raws: set[str] = set()
    for position, raw in enumerate(raws):
        if raw in kept_raws or (len(others) == CRS_LIST_MAX and not may_slot(raw)):
            continue
        value = read(raw)
        if value is None:
            continue
        key = slot(value)
        if key is not None and key not in slots:
            slots[key] = (position, value)
        elif (
            len(others) < CRS_LIST_MAX
            and value not in others
            and all(value != kept for _, kept in slots.values())
        ):
            others[value] = position
        else:
            continue
        kept_raws.add(raw)
    room = CRS_LIST_MAX - len(slots)
    kept = [
        *slots.values(),
        *((position, value) for value, position in islice(others.items(), room)),
    ]
    return [value for _, value in sorted(kept)]


def _srs_slot(code: str) -> str | None:
    """What a copy may ask for as ``SRSNAME`` before the default CRS: CRS84,
    else EPSG:4326."""
    if code == "EPSG:4326":
        return "EPSG:4326"
    return "CRS84" if _CRS84.search(code) else None


def _code(raw: str) -> str | None:
    """The code normalised; None when it is longer than ``CRS_CODE_MAX_CHARS``."""
    code = normalise_crs(raw)
    return code if len(code) <= CRS_CODE_MAX_CHARS else None


def _crs(texts: Iterable[str | None]) -> list[str]:
    """The codes the texts name (several may be separated by whitespace),
    normalised and capped by ``_capped``: CRS84 and EPSG:4326 are kept
    wherever they are listed, the default CRS comes first. A raw code that
    normalises to either ends in its number, so once the list is full no
    other is normalised."""
    return _capped(
        (token.group() for text in texts for token in _CRS_TOKEN.finditer(text or "")),
        _srs_slot,
        read=_code,
        may_slot=lambda raw: raw.endswith(("84", "4326")),
    )


def _layer(
    feature_type: Element,
    name: str,
    namespaces: Mapping[str, str],
    budget: DescriptionBudget,
) -> ServiceLayer:
    """The feature type named ``name`` (at most ``NAME_MAX_CHARS``), its title
    cut to ``NAME_MAX_CHARS``; the abstract is its own text and kept whole,
    as a WMTS layer keeps it. At most ``CRS_LIST_MAX`` codes are kept, those
    a copy asks for as ``SRSNAME`` (CRS84, EPSG:4326) wherever they are
    listed. What the feature type holds is charged to ``budget`` before it is
    built, the namespace URI it shares with others included."""
    declared = (
        text_at(feature_type, "{*}DefaultCRS")
        or text_at(feature_type, "{*}DefaultSRS")
        or text_at(feature_type, "{*}SRS")
    )
    other = (
        element.text
        for tag in ("OtherCRS", "OtherSRS")
        for element in feature_type.iterfind(f"{{*}}{tag}")
    )
    crs = _crs(chain((declared,), other))
    # Some services list several in one element; the first is the default,
    # kept as the service writes it unless that is too long for a code.
    first = _CRS_TOKEN.search(declared or "")
    default_crs = (
        first.group() if first and len(first.group()) <= CRS_CODE_MAX_CHARS else None
    )
    prefix, colon, _ = name.partition(":")
    # An empty prefix (":name") never stands for the default namespace.
    uri = namespaces.get(prefix) if colon and prefix else None
    namespace = (prefix, uri) if uri else None
    title = (text_at(feature_type, "{*}Title") or name)[:NAME_MAX_CHARS]
    abstract = text_at(feature_type, "{*}Abstract")
    budget.charge(name, title, abstract, default_crs, *(namespace or ()))
    budget.charge(*crs, entries=0)
    # No projection is refused: the copy reprojects the features.
    return ServiceLayer(
        name=name,
        title=title,
        abstract=abstract,
        bbox=_bbox(feature_type),
        crs=crs,
        default_crs=default_crs,
        namespace=namespace,
    )


def _output_formats(root: Element) -> list[str]:
    """The GetFeature ``outputFormat`` values (1.1, 2.0), then the children
    of the 1.0 ``ResultFormat``, each once: at most ``CRS_LIST_MAX`` (no
    bound of its own), the first naming JSON kept wherever it is listed, so
    the copy can still take the JSON path."""
    parameter = (
        "{*}OperationsMetadata/{*}Operation[@name='GetFeature']"
        "/{*}Parameter[@name='outputFormat']"
    )
    result_format = "{*}Capability/{*}Request/{*}GetFeature/{*}ResultFormat/*"

    def values() -> Iterator[str]:
        for element in root.iterfind(parameter):
            for value in element.iterfind(".//{*}Value"):
                yield (value.text or "").strip()
        for element in root.iterfind(result_format):
            yield local_name(element.tag).strip()

    return _capped(
        (value for value in values() if value),
        lambda value: "json" if "json" in value.lower() else None,
    )


def _constraint_values(root: Element, name: str) -> list[str]:
    """The values of the constraints called ``name``, service-wide ones
    first, then those of GetFeature: each one's ``DefaultValue``, else its
    first ``Value`` (OWS 1.0 writes the value bare)."""
    operations = root.find("{*}OperationsMetadata")
    if operations is None:
        return []
    constraints = operations.findall(f"{{*}}Constraint[@name='{name}']")
    constraints += operations.findall(
        f"{{*}}Operation[@name='GetFeature']/{{*}}Constraint[@name='{name}']"
    )
    values = []
    for constraint in constraints:
        value = text_at(constraint, ".//{*}DefaultValue") or text_at(
            constraint, ".//{*}Value"
        )
        if value:
            values.append(value)
    return values


def _count_default(root: Element) -> int | None:
    """The most features one answer holds, as the service advertises it;
    None when it names no positive number."""
    for value in _constraint_values(root, "CountDefault") + _constraint_values(
        root, "DefaultMaxFeatures"
    ):
        try:
            count = int(value)
        except ValueError:
            continue
        if count > 0:
            return count
    return None


def _get_feature_base(address: str, root: Element) -> str | None:
    """For capabilities read from a static file (a path ending in ``.xml``),
    the address GetFeature requests are built on: the first usable GetFeature
    ``Get`` address the document names (``request_base``), on whatever host,
    the 1.1 and 2.0 ones before the 1.0 ones. None for a service address
    (requests go to the address itself) and for a document that names no
    usable one: none http or https, or each longer than ``URL_MAX_CHARS``
    before or after its query is encoded again."""
    if not urlsplit(address.strip()).path.lower().endswith(".xml"):
        return None
    # 1.1 and 2.0 name it in an xlink:href, 1.0 in an onlineResource.
    ows = (href(get) for get in operation_gets(root, "GetFeature"))
    v10 = (
        href(get, "onlineResource")
        for get in root.iterfind(
            "{*}Capability/{*}Request/{*}GetFeature/{*}DCPType/{*}HTTP/{*}Get"
        )
    )
    return request_base(chain(ows, v10))


def _capabilities(address: str, documents: Mapping[str, FetchedDocument]) -> bytes:
    """The capabilities body for this address; ``ServiceRefused("unreachable")``
    when it was not fetched or the fetch failed."""
    document = documents.get(capabilities_request_url(address, "wfs"))
    if document is None:
        raise ServiceRefused("unreachable")
    status = document.status
    if document.body is None or document.failure or (status or 200) >= 400:
        raise ServiceRefused("unreachable", upstream_status=status)
    return document.body


class WfsAdapter:
    kind: ClassVar[Kind] = "wfs"
    resource_model: ClassVar[type[BaseModel]] = WfsResource

    def detect(self, address: str) -> ServiceDescription | None:
        """None: a WFS is always read from its capabilities."""
        return None

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        """The capabilities until they are fetched, then nothing."""
        url = capabilities_request_url(address, "wfs")
        return [] if url in have else [url]

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The feature types of the capabilities.

        ``ServiceRefused``: ``unrecognised`` for a document that is not WFS
        capabilities, ``empty`` for one without a feature type named in at
        most ``NAME_MAX_CHARS``, ``invalid`` when no GetFeature address the
        document names is used and the address's own is longer than
        ``URL_MAX_CHARS``. ``DocumentRefused`` propagates, and
        ``DocumentRefused("too_large")`` comes for a document with more than
        ``MAX_LAYERS`` feature type elements, for feature types past the
        ``DescriptionBudget`` while they are built, and for a description
        that fails ``check_description_size``.
        """
        body = _capabilities(address, documents)
        root = parse_xml(body)
        if kind_of_root(root) != "wfs":
            raise ServiceRefused("unrecognised")
        elements = root.findall("{*}FeatureTypeList/{*}FeatureType")
        if len(elements) > MAX_LAYERS:
            raise DocumentRefused("too_large")
        feature_types = [
            (feature_type, name)
            for feature_type in elements
            if (name := text_at(feature_type, "{*}Name"))
            and len(name) <= NAME_MAX_CHARS
        ]
        if not feature_types:
            raise ServiceRefused("empty")
        get_map_base = _get_feature_base(address, root)
        if get_map_base is None and len(get_map_base_of(address)) > URL_MAX_CHARS:
            raise ServiceRefused("invalid")
        prefixes = {
            prefix
            for _, name in feature_types
            if (prefix := name.partition(":")[0]) and ":" in name
        }
        namespaces = _namespaces(body, prefixes) if prefixes else {}
        version = (root.get("version") or "").strip() or None
        output_formats = _output_formats(root)
        json_format = next(
            (value for value in output_formats if "json" in value.lower()), None
        )
        budget = DescriptionBudget()
        # Held once by the description, the JSON one again as json_format.
        budget.charge(*output_formats, json_format, entries=0)
        layers = [
            _layer(feature_type, name, namespaces, budget)
            for feature_type, name in feature_types
        ]
        paging = any(
            value.upper() == "TRUE"
            for value in _constraint_values(root, "ImplementsResultPaging")
        )
        title = (
            text_at(root, "{*}ServiceIdentification/{*}Title")
            or text_at(root, "{*}Service/{*}Title")
            or url_hostname(urlsplit(address.strip()))
        )
        description = ServiceDescription(
            kind="wfs",
            address=address.strip(),
            title=title,
            multiple=False,
            mode="copy",
            direct=False,
            version=version,
            get_map_base=get_map_base,
            provider=text_at(root, "{*}ServiceProvider/{*}ProviderName"),
            layers=layers,
            output_formats=output_formats,
            json_format=json_format,
            # A 1.x GetFeature carries no STARTINDEX (``get_feature_url``), so
            # only a 2.0 service is paged.
            paging=paging and _is_20(version),
            count_default=_count_default(root),
        )
        check_description_size(description)
        return description

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        """The first named feature type, in the CRS the service names first."""
        if not names:
            raise ValueError("a WFS resource names one feature type")
        layer = description.layer(names[0])
        return WfsResource(type_name=names[0], srs=layer.default_crs if layer else None)

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """None: features are copied into GOAT, not drawn from the service."""
        return None


def get_feature_url(
    description: ServiceDescription,
    resource: WfsResource,
    *,
    output_format: str | None,
    start_index: int | None,
    count: int | None,
    srs_name: str | None,
) -> str:
    """The GetFeature request for one page of the feature type.

    Built on ``description.get_map_base`` (the address a static capabilities
    file names) or else ``get_map_base_of(description.address)``, the
    server's own parameters kept. 2.0 names the type in ``TYPENAMES`` and pages with
    ``STARTINDEX`` and ``COUNT``; 1.x names it in ``TYPENAME`` and has only
    ``MAXFEATURES`` (from ``count``; ``start_index`` is not sent). A prefixed
    type name carries its namespace (``NAMESPACES=xmlns(p,uri)``, 1.x
    ``NAMESPACE=xmlns(p=uri)``), which deegree needs to resolve the prefix.
    A description without a version is asked as 2.0.
    """
    version = description.version or "2.0.0"
    is_20 = _is_20(version)
    base_url = description.get_map_base or get_map_base_of(description.address)
    base, _, query = base_url.partition("?")
    pairs = [
        (name, value)
        for name, value in parse_qsl(query, keep_blank_values=True)
        if name.lower() not in _GET_FEATURE_PARAMS
    ]
    pairs += [
        ("SERVICE", "WFS"),
        ("VERSION", version),
        ("REQUEST", "GetFeature"),
        ("TYPENAMES" if is_20 else "TYPENAME", resource.type_name),
    ]
    layer = description.layer(resource.type_name)
    if layer is not None and layer.namespace is not None:
        prefix, uri = layer.namespace
        if is_20:
            pairs.append(("NAMESPACES", f"xmlns({prefix},{uri})"))
        else:
            pairs.append(("NAMESPACE", f"xmlns({prefix}={uri})"))
    if output_format is not None:
        pairs.append(("OUTPUTFORMAT", output_format))
    if srs_name is not None:
        pairs.append(("SRSNAME", srs_name))
    if is_20:
        if start_index is not None:
            pairs.append(("STARTINDEX", str(start_index)))
        if count is not None:
            pairs.append(("COUNT", str(count)))
    elif count is not None:
        pairs.append(("MAXFEATURES", str(count)))
    return f"{base}?{encode_query(pairs)}"


ADAPTER = WfsAdapter()
