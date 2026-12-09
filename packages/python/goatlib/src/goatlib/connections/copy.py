"""WFS copies: a feature type's GetFeature pages, downloaded with our own
client and read from the local files.

Every request goes through ``UpstreamClient`` (the guard, the pinned address,
the sign-in, size and time limits, redaction), and every page is checked
before a reader opens it: an OGC exception report refuses the copy with the
service's text (redacted), and a page without features ends the paging. The
readers only ever get a local path: DuckDB reads JSON (``read_json``, no
GDAL) and simple GML (``ST_Read``), and when DuckDB finds no geometry in the
GML the same pages are read with pyogrio, whose wheel brings its own GDAL.
Neither is handed a URL or a ``WFS:`` connection string, and both get
``DOWNLOAD_SCHEMA=NO``: without it GDAL fetches the application schema a
WFS answer names in ``xsi:schemaLocation`` itself, past the guard. No schema
is requested (no DescribeFeatureType) and none is needed.

pyogrio cannot be told which GDAL driver to use (no driver parameter, and
``GDAL_SKIP`` only counts before GDAL registers its drivers, at import), and
GDAL's OGR VRT driver reads the files and addresses a VRT document names.
So every GML page must be one FeatureCollection, read to its end, with
nothing but the XML declaration before it and nothing after it
(``scan_gml_page``): GDAL then can only read it as GML. DuckDB's reader is
limited to the GML driver as well.

Paging follows ``ImplementsResultPaging`` (``description.paging``):
``STARTINDEX`` advances by the features actually received, so a server that
silently answers fewer than asked costs one more request and loses nothing;
paging ends on an empty page or once ``numberMatched`` is reached. Without
paging one request asks for one feature more than the limit, never more than
the advertised cap (``count_default``), which strict servers refuse. A server
that ignores ``STARTINDEX`` (the same first feature again), or one that does
not page and answers exactly its advertised cap, or fewer features than its
own ``numberMatched``, refuses the copy instead of leaving it silently
truncated; the features read must be the features the pages hold. A paged
copy that ends early on an empty page is kept (counts may be estimates) and
logged.

Each route reads with one DuckDB thread under a memory limit; JSON pages are
counted by decoding one feature at a time and handed to DuckDB one feature
per line, never as one object, so memory follows a page's size, not its
whole parse.

Every route writes one parquet in EPSG:4326 with its geometry as WKT in a
``geometry`` column: ``convert_any`` reads a parquet through
``read_parquet`` and detects a WKT column there (``_detect_tabular_geometry``),
which assumes EPSG:4326 and refuses coordinates outside its bounds, so the
output and its ``DatasetMetadata`` (``vector``, the geometry type) are what an
import of a GeoJSON file gives. Coordinates that arrive in latitude order
under EPSG:4326 or CRS84 are turned before that (``_axis_decision``).

duckdb, pyogrio, pyarrow and the client (``fetch``, with httpx) belong to
goatlib's ``full`` and ``connections`` extras (the tools workers) and are
imported where they are used, so importing this module loads none of them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Literal
from xml.etree.ElementTree import Element, ParseError

from goatlib.connections.address import host_of
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.documents import DOCUMENT_MAX_BYTES, DocumentRefused
from goatlib.connections.inspect import exception_detail
from goatlib.connections.model import (
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import local_name, normalise_crs
from goatlib.connections.resources import WfsResource
from goatlib.connections.wfs import PAGE_SIZE, get_feature_url
from goatlib.io.config import parquet_copy_options
from goatlib.io.sql import sql_identifier, sql_literal
from goatlib.models.io import DatasetMetadata
from goatlib.utils.credentials import redact_secrets

if TYPE_CHECKING:
    import duckdb
    import pyarrow

    from goatlib.connections.fetch import UpstreamClient

logger = logging.getLogger(__name__)

# The most features one copy takes; a larger feature type is refused.
WFS_MAX_FEATURES = 500_000

# What a copy asks for when the feature type lists CRS84 in any spelling.
CRS84 = "urn:ogc:def:crs:OGC:1.3:CRS84"

CopyRoute = Literal["json", "gml", "gml_pyogrio"]

# CRS84 in the spellings wfs.py keeps for a copy: CRS:84, OGC:CRS84, the OGC
# URN and URL.
_CRS84 = re.compile(r"(?:^|[:/])CRS:?84$", re.IGNORECASE)
# CRS84 as GDAL writes it in WKT: pyogrio names a CRS without an EPSG code so.
_WKT_CRS84 = re.compile(r'(?:AUTHORITY|ID)\["OGC",\s*"CRS84"\]\]\s*$', re.IGNORECASE)
_EXCEPTION_REPORTS = frozenset({"ExceptionReport", "ServiceExceptionReport"})
# The children of a FeatureCollection holding one feature each; a
# featureMembers child holds any number.
_MEMBERS = frozenset({"member", "featureMember"})
_FEATURE_CONTAINERS = _MEMBERS | {"featureMembers"}
# The document elements of GDAL's OGR VRT and WFS drivers: a page holding
# one could make GDAL read other files or addresses.
_DRIVER_DOCUMENTS = frozenset({"OGRVRTDataSource", "OGRWFSDataSource"})
_JSON_WHITESPACE = re.compile(r"[ \t\n\r]*")
# The geometry column while a route builds its parquet; a feature property
# may be called "geometry".
_GEOMETRY = "__wfs_geometry"
# The longest file name a type name becomes (file systems allow 255 bytes).
_STEM_MAX = 120
# How far a WGS84 bounding box is widened before coordinates are compared
# with it: at least half a degree, else this share of its span.
_BBOX_MARGIN_DEGREES = 0.5
_BBOX_MARGIN_SHARE = 0.05
# What one route's DuckDB may hold before it spills to disk.
_MEMORY_LIMIT = "1GB"


@dataclass(frozen=True)
class CopyResult:
    """The copied features: ``convert_any``'s parquet and metadata, and the
    route that read them."""

    parquet: Path
    metadata: DatasetMetadata
    route: CopyRoute


@dataclass(frozen=True)
class GmlPage:
    """One downloaded page as the paging loop sees it: how many features it
    holds, the first one's identifier and the service's ``numberMatched``
    (None when it gives no number). JSON pages are described the same way."""

    path: Path
    count: int
    first_id: str | None
    number_matched: int | None


class CopyCapped(ValueError):  # noqa: N818
    """The service returns fewer features per request than the type holds and
    does not page, so the copy would be incomplete and is refused."""


class CopyTooLarge(ValueError):  # noqa: N818
    """The feature type holds more features than a copy may take
    (``WFS_MAX_FEATURES``)."""


class CopyEmpty(ValueError):  # noqa: N818
    """The feature type answered no features on its first page: an import
    refuses it, a refresh holds it as zero rows."""


class _FirstPageRefused(ServiceRefused):
    """Every JSON output format answered the first page with an exception
    report: the copy takes the GML route instead."""


def srs_name_for(layer: ServiceLayer) -> str | None:
    """The ``SRSNAME`` a copy asks for: CRS84 when the feature type lists it
    in any spelling, else ``EPSG:4326`` when it lists that, else its default
    CRS as the service writes it (None when it names none: no ``SRSNAME`` is
    sent). A strict server never gets a CRS it did not offer."""
    codes = [layer.default_crs, *layer.crs]
    if any(code and _CRS84.search(code.strip()) for code in codes):
        return CRS84
    if "EPSG:4326" in layer.crs:
        return "EPSG:4326"
    return layer.default_crs


def _lon_lat_crs(crs: str | None) -> bool:
    """Whether ``crs`` is EPSG:4326 or CRS84, in any spelling."""
    if not crs:
        return False
    text = crs.strip()
    return bool(
        normalise_crs(text) == "EPSG:4326"
        or _CRS84.search(text)
        or _WKT_CRS84.search(text)
    )


def _file_stem(type_name: str) -> str:
    """The file name a type name becomes: ``:`` and every other character
    that is not a letter, digit, ``.``, ``_`` or ``-`` replaced by ``_``, so
    no type name reaches outside its page's directory."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", type_name)[:_STEM_MAX] or "features"


def _redacted(text: str, auth: UpstreamAuth) -> str:
    return redact_secrets(text, auth.secrets())


def _layer(
    description: ServiceDescription, resource: WfsResource, auth: UpstreamAuth
) -> ServiceLayer:
    layer = description.layer(resource.type_name)
    if layer is None:
        raise ValueError(
            _redacted(f"The service does not offer {resource.type_name}", auth)
        )
    return layer


def _check_host(
    description: ServiceDescription, resource: WfsResource, auth: UpstreamAuth
) -> None:
    """Refuses a copy whose GetFeature requests would go to another host than
    the connection's (``auth.host``, ``service_host(connection.url)``): a
    static capabilities file may name a GetFeature address anywhere, and the
    copy would send its requests, in the connection's name, there."""
    url = get_feature_url(
        description,
        resource,
        output_format=None,
        start_index=None,
        count=None,
        srs_name=None,
    )
    if host_of(url) != auth.host:
        raise ValueError(
            "The service's GetFeature address is on another host than the "
            "connection, so its features are not copied"
        )


# Downloads


async def _download(
    client: UpstreamClient, url: str, dest: Path, auth: UpstreamAuth
) -> None:
    """GET ``url`` into ``dest`` within the feature limits; once more when the
    service dropped the connection before the answer's body began
    (``UpstreamError.retryable``), never after any other failure."""
    from goatlib.connections.fetch import FEATURE_LIMITS, UpstreamError

    try:
        await client.download(url, dest, auth=auth, limits=FEATURE_LIMITS)
    except UpstreamError as error:
        if not error.retryable:
            raise
        await client.download(url, dest, auth=auth, limits=FEATURE_LIMITS)


@contextmanager
def _xml_refusals() -> Iterator[None]:
    """A page's XML refused as ``documents`` refuses a service document: a
    DOCTYPE as ``DocumentRefused("dtd_subset")``, an entity or external
    reference as ``DocumentRefused("entity")``, anything that is no XML as
    ``ServiceRefused("unrecognised")``."""
    from defusedxml import DTDForbidden, EntitiesForbidden, ExternalReferenceForbidden

    try:
        yield
    except DocumentRefused:
        raise
    except DTDForbidden as exc:
        raise DocumentRefused("dtd_subset") from exc
    except (EntitiesForbidden, ExternalReferenceForbidden) as exc:
        raise DocumentRefused("entity") from exc
    except (ParseError, ValueError, LookupError) as exc:
        raise ServiceRefused("unrecognised") from exc


def _events(source: IO[bytes], events: Sequence[str]) -> Iterator[tuple[str, Any]]:
    """The parse events of a page, streamed: no DOCTYPE, entity or external
    reference is accepted, so none reaches a reader either."""
    from defusedxml.ElementTree import iterparse

    return iterparse(  # type: ignore[no-any-return]
        source,
        events=events,
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )


def _root_name(path: Path) -> str | None:
    """The local name of the page's root element; None when the page does
    not start like XML (a JSON page)."""
    with path.open("rb") as source:
        head = source.read(64).lstrip(b"\xef\xbb\xbf \t\r\n")
        if not head.startswith(b"<"):
            return None
        source.seek(0)
        with _xml_refusals():
            for _event, element in _events(source, ("start",)):
                return local_name(element.tag)
    return None


def _refuse_exception_report(path: Path, root: str | None, auth: UpstreamAuth) -> None:
    """``ServiceRefused("unrecognised")`` with the service's own text,
    redacted (``inspect.exception_detail``), when the page is an OGC
    exception report (servers send them with HTTP 200)."""
    if root not in _EXCEPTION_REPORTS:
        return
    detail = None
    if path.stat().st_size <= DOCUMENT_MAX_BYTES:
        try:
            detail = exception_detail(path.read_bytes(), auth.secrets())
        except DocumentRefused:
            detail = None
    raise ServiceRefused("unrecognised", detail=detail)


def _number(text: str | None) -> int | None:
    value = (text or "").strip()
    return int(value) if value.isascii() and value.isdigit() else None


def _feature_id(element: Element) -> str | None:
    """A feature's ``gml:id`` (any GML version), else its ``fid``."""
    for key, value in element.attrib.items():
        namespace, _, name = key.rpartition("}")
        if name == "id" and "opengis.net/gml" in namespace:
            return value
    return element.get("fid")


def scan_gml_page(path: Path) -> GmlPage:
    """How many features a GML page holds, read from the document itself in
    one streaming pass to its end (no GDAL): the root's ``numberReturned``
    (2.0) or ``numberOfFeatures`` (1.1) when it gives one, else the
    ``member`` and ``featureMember`` children plus the children of
    ``featureMembers``. The first feature's ``gml:id`` (else ``fid``), and
    ``numberMatched`` when it is a number.

    The page must be one FeatureCollection and nothing else: no comment or
    processing instruction before or after it, no content after it, no
    element named like a GDAL driver's own document anywhere, and complete
    (a page cut off is no XML). So GDAL can only read it as GML: its other
    drivers recognise their documents by markers in the first bytes and need
    their own element at the top. ``ServiceRefused("unrecognised")`` for any
    other document; ``DocumentRefused`` for a DOCTYPE, an entity or an
    external reference."""
    depth = 0
    root: Element | None = None
    container = ""
    returned: int | None = None
    matched: int | None = None
    members = 0
    first_seen = False
    first_id: str | None = None
    with path.open("rb") as source, _xml_refusals():
        for event, element in _events(source, ("start", "end", "comment", "pi")):
            if event in ("comment", "pi"):
                if depth == 0:
                    raise ServiceRefused("unrecognised")
                continue
            if event == "end":
                depth -= 1
                if depth == 1 and root is not None:
                    # The member just read is no longer needed.
                    root.clear()
                continue
            depth += 1
            name = local_name(element.tag)
            if name in _DRIVER_DOCUMENTS:
                raise ServiceRefused("unrecognised")
            if depth == 1:
                if name != "FeatureCollection":
                    raise ServiceRefused("unrecognised")
                root = element
                returned = _number(
                    element.get("numberReturned") or element.get("numberOfFeatures")
                )
                matched = _number(element.get("numberMatched"))
            elif depth == 2:
                container = name
                if name in _MEMBERS:
                    members += 1
            elif depth == 3 and container in _FEATURE_CONTAINERS:
                if container == "featureMembers":
                    members += 1
                if not first_seen:
                    first_seen = True
                    first_id = _feature_id(element)
    if root is None:
        raise ServiceRefused("unrecognised")
    count = returned if returned is not None else members
    return GmlPage(path=path, count=count, first_id=first_id, number_matched=matched)


def _json_feature_id(feature: object) -> str | None:
    """A GeoJSON feature's ``id``, else a hash of the whole feature (its
    geometry and properties: features of one building can share a point)."""
    if not isinstance(feature, dict):
        return None
    if feature.get("id") is not None:
        return str(feature["id"])
    whole = json.dumps(feature, sort_keys=True)
    return hashlib.sha256(whole.encode()).hexdigest()


@dataclass(frozen=True)
class _JsonPage:
    count: int
    first: object
    number_matched: object
    crs: object
    # The longest feature's text, in characters.
    largest: int


def _skip(text: str, index: int) -> int:
    """The index of the first character at or after ``index`` that is not
    JSON whitespace (``len(text)`` at the end)."""
    found = _JSON_WHITESPACE.match(text, min(index, len(text)))
    return found.end() if found else len(text)


def _walk_json_page(path: Path, features_to: IO[str] | None = None) -> _JsonPage:
    """The top level of a GeoJSON page, read with the json module's decoder
    one value at a time: the features are decoded one by one and only
    counted (the first is kept), so a page is never held as Python objects
    whole, only as its text. With ``features_to``, every feature's own text
    is written there on a line of its own (newline-delimited JSON, which
    DuckDB reads record by record). ``ValueError`` for anything that is no
    single JSON object holding a ``features`` array once."""
    text = path.read_text(encoding="utf-8-sig")
    decoder = json.JSONDecoder()
    count, largest = 0, 0
    first: object = None
    matched: object = None
    crs: object = None
    seen_features = False

    def expect(index: int, *allowed: str) -> tuple[str, int]:
        found = text[index : index + 1]
        if found not in allowed:
            raise ValueError(f"expected one of {allowed}")
        return found, _skip(text, index + 1)

    _, index = expect(_skip(text, 0), "{")
    while True:
        key, index = decoder.raw_decode(text, index)
        if not isinstance(key, str):
            raise ValueError("a key that is no string")
        _, index = expect(_skip(text, index), ":")
        if key == "features":
            if seen_features:
                raise ValueError("features twice")
            seen_features = True
            _, index = expect(index, "[")
            if text[index : index + 1] == "]":
                index += 1
            else:
                while True:
                    begin = index
                    feature, index = decoder.raw_decode(text, index)
                    if not count:
                        first = feature
                    count += 1
                    largest = max(largest, index - begin)
                    if features_to is not None:
                        # A raw newline can only be whitespace between
                        # tokens: JSON strings escape theirs.
                        piece = text[begin:index]
                        features_to.write(piece.replace("\r", " ").replace("\n", " "))
                        features_to.write("\n")
                    separator, index = expect(_skip(text, index), ",", "]")
                    if separator == "]":
                        break
        else:
            value, index = decoder.raw_decode(text, index)
            if key == "numberMatched":
                matched = value
            elif key == "crs":
                crs = value
        separator, index = expect(_skip(text, index), ",", "}")
        if separator == "}":
            break
    if index != len(text) or not seen_features:
        raise ValueError("content after the object, or no features")
    return _JsonPage(
        count=count, first=first, number_matched=matched, crs=crs, largest=largest
    )


def _crs_name(crs: object) -> str | None:
    """The CRS a GeoJSON page's ``crs`` member names (``{"type": "name",
    "properties": {"name": ...}}``); None without one."""
    if not isinstance(crs, dict):
        return None
    properties = crs.get("properties")
    name = properties.get("name") if isinstance(properties, dict) else None
    if not isinstance(name, str):
        return None
    return name.strip() or None


def _scan_json_page(path: Path) -> GmlPage:
    """A GeoJSON page as the paging loop sees it; ``ServiceRefused
    ("unrecognised")`` for one that is no FeatureCollection."""
    try:
        page = _walk_json_page(path)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ServiceRefused("unrecognised") from exc
    matched = page.number_matched
    return GmlPage(
        path=path,
        count=page.count,
        first_id=_json_feature_id(page.first) if page.count else None,
        number_matched=matched
        if isinstance(matched, int) and not isinstance(matched, bool)
        else None,
    )


def _capped(count: int) -> CopyCapped:
    return CopyCapped(
        f"The service returns at most {count:,} features per request and does "
        "not page"
    )


FetchPage = Callable[[int | None, int], Awaitable[GmlPage]]


async def _page_through(
    fetch: FetchPage,
    discard: Callable[[Path], None],
    description: ServiceDescription,
    resource: WfsResource,
    auth: UpstreamAuth,
    max_features: int,
) -> tuple[list[Path], int]:
    """The pages ``fetch(start_index, count)`` downloads, in order, by the one
    paging rule set (module docstring), and how many features they hold. A
    page without features ends the paging and is ``discard``-ed, never read.

    An answer below the ``numberMatched`` the service gives refuses an
    unpaged copy (the service capped it); a paged copy that ends on an empty
    page before it is kept (counts can be estimates, or features deleted
    meanwhile), and the shortfall is logged."""
    paging = description.paging
    cap = description.count_default
    page_size = min(PAGE_SIZE, cap) if cap is not None else PAGE_SIZE
    # Unpaged: one more than the limit, so a larger type shows, but never more
    # than the advertised cap, which strict servers refuse outright; an answer
    # of exactly the cap then refuses the copy below.
    unpaged = min(max_features + 1, cap) if cap is not None else max_features + 1
    pages: list[Path] = []
    start, total = 0, 0
    first_id: str | None = None
    first_count = 0
    number_matched: int | None = None
    while True:
        page = await fetch(start if paging else None, page_size if paging else unpaged)
        if page.count == 0:
            discard(page.path)
            if number_matched is not None and total < number_matched:
                logger.warning(
                    "wfs.copy shortfall received=%d number_matched=%d",
                    total,
                    number_matched,
                )
            break
        if page.number_matched is not None:
            number_matched = page.number_matched
        # Pages whose features carry no identifier cannot be compared.
        if start > 0 and page.first_id is not None and page.first_id == first_id:
            raise _capped(first_count)
        if first_id is None:
            first_id, first_count = page.first_id, page.count
        pages.append(page.path)
        total += page.count
        if total > max_features:
            matched = page.number_matched
            how_many = (
                f"{matched:,}"
                if matched is not None and matched > max_features
                else f"more than {max_features:,}"
            )
            raise CopyTooLarge(
                _redacted(
                    f"WFS layer '{resource.type_name}' has {how_many} features, "
                    f"which exceeds the maximum limit of {max_features:,}. "
                    "Please select a smaller layer or apply a spatial filter.",
                    auth,
                )
            )
        if not paging:
            if cap is not None and page.count == cap:
                raise _capped(cap)
            if page.number_matched is not None and page.number_matched > page.count:
                raise _capped(page.count)
            break
        if page.number_matched is not None and total >= page.number_matched:
            break
        start += page.count
    return pages, total


def _json_formats(description: ServiceDescription) -> list[str]:
    """``json_format``, then the JSON-like output formats listed after it
    (lower case contains ``json``; ArcGIS advertises ``GEOJSON``)."""
    if not description.json_format:
        return []
    listed = [value for value in description.output_formats if "json" in value.lower()]
    after = (
        listed[listed.index(description.json_format) + 1 :]
        if description.json_format in listed
        else listed
    )
    return list(dict.fromkeys([description.json_format, *after]))


async def download_json_pages(
    client: UpstreamClient,
    description: ServiceDescription,
    resource: WfsResource,
    auth: UpstreamAuth,
    work_dir: Path,
    *,
    max_features: int = WFS_MAX_FEATURES,
) -> list[Path]:
    """The feature type as GeoJSON pages, ``<work_dir>/json/page-<n>.json``.

    Asked in ``description.json_format``; when the first page answers an
    exception report, in the next JSON-like format the service lists, and
    when every one does, ``ServiceRefused("unrecognised")`` with the last
    report's text (``copy_wfs_layer`` then takes the GML route). An exception
    report on a later page, or a page that is no GeoJSON, refuses the copy.
    More than ``max_features`` features: ``ValueError``.
    """
    pages, _total = await _download_json(
        client, description, resource, auth, work_dir, max_features=max_features
    )
    return pages


async def _download_json(
    client: UpstreamClient,
    description: ServiceDescription,
    resource: WfsResource,
    auth: UpstreamAuth,
    work_dir: Path,
    *,
    max_features: int = WFS_MAX_FEATURES,
) -> tuple[list[Path], int]:
    """``download_json_pages``, and how many features the pages hold."""
    formats = _json_formats(description)
    if not formats:
        raise ValueError("The service offers no JSON output format")
    srs_name = srs_name_for(_layer(description, resource, auth))
    _check_host(description, resource, auth)
    directory = work_dir / "json"
    directory.mkdir(parents=True, exist_ok=True)
    chosen = 0
    number = 0

    async def fetch(start_index: int | None, count: int) -> GmlPage:
        nonlocal chosen, number
        number += 1
        path = directory / f"page-{number}.json"
        while True:
            url = get_feature_url(
                description,
                resource,
                output_format=formats[chosen],
                start_index=start_index,
                count=count,
                srs_name=srs_name,
            )
            await _download(client, url, path, auth)
            root = _root_name(path)
            if root is None:
                return _scan_json_page(path)
            if number == 1 and root in _EXCEPTION_REPORTS:
                if chosen + 1 < len(formats):
                    chosen += 1
                    continue
                try:
                    _refuse_exception_report(path, root, auth)
                except ServiceRefused as refused:
                    raise _FirstPageRefused(
                        refused.reason, detail=refused.detail
                    ) from None
            _refuse_exception_report(path, root, auth)
            raise ServiceRefused("unrecognised")

    return await _page_through(
        fetch,
        lambda path: path.unlink(missing_ok=True),
        description,
        resource,
        auth,
        max_features,
    )


async def download_gml_pages(
    client: UpstreamClient,
    description: ServiceDescription,
    resource: WfsResource,
    auth: UpstreamAuth,
    work_dir: Path,
    *,
    max_features: int = WFS_MAX_FEATURES,
) -> list[Path]:
    """The feature type in the service's own GML (no output format named),
    each page alone in a new directory, ``<work_dir>/gml/page-<n>/<type>.gml``
    (``<type>`` the type name with ``:`` and other unsafe characters as
    ``_``). Only GetFeature is requested: no schema is fetched or written.

    Every page passes ``scan_gml_page`` before a reader sees it. An
    exception report refuses the copy with the service's text, redacted. A
    page without features (``numberReturned="0"``, or no member) is the end
    of the data: it is deleted, never read, since GDAL finds no layer in it.
    Returns the pages that hold features, in order.
    """
    pages, _total = await _download_gml(
        client, description, resource, auth, work_dir, max_features=max_features
    )
    return pages


async def _download_gml(
    client: UpstreamClient,
    description: ServiceDescription,
    resource: WfsResource,
    auth: UpstreamAuth,
    work_dir: Path,
    *,
    max_features: int = WFS_MAX_FEATURES,
) -> tuple[list[Path], int]:
    """``download_gml_pages``, and how many features the pages hold."""
    srs_name = srs_name_for(_layer(description, resource, auth))
    _check_host(description, resource, auth)
    stem = _file_stem(resource.type_name)
    number = 0

    async def fetch(start_index: int | None, count: int) -> GmlPage:
        nonlocal number
        number += 1
        directory = work_dir / "gml" / f"page-{number}"
        directory.mkdir(parents=True)
        path = directory / f"{stem}.gml"
        url = get_feature_url(
            description,
            resource,
            output_format=None,
            start_index=start_index,
            count=count,
            srs_name=srs_name,
        )
        await _download(client, url, path, auth)
        _refuse_exception_report(path, _root_name(path), auth)
        return scan_gml_page(path)

    def discard(path: Path) -> None:
        path.unlink(missing_ok=True)
        path.parent.rmdir()

    return await _page_through(
        fetch, discard, description, resource, auth, max_features
    )


# Local reads


def _connect() -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB with the spatial extension, for one route's read:
    one thread (parallel readers would each hold a page) and a memory limit,
    so a copy fits the tools worker's memory."""
    import duckdb

    con = duckdb.connect(database=":memory:")
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(f"SET threads = 1; SET memory_limit = {sql_literal(_MEMORY_LIMIT)}")
    return con


def _open(out: Path) -> duckdb.DuckDBPyConnection:
    """``_connect``, spilling past its memory limit next to ``out`` (not into
    the worker's working directory)."""
    con = _connect()
    spill = out.parent / ".duckdb-spill"
    con.execute(f"SET temp_directory = {sql_literal(str(spill))}")
    return con


def _paths(paths: Sequence[Path]) -> str:
    return "[" + ", ".join(sql_literal(str(path)) for path in paths) + "]"


def _valid_lon_lat(box: tuple[float, float, float, float]) -> bool:
    west, south, east, north = box
    return -180 <= west <= east <= 180 and -90 <= south <= north <= 90


def _inside(
    box: tuple[float, float, float, float], bounds: tuple[float, float, float, float]
) -> bool:
    return (
        bounds[0] <= box[0]
        and box[2] <= bounds[2]
        and bounds[1] <= box[1]
        and box[3] <= bounds[3]
    )


def _axis_decision(
    extent: tuple[float, float, float, float],
    wgs84_bbox: tuple[float, float, float, float] | None,
) -> tuple[bool, str]:
    """Whether coordinates sent as EPSG:4326 or CRS84 are in latitude order,
    and by which test: first validity (not longitude and latitude as
    written, but valid swapped), then, when both readings are valid, the
    feature type's WGS84 bounds widened by ``_BBOX_MARGIN_*``. Without bounds
    both valid readings stay as written."""
    west, south, east, north = extent
    swapped_extent = (south, west, north, east)
    as_written = _valid_lon_lat(extent)
    swapped = _valid_lon_lat(swapped_extent)
    if as_written != swapped:
        return swapped, "validity"
    if not as_written:
        return False, "invalid"
    if wgs84_bbox is None:
        return False, "validity_only"
    bw, bs, be, bn = wgs84_bbox
    dx = max(_BBOX_MARGIN_DEGREES, _BBOX_MARGIN_SHARE * (be - bw))
    dy = max(_BBOX_MARGIN_DEGREES, _BBOX_MARGIN_SHARE * (bn - bs))
    bounds = (bw - dx, bs - dy, be + dx, bn + dy)
    if _inside(extent, bounds):
        return False, "bbox"
    if _inside(swapped_extent, bounds):
        return True, "bbox"
    return False, "bbox_undecided"


def _flip_axes(
    con: duckdb.DuckDBPyConnection,
    raw: Path,
    wgs84_bbox: tuple[float, float, float, float] | None,
) -> bool:
    geometry = sql_identifier(_GEOMETRY)
    row = con.execute(
        "SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e) FROM "
        f"(SELECT ST_Extent_Agg({geometry}) AS e FROM read_parquet({sql_literal(str(raw))}))"
    ).fetchone()
    if row is None or any(value is None for value in row):
        return False
    flip, reason = _axis_decision(
        (float(row[0]), float(row[1]), float(row[2]), float(row[3])), wgs84_bbox
    )
    logger.info("wfs.copy axis_check=%s flipped=%s", reason, flip)
    return flip


def _write(
    con: duckdb.DuckDBPyConnection,
    select: str,
    out: Path,
    *,
    source_crs: str | None,
    wgs84_bbox: tuple[float, float, float, float] | None,
) -> int:
    """Writes what ``select`` gives (its geometry in ``_GEOMETRY``) to ``out``
    with the geometry in EPSG:4326 as WKT in ``geometry``: turned when it is
    EPSG:4326 or CRS84 in latitude order (``_axis_decision``), else
    reprojected from ``source_crs``; returns the row count. A property
    called ``geometry`` (in any case) becomes ``<name>_1``."""
    raw = out.with_name(f"{out.stem}.raw.parquet")
    con.execute(f"COPY ({select}) TO {sql_literal(str(raw))} {parquet_copy_options()}")
    try:
        source = f"read_parquet({sql_literal(str(raw))})"
        names = [
            row[0] for row in con.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()
        ]
        parts = [
            f"{sql_identifier(name)} AS {sql_identifier(name + '_1')}"
            if name.lower() == "geometry"
            else sql_identifier(name)
            for name in names
            if name != _GEOMETRY
        ]
        if _GEOMETRY in names:
            geometry = sql_identifier(_GEOMETRY)
            if _lon_lat_crs(source_crs):
                if _flip_axes(con, raw, wgs84_bbox):
                    geometry = f"ST_FlipCoordinates({geometry})"
            elif source_crs:
                crs = sql_literal(normalise_crs(source_crs))
                geometry = (
                    f"ST_Transform({geometry}, {crs}, 'EPSG:4326', always_xy := true)"
                )
            parts.append(f"ST_AsText({geometry}) AS geometry")
        con.execute(
            f"COPY (SELECT {', '.join(parts)} FROM {source}) "
            f"TO {sql_literal(str(out))} {parquet_copy_options()}"
        )
        row = con.execute(
            f"SELECT count(*) FROM read_parquet({sql_literal(str(out))})"
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        raw.unlink(missing_ok=True)


def read_json_pages(
    pages: list[Path],
    out: Path,
    *,
    wgs84_bbox: tuple[float, float, float, float] | None,
    srs_name: str | None,
) -> int:
    """The GeoJSON pages into one parquet at ``out`` with DuckDB alone (no
    GDAL), one page at a time: every feature's properties as columns, its
    geometry from ``ST_GeomFromGeoJSON``. Each page's features are first
    written one per line (``_walk_json_page``), so DuckDB reads them record
    by record instead of parsing a whole page as one object. The CRS is the one the pages'
    ``crs`` member names, else ``srs_name``, the ``SRSNAME`` they were asked
    in (None: none was sent, GeoJSON's CRS84): a server may answer GeoJSON in
    CRS84 whatever was asked. EPSG:4326 and CRS84 pass the axis order check,
    any other is reprojected. Pages that name different CRS refuse the read.
    Returns the row count."""
    import duckdb

    con = _open(out)
    raws: list[Path] = []
    named: set[str | None] = set()
    try:
        geometry = (
            f"ST_GeomFromGeoJSON(to_json(geometry)) AS {sql_identifier(_GEOMETRY)}"
        )
        for number, page in enumerate(pages, start=1):
            lines = out.with_name(f"{out.stem}.page-{number}.ndjson")
            raw = out.with_name(f"{out.stem}.page-{number}.parquet")
            try:
                with lines.open("w", encoding="utf-8") as sink:
                    walked = _walk_json_page(page, sink)
                named.add(_crs_name(walked.crs))
                # Every record is sampled: a property may first appear late.
                # A character takes at most four bytes in UTF-8.
                source = (
                    f"read_json({sql_literal(str(lines))}, "
                    "format='newline_delimited', map_inference_threshold=-1, "
                    f"sample_size=-1, maximum_object_size={4 * walked.largest + 2**20})"
                )
                target = f"TO {sql_literal(str(raw))} {parquet_copy_options()}"
                raws.append(raw)
                try:
                    con.execute(
                        f"COPY (SELECT unnest(properties), {geometry} "
                        f"FROM {source}) {target}"
                    )
                except duckdb.BinderException:
                    # No feature on this page has properties, or only empty
                    # or null ones (read as JSON): nothing to unnest.
                    con.execute(f"COPY (SELECT {geometry} FROM {source}) {target}")
            finally:
                lines.unlink(missing_ok=True)
        if len(named) > 1:
            raise ValueError("The pages name different coordinate reference systems")
        page_crs = next(iter(named), None)
        select = f"SELECT * FROM read_parquet({_paths(raws)}, union_by_name=true)"
        return _write(
            con,
            select,
            out,
            source_crs=page_crs or srs_name or CRS84,
            wgs84_bbox=wgs84_bbox,
        )
    finally:
        con.close()
        for raw in raws:
            raw.unlink(missing_ok=True)


def _st_read(page: Path) -> str:
    return (
        f"ST_Read({sql_literal(str(page))}, allowed_drivers=['GML'], "
        "open_options=['DOWNLOAD_SCHEMA=NO'])"
    )


def read_gml_pages(
    pages: list[Path],
    out: Path,
    *,
    srs_name: str | None = None,
    wgs84_bbox: tuple[float, float, float, float] | None = None,
) -> int | None:
    """The GML pages into one parquet at ``out`` with DuckDB's ``ST_Read``.

    None, and nothing written, when the first page reads without a geometry
    column (the pyogrio route then reads the same pages); a later page
    without one gives rows without geometry. The CRS is the one the reader
    reports for the geometry, else ``srs_name``. Returns the row count."""
    from goatlib.io.utils import geometry_type_crs

    con = _open(out)
    try:
        selects: list[str] = []
        reader_crs: str | None = None
        for page in pages:
            columns = con.execute(f"DESCRIBE SELECT * FROM {_st_read(page)}").fetchall()
            found = next(
                (
                    (str(name), str(kind))
                    for name, kind, *_ in columns
                    if str(kind).upper().startswith("GEOMETRY")
                ),
                None,
            )
            if found is None and not selects:
                return None
            names = {str(name) for name, *_ in columns}
            # GDAL's own row number goes, and the geometry is renamed.
            excluded = [found[0]] if found else []
            excluded += ["OGC_FID"] if "OGC_FID" in names else []
            exclude = (
                f" EXCLUDE ({', '.join(sql_identifier(name) for name in excluded)})"
                if excluded
                else ""
            )
            shape = ""
            if found:
                shape = f", {sql_identifier(found[0])} AS {sql_identifier(_GEOMETRY)}"
                reader_crs = reader_crs or geometry_type_crs(found[1])
            selects.append(f"SELECT *{exclude}{shape} FROM {_st_read(page)}")
        return _write(
            con,
            " UNION ALL BY NAME ".join(selects),
            out,
            source_crs=reader_crs or srs_name,
            wgs84_bbox=wgs84_bbox,
        )
    finally:
        con.close()


def _plain_wkb(table: pyarrow.Table, column: str) -> pyarrow.Table:
    """The table with ``column`` as plain binary: DuckDB reads a geoarrow
    WKB column as GEOMETRY itself, ``ST_GeomFromWKB`` takes BLOB."""
    import pyarrow as pa

    fields = [
        field.remove_metadata() if field.name == column else field
        for field in table.schema
    ]
    return pa.Table.from_arrays(
        table.columns, schema=pa.schema(fields, metadata=table.schema.metadata)
    )


def read_gml_pages_pyogrio(
    pages: list[Path],
    out: Path,
    work_dir: Path,
    *,
    srs_name: str | None = None,
    wgs84_bbox: tuple[float, float, float, float] | None = None,
) -> int:
    """The same GML pages into one parquet at ``out`` with pyogrio, for the
    application-schema GML DuckDB reads without geometry; no second download.

    Each page is hard linked (copied when linking fails) into a new
    directory ``<work_dir>/pyogrio/page-<n>/``: GDAL writes a ``.gfs`` guess
    file next to what it reads and prefers one it finds there, and DuckDB's
    read may have left one without geometry. A directory is never reused.
    Every read passes ``DOWNLOAD_SCHEMA="NO"`` and a local path. The CRS is
    the one pyogrio reports, else ``srs_name``. Without a geometry the rows
    are written as a table. Returns the row count."""
    import pyogrio

    con = _open(out)
    raws: list[Path] = []
    try:
        crs: str | None = None
        for number, page in enumerate(pages, start=1):
            directory = work_dir / "pyogrio" / f"page-{number}"
            directory.mkdir(parents=True, exist_ok=False)
            local = directory / page.name
            try:
                os.link(page, local)
            except OSError:
                shutil.copyfile(page, local)
            meta, table = pyogrio.read_arrow(str(local), DOWNLOAD_SCHEMA="NO")
            crs = crs or meta.get("crs")
            geometry = meta.get("geometry_name") or "wkb_geometry"
            view = f"wfs_page_{number}"
            if geometry in table.column_names:
                table = _plain_wkb(table, geometry)
                select = (
                    f"SELECT * EXCLUDE ({sql_identifier(geometry)}), "
                    f"ST_GeomFromWKB({sql_identifier(geometry)}) "
                    f"AS {sql_identifier(_GEOMETRY)} FROM {view}"
                )
            else:
                select = f"SELECT * FROM {view}"
            raw = out.with_name(f"{out.stem}.page-{number}.parquet")
            con.register(view, table)
            try:
                con.execute(
                    f"COPY ({select}) TO {sql_literal(str(raw))} {parquet_copy_options()}"
                )
            finally:
                con.unregister(view)
            raws.append(raw)
        select = f"SELECT * FROM read_parquet({_paths(raws)}, union_by_name=true)"
        return _write(
            con, select, out, source_crs=crs or srs_name, wgs84_bbox=wgs84_bbox
        )
    finally:
        con.close()
        for raw in raws:
            raw.unlink(missing_ok=True)


# The copy


async def copy_wfs_layer(
    client: UpstreamClient,
    description: ServiceDescription,
    resource: WfsResource,
    auth: UpstreamAuth,
    work_dir: Path,
) -> CopyResult:
    """The feature type's features as ``convert_any`` writes them.

    JSON when the service offers it, else (or when every JSON format failed
    on the first page) the service's GML read with DuckDB, else, when DuckDB
    finds no geometry, the same pages read with pyogrio. ``work_dir`` must
    be empty (a fresh ``tempfile.mkdtemp``); the result lies in it. Logs one
    line, ``wfs.copy route=<route> features=<n> type=<name>``, without the
    address. Every raised message and log line is redacted with the
    sign-in's secrets.
    """
    if any(work_dir.iterdir()):
        raise ValueError("The work directory of a WFS copy must be empty")
    try:
        return await _copy(client, description, resource, auth, work_dir)
    except Exception as exc:
        text = str(exc)
        redacted = _redacted(text, auth)
        if redacted != text:
            # A cap, size or empty refusal keeps its class, so a refresh can
            # tell it from other refusals.
            refusal = (
                type(exc)
                if isinstance(exc, CopyCapped | CopyTooLarge | CopyEmpty)
                else ValueError
            )
            raise refusal(redacted) from None
        raise


async def _copy(
    client: UpstreamClient,
    description: ServiceDescription,
    resource: WfsResource,
    auth: UpstreamAuth,
    work_dir: Path,
) -> CopyResult:
    from goatlib.io.ingest import convert_any

    layer = _layer(description, resource, auth)
    _check_host(description, resource, auth)
    srs_name = srs_name_for(layer)
    # Read here, not as a default argument, so the limit can be changed.
    max_features = WFS_MAX_FEATURES
    route: CopyRoute = "gml"
    pages: list[Path] = []
    total = 0
    if description.json_format:
        try:
            pages, total = await _download_json(
                client, description, resource, auth, work_dir, max_features=max_features
            )
            route = "json"
        except _FirstPageRefused:
            route = "gml"
    if route == "gml":
        pages, total = await _download_gml(
            client, description, resource, auth, work_dir, max_features=max_features
        )
    if not pages:
        raise CopyEmpty(
            _redacted(
                f"The service returned no features for {resource.type_name}", auth
            )
        )
    out = work_dir / "copy" / f"{_file_stem(resource.type_name)}.parquet"
    out.parent.mkdir()
    if route == "json":
        count = read_json_pages(pages, out, wgs84_bbox=layer.bbox, srs_name=srs_name)
    else:
        found = read_gml_pages(pages, out, srs_name=srs_name, wgs84_bbox=layer.bbox)
        if found is None:
            route = "gml_pyogrio"
            count = read_gml_pages_pyogrio(
                pages, out, work_dir, srs_name=srs_name, wgs84_bbox=layer.bbox
            )
        else:
            count = found
    if count != total:
        # The pages said one count and the reader found another: a reader
        # that dropped features (or a page that lied) must not pass for a
        # complete copy.
        raise ValueError(
            f"The service's pages hold {total:,} features, but {count:,} were read"
        )
    parquet, metadata = convert_any(
        src_path=str(out), dest_dir=work_dir, target_crs="EPSG:4326"
    )[0]
    logger.info(
        "%s",
        _redacted(
            f"wfs.copy route={route} features={count} type={resource.type_name}", auth
        ),
    )
    return CopyResult(parquet=parquet, metadata=metadata, route=route)
