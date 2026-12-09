"""Compare the connections adapters with the layers GOAT draws today.

A development check, not a test. It reads the WMS, WMTS, XYZ and COG raster
layers and the WFS-imported layers of a GOAT database (read only, SELECTs
only), fetches each capabilities document the inspect engine names once,
reads it with the adapters (``goatlib.connections.inspect``) and writes per
service the version, the server product the document names, the layer count
and the refusals, and for every layer the template the adapter builds next to
the one the layer stores. Each layer is read the way the backfill will read
it: the kind is ``data_type``, the address ``layer.url`` (raster) or
``other_properties.url`` (WFS), the resource ``resource_from_legacy``.

Every difference gets a class:

1. equivalent: the same request once parameter order and encoding are
   normalised;
2. explained: a ruled deviation of the adapters, or the service no longer
   offering what the layer stores;
3. unexplained: needs a code change unless a review finds the explanation.

The report names real hosts and layers, so its path (an argument) must lie
outside the repository; this file names none, and the database settings come
from the environment or a ``.env`` file given as an argument.

Network rules: one GET per distinct capabilities URL; every key parameter
(``key_params_in``) and any user info removed from the address before the
engine sees it, so nothing that could carry a credential is sent (no
``.netrc``, no proxy settings, no cookies); at most 4 requests at a time and
one per host; 20 s per request, redirects included; bodies cut at the
engine's own document limit; redirects followed by hand, to public http and
https addresses only. A tile template or a COG is never fetched. The WFS
capabilities a WMS address also names (the engine's second round) are not
fetched: the engine gets a network failure for them, which only leaves
``also_wfs`` unset, unless the same URL was fetched as a WFS service.

Usage, from ``packages/python/goatlib``::

    uv run --no-sync python scripts/compare_live_capabilities.py \\
        --env ../../../.env --cache /path/to/cache --out /path/to/report.md

``--offline`` compares from the cache only. ``--derive-wmts`` also reads, for
a WMTS layer that stores only its tile template (no capabilities address is
stored for it), the capabilities at the address the WMTS RESTful convention
gives (``<root>/1.0.0/WMTSCapabilities.xml``, the root being the template's
path before the layer, less a trailing ``/1.0.0`` and ``/tile``); those rows
are labelled "derived address".

A static ``.xml`` capabilities address the engine asks for with a pasted
request's parameters still on it is also read once without them (the
``OGC_REQUEST_PARAMS`` removed, as the engine reduces the address its
adapters see); those rows are labelled "reduced .xml address".
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlunsplit

import httpx
import psycopg
from goatlib.connections.address import (
    OGC_REQUEST_PARAMS,
    key_params_in,
    strip_query_param,
)
from goatlib.connections.documents import DOCUMENT_MAX_BYTES
from goatlib.connections.guard import UnsafeUrlError, assert_public_http_url
from goatlib.connections.inspect import (
    MAX_ROUNDS,
    Described,
    NeedDocuments,
    inspect_step,
    resolve,
    service_host,
)
from goatlib.connections.model import (
    FetchedDocument,
    Kind,
    MapRequest,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import kind_of_document, normalise_crs, request_value
from goatlib.connections.registry import adapter_for
from goatlib.connections.resources import (
    LayerResource,
    WfsResource,
    WmsResource,
    WmtsResource,
    resource_from_legacy,
)
from goatlib.connections.wfs import get_feature_url
from goatlib.connections.wmts import default_style
from goatlib.utils.credentials import redact_credentials

TIMEOUT_S = 20.0
MAX_PARALLEL = 4
MAX_REDIRECTS = 5
RASTER_KINDS = ("wms", "wmts", "xyz", "cog")

# The layers in use today: raster layers of a service kind and WFS imports
# that name their capabilities address. SELECT only.
LAYERS_SQL = """
SELECT l.id::text, l.data_type, l.url, l.other_properties,
       (SELECT count(*) FROM customer.layer_project lp WHERE lp.layer_id = l.id)
FROM customer.layer l
WHERE l.deleted_at IS NULL
  AND ((l.type = 'raster' AND l.data_type IN ('wms', 'wmts', 'xyz', 'cog'))
       OR (l.data_type = 'wfs' AND l.other_properties ? 'url'))
ORDER BY l.data_type, l.created_at, l.id
"""

# Markers of a server product in a capabilities document (lower case), in the
# order they are tried; a later product is dropped when an earlier one that
# shadows it matched (an ArcGIS address holds "/MapServer/").
PRODUCT_MARKERS: tuple[tuple[str, tuple[bytes, ...]], ...] = (
    ("ArcGIS Server", (b"arcgis", b"esri_wms", b"esri")),
    ("GeoServer", (b"geoserver",)),
    ("MapServer MapCache", (b"mapcache",)),
    ("MapServer", (b"mapserver",)),
    ("QGIS Server", (b"qgis", b"xmlns:qgs")),
    ("deegree", (b"deegree",)),
    ("MapProxy", (b"mapproxy",)),
    ("GeoWebCache", (b"geowebcache", b"gwc")),
    ("CARDO", (b"cardo",)),
    ("GeoMedia", (b"geomedia", b"intergraph")),
    ("OWSProxy in front", (b"owsproxy",)),
)
_SHADOWS = {"ArcGIS Server": {"MapServer"}, "MapServer MapCache": {"MapServer"}}
_WEB_MERCATOR_CODES = (b"3857", b"900913", b"102100", b"102113")

EXPLAINED = {
    "subdomain": "{s} replaced by the letter a: a map request holds one template, so the adapters build one subdomain",
    "encoded": "a value the web passed on raw is percent-encoded (wms.py, request_value)",
    "static_xml": "static .xml capabilities: GetMap built on the document's DCP GetMap address, as a static file answers no request",
    "legend_map": "the GetLegendGraphic fallback keeps the server's own parameters (wms.py)",
    "legend_own": "the style's own LegendURL from the document, which today's web takes first too; the stored legend is a generated GetLegendGraphic",
    "wmts_style": "WMTS default style: the style the service marks isDefault, else its first, where the stored template named default",
    "wmts_legend": "the WMTS style's LegendURL; the web stored no legend for WMTS layers",
    "drift": "the service no longer lists the layer; the stored request names a layer the service does not offer",
    "no_layers": "the stored GetMap names no layer, so no resource can be read from it",
    "projection": "refused as today's web parser refuses it: the document names no Web Mercator code",
    "key": "a key parameter left out (for_storage and apply_auth carry it)",
    "too_large": "the document is over the engine's document limit (DOCUMENT_MAX_BYTES)",
    "empty": "the service lists no named layer any more; today's web refuses it as empty too",
}
DERIVED = "derived address"
REDUCED = "reduced .xml address"
STORED = "stored address"


@dataclass
class Fetched:
    """How one GET ended, as the cache keeps it."""

    url: str
    status: int | None = None
    failure: str | None = None
    error: str | None = None
    final_url: str | None = None
    content_type: str | None = None
    size: int = 0
    seconds: float = 0.0
    truncated: bool = False
    body_file: str | None = None


@dataclass
class Row:
    """One layer in use today."""

    layer_id: str
    kind: Kind
    url: str | None
    other_properties: dict[str, Any]
    projects: int
    address: str
    service: str = ""
    # Another route to the same service's capabilities: (route, address).
    alternative: tuple[str, str] | None = None


@dataclass
class Verdict:
    cls: int | None
    label: str


@dataclass
class RowResult:
    row: Row
    route: str
    template: Verdict
    legend: Verdict | None
    built: MapRequest | None = None
    fresh: MapRequest | None = None
    server: bool | None = None
    extra: list[str] = field(default_factory=list)

    @property
    def cls(self) -> int | None:
        classes = [v.cls for v in (self.template, self.legend) if v and v.cls]
        return max(classes) if classes else self.template.cls


@dataclass
class ServiceResult:
    key: str
    kind: Kind
    route: str
    fetched: Fetched | None = None
    description: ServiceDescription | None = None
    refused: str | None = None
    not_compared: str | None = None
    product: str = "unknown"
    rows: list[RowResult] = field(default_factory=list)


# ---------------------------------------------------------------- database


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[name] = value
    return values


def connect(env_file: Path | None, database: str | None) -> psycopg.Connection[Any]:
    """A read-only session on the database the ``.env`` file (or else the
    environment) names: ``POSTGRES_SERVER`` or ``POSTGRES_HOST``,
    ``POSTGRES_PORT``, ``POSTGRES_USER``, ``POSTGRES_PASSWORD``,
    ``POSTGRES_DB``."""
    settings: Mapping[str, str] = (
        _read_env_file(env_file) if env_file is not None else os.environ
    )
    connection = psycopg.connect(
        host=settings.get("POSTGRES_SERVER")
        or settings.get("POSTGRES_HOST")
        or "localhost",
        port=settings.get("POSTGRES_PORT") or "5432",
        user=settings.get("POSTGRES_USER"),
        password=settings.get("POSTGRES_PASSWORD"),
        dbname=database or settings.get("POSTGRES_DB") or "goat",
        options="-c default_transaction_read_only=on",
        autocommit=True,
    )
    connection.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
    return connection


def _without_credentials(address: str) -> str:
    """The address without user info and without any key parameter."""
    for name in key_params_in(address):
        address = strip_query_param(address, name)
    split = urlsplit(address)
    if "@" in split.netloc:
        address = urlunsplit(split._replace(netloc=split.netloc.rpartition("@")[2]))
    return address


def read_rows(connection: psycopg.Connection[Any]) -> list[Row]:
    rows: list[Row] = []
    for layer_id, kind, url, other_properties, projects in connection.execute(
        LAYERS_SQL
    ):
        properties = other_properties or {}
        address = url if kind in RASTER_KINDS else properties.get("url")
        if not address:
            continue
        rows.append(
            Row(
                layer_id=layer_id,
                kind=cast(Kind, kind),
                url=url,
                other_properties=properties,
                projects=projects,
                address=_without_credentials(address.strip()),
            )
        )
    return rows


# ---------------------------------------------------------------- planning


def derived_wmts_address(row: Row) -> str | None:
    """The WMTS RESTful capabilities address of a stored tile template: the
    path before the layer's own segment, less a trailing ``1.0.0`` and
    ``tile`` segment, then ``/1.0.0/WMTSCapabilities.xml``."""
    layers = row.other_properties.get("layers") or []
    if not row.url or not layers or not isinstance(layers[0], str):
        return None
    split = urlsplit(row.url)
    segments = split.path.split("/")
    if layers[0] not in segments:
        return None
    root = segments[: segments.index(layers[0])]
    for tail in ("1.0.0", "tile"):
        if root and root[-1] == tail:
            root.pop()
    path = "/".join(root).rstrip("/") + "/1.0.0/WMTSCapabilities.xml"
    return urlunsplit((split.scheme, split.netloc, path, "", ""))


def fetchable(url: str) -> bool:
    """Whether a URL can name a capabilities document at all: a tile
    template (a placeholder in braces in its path) cannot. A placeholder in
    the query is sent as it is (a static ``.xml`` address with a pasted
    GetMap query is read as typed)."""
    path = urlsplit(url).path
    return "{" not in path and "}" not in path


def reduced_static_address(url: str) -> str | None:
    """A static ``.xml`` capabilities address without the OGC request
    parameters a pasted request left on it; None for any other address or
    one without such parameters."""
    split = urlsplit(url)
    if not split.path.lower().endswith(".xml") or not split.query:
        return None
    segments = split.query.split("&")
    kept = [
        segment
        for segment in segments
        if segment
        and unquote(segment.partition("=")[0]).lower() not in OGC_REQUEST_PARAMS
    ]
    if len(kept) == len(segments):
        return None
    return urlunsplit(split._replace(query="&".join(kept), fragment=""))


# ---------------------------------------------------------------- fetching


def _cache_name(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


async def _get(url: str, cache: Path) -> Fetched:
    """One GET, redirects followed by hand, each hop checked by the guard.
    The guard resolves the host and httpx resolves it again, so a host that
    changes its answer in between is not caught: acceptable for a script run
    by hand."""
    started = time.monotonic()
    current = url
    result = Fetched(url=url)
    for _ in range(MAX_REDIRECTS + 1):
        current = _without_credentials(current)
        if urlsplit(current).scheme not in ("http", "https"):
            result.failure, result.error = "refused", "redirect to a non-http address"
            break
        try:
            await asyncio.to_thread(assert_public_http_url, current)
        except UnsafeUrlError as error:
            text = str(error)
            result.failure = (
                "network" if text.startswith("Could not resolve") else "refused"
            )
            result.error = text
            break
        async with httpx.AsyncClient(
            trust_env=False, timeout=TIMEOUT_S, follow_redirects=False
        ) as client:
            async with client.stream(
                "GET", current, headers={"Accept": "application/xml, text/xml, */*"}
            ) as response:
                if response.is_redirect and "location" in response.headers:
                    current = urljoin(current, response.headers["location"])
                    continue
                result.status = response.status_code
                result.content_type = response.headers.get("content-type")
                result.final_url = current
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > DOCUMENT_MAX_BYTES:
                        result.truncated = True
                        del body[DOCUMENT_MAX_BYTES + 1 :]
                        break
                result.size = len(body)
                if response.status_code < 400:
                    name = _cache_name(url) + ".body"
                    (cache / name).write_bytes(bytes(body))
                    result.body_file = name
                break
    else:
        result.failure, result.error = "network", "too many redirects"
    result.seconds = round(time.monotonic() - started, 2)
    return result


async def _fetch_all(urls: Sequence[str], cache: Path) -> dict[str, Fetched]:
    gate = asyncio.Semaphore(MAX_PARALLEL)
    hosts: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def one(url: str) -> Fetched:
        async with hosts[urlsplit(url).hostname or ""], gate:
            try:
                return await asyncio.wait_for(_get(url, cache), TIMEOUT_S)
            except TimeoutError:
                return Fetched(url=url, failure="timeout", error="no answer in time")
            except httpx.TimeoutException as error:
                return Fetched(url=url, failure="timeout", error=type(error).__name__)
            except httpx.HTTPError as error:
                return Fetched(url=url, failure="network", error=type(error).__name__)

    results = await asyncio.gather(*(one(url) for url in urls))
    return {result.url: result for result in results}


def load_index(cache: Path) -> dict[str, Fetched]:
    index = cache / "index.json"
    if not index.exists():
        return {}
    return {
        url: Fetched(**entry) for url, entry in json.loads(index.read_text()).items()
    }


def save_index(cache: Path, fetched: Mapping[str, Fetched]) -> None:
    data = {url: vars(entry) for url, entry in fetched.items()}
    (cache / "index.json").write_text(json.dumps(data, indent=1, sort_keys=True))


def document_of(fetched: Fetched, cache: Path) -> FetchedDocument:
    """The document as the engine gets it: a failure, a status of 400 or more
    without a body, or the body."""
    if fetched.failure is not None:
        failure = (
            fetched.failure
            if fetched.failure in ("network", "timeout", "refused")
            else "network"
        )
        return FetchedDocument(url=fetched.url, failure=cast(Any, failure))
    if fetched.status is not None and fetched.status >= 400:
        return FetchedDocument(url=fetched.url, status=fetched.status)
    body = (cache / fetched.body_file).read_bytes() if fetched.body_file else b""
    return FetchedDocument(url=fetched.url, status=fetched.status, body=body)


def server_product(body: bytes) -> str:
    lowered = body.lower()
    found = [
        name
        for name, markers in PRODUCT_MARKERS
        if any(marker in lowered for marker in markers)
    ]
    shadowed = {hidden for name in found for hidden in _SHADOWS.get(name, set())}
    kept = [name for name in found if name not in shadowed]
    return " / ".join(kept) if kept else "unknown"


# ---------------------------------------------------------------- comparing


def _normal(url: str) -> tuple[Any, ...]:
    """Scheme, host, port, decoded path and the sorted decoded query pairs."""
    split = urlsplit(url)
    pairs = sorted(parse_qsl(split.query, keep_blank_values=True))
    return (
        split.scheme.lower(),
        (split.hostname or "").lower(),
        split.port,
        unquote(split.path),
        pairs,
    )


def _encoded_as_goat(url: str) -> str:
    """The URL with every raw query value written as the adapters write a
    value (``request_value``): what the web passed on unencoded."""
    base, question, query = url.partition("?")
    if not question:
        return url
    segments = []
    for segment in query.split("&"):
        name, equals, value = segment.partition("=")
        literal = unquote(value) if "%" in value else value
        segments.append(
            f"{name}{equals}{request_value(literal)}" if equals else segment
        )
    return f"{base}?{'&'.join(segments)}"


def _same(built: str, stored: str) -> Verdict | None:
    if built == stored:
        return Verdict(1, "byte-equal")
    if _normal(built) == _normal(stored):
        return Verdict(1, "equal after order and encoding normalisation")
    return None


def compare_template(
    built: str,
    stored: str,
    *,
    description: ServiceDescription | None,
    layer: ServiceLayer | None,
    resource: LayerResource | None,
) -> Verdict:
    same = _same(built, stored)
    if same is not None:
        return same
    if key_params_in(stored) and _same(built, _without_credentials(stored)):
        return Verdict(2, EXPLAINED["key"])
    if "{s}" in stored and _same(built, stored.replace("{s}", "a")):
        return Verdict(2, EXPLAINED["subdomain"])
    if _same(built, _encoded_as_goat(stored)):
        return Verdict(2, EXPLAINED["encoded"])
    if (
        description is not None
        and description.kind == "wms"
        and urlsplit(stored).path.lower().endswith(".xml")
        and description.get_map_base is not None
        and built.startswith(description.get_map_base.partition("?")[0])
    ):
        return Verdict(2, EXPLAINED["static_xml"])
    if (
        isinstance(resource, WmtsResource)
        and resource.style is None
        and layer is not None
        and "/default/" in stored
    ):
        style = default_style(layer)
        if style != "default" and _same(
            built.replace(f"/{style}/", "/default/", 1), stored
        ):
            return Verdict(2, EXPLAINED["wmts_style"])
    return Verdict(3, "unexplained difference")


def _wms_legend_verdict(
    built: str, stored: str, layer: ServiceLayer | None, style: str | None
) -> Verdict:
    same = _same(built, stored)
    if same is not None:
        return same
    if _same(built, _encoded_as_goat(stored)):
        return Verdict(2, EXPLAINED["encoded"])
    stored_query = {name.lower() for name, _ in parse_qsl(urlsplit(stored).query)}
    built_split, stored_split = urlsplit(built), urlsplit(stored)
    if (
        "getlegendgraphic" in built.lower()
        and "getlegendgraphic" in stored.lower()
        and (built_split.hostname, built_split.path)
        == (stored_split.hostname, stored_split.path)
    ):
        built_pairs = parse_qsl(built_split.query, keep_blank_values=True)
        extra = [pair for pair in built_pairs if pair[0].lower() not in stored_query]
        rest = [pair for pair in built_pairs if pair[0].lower() in stored_query]
        if extra and sorted(rest) == sorted(
            parse_qsl(stored_split.query, keep_blank_values=True)
        ):
            return Verdict(2, EXPLAINED["legend_map"])
    own = None
    if layer is not None:
        own = next((s.legend_url for s in layer.styles if s.name == style), None)
    if own is not None and built == own and "getlegendgraphic" in stored.lower():
        return Verdict(2, EXPLAINED["legend_own"])
    return Verdict(3, "unexplained legend difference")


def compare_legends(
    kind: Kind,
    built: Sequence[str],
    stored: object,
    layers: Sequence[ServiceLayer | None],
    styles: Sequence[str | None],
) -> Verdict | None:
    if not isinstance(stored, list):
        if kind == "wmts" and built:
            return Verdict(2, EXPLAINED["wmts_legend"])
        return None if not built else Verdict(None, "no legend stored today")
    if len(stored) != len(built):
        return Verdict(3, f"{len(built)} legends built, {len(stored)} stored")
    verdicts = [
        _wms_legend_verdict(b, s, layer, style)
        if kind == "wms"
        else (_same(b, s) or Verdict(3, "unexplained legend difference"))
        for b, s, layer, style in zip(built, stored, layers, styles, strict=False)
    ]
    worst = (
        max(verdicts, key=lambda v: v.cls or 0)
        if verdicts
        else Verdict(1, "no legends")
    )
    return worst


def _names_in_document(body: bytes, name: str) -> bool:
    """Whether the document names the layer in a Name or Identifier element."""
    escaped = re.escape(name.replace("&", "&amp;").encode())
    pattern = rb"<(?:[\w.-]+:)?(?:Name|Identifier)>\s*" + escaped + rb"\s*</"
    return re.search(pattern, body) is not None


def _refusal_verdict(layer: ServiceLayer, body: bytes) -> Verdict:
    refusal = layer.refusal
    assert refusal is not None
    if refusal.reason == "projection" and not any(
        code in body for code in _WEB_MERCATOR_CODES
    ):
        return Verdict(2, EXPLAINED["projection"])
    return Verdict(
        3, f"layer refused ({refusal.reason} {', '.join(refusal.crs)})".strip()
    )


def _resource_names(resource: LayerResource) -> list[str]:
    if isinstance(resource, WmsResource):
        return list(resource.layers)
    if isinstance(resource, WmtsResource):
        return [resource.layer]
    if isinstance(resource, WfsResource):
        return [resource.type_name]
    return []


def compare_row(
    row: Row,
    route: str,
    description: ServiceDescription,
    body: bytes,
) -> RowResult:
    try:
        resource = resource_from_legacy(row.kind, row.url, row.other_properties)
    except ValueError as error:
        names = row.other_properties.get("layers")
        verdict = (
            Verdict(2, EXPLAINED["no_layers"])
            if row.kind == "wms" and not names
            else Verdict(3, f"no resource from the stored fields: {error}")
        )
        return RowResult(row, route, verdict, None)
    adapter = adapter_for(description.kind)
    names = _resource_names(resource)
    layers = [description.layer(name) for name in names]

    if description.kind == "wfs":
        return _compare_wfs(
            row, route, description, resource, layers[0] if layers else None, body
        )

    built = resolve(description, resource, delivery="browser", connection_host=None)
    fresh = None
    if names and all(layer is not None and layer.refusal is None for layer in layers):
        fresh = resolve(
            description,
            adapter.default_resource(description, names),
            delivery="browser",
            connection_host=None,
        )
    server = None
    if built is not None:
        server = (
            resolve(
                description,
                resource,
                delivery="server",
                connection_host=service_host(row.address),
            )
            is not None
        )
    stored = row.url or ""
    if built is None:
        missing = [
            name for name, layer in zip(names, layers, strict=True) if layer is None
        ]
        refused = [
            layer for layer in layers if layer is not None and layer.refusal is not None
        ]
        if missing:
            listed = [name for name in missing if _names_in_document(body, name)]
            verdict = (
                Verdict(
                    3,
                    f"the adapter misses a layer the document lists: {', '.join(listed)}",
                )
                if listed
                else Verdict(2, EXPLAINED["drift"])
            )
        elif refused:
            verdict = _refusal_verdict(refused[0], body)
        else:
            verdict = Verdict(3, "the adapter builds no request")
        return RowResult(row, route, verdict, None, built, fresh, server)

    template = compare_template(
        built.template,
        stored,
        description=description,
        layer=layers[0] if layers else None,
        resource=resource,
    )
    styles: list[str | None]
    if isinstance(resource, WmsResource):
        styles = list(resource.styles) or [
            layer.styles[0].name if layer and layer.styles else "" for layer in layers
        ]
    else:
        styles = [None] * len(layers)
    legend = compare_legends(
        description.kind,
        built.legend_urls,
        row.other_properties.get("legend_urls"),
        layers,
        styles,
    )
    return RowResult(row, route, template, legend, built, fresh, server)


def _compare_wfs(
    row: Row,
    route: str,
    description: ServiceDescription,
    resource: LayerResource,
    layer: ServiceLayer | None,
    body: bytes,
) -> RowResult:
    assert isinstance(resource, WfsResource)
    if layer is None:
        verdict = (
            Verdict(3, "the adapter misses a feature type the document lists")
            if _names_in_document(body, resource.type_name)
            else Verdict(2, EXPLAINED["drift"])
        )
        return RowResult(row, route, verdict, None)
    default = adapter_for("wfs").default_resource(description, [layer.name])
    assert isinstance(default, WfsResource)
    stored_srs = row.other_properties.get("srs")
    extra = [
        "GetFeature (built, not requested): "
        + get_feature_url(
            description,
            resource,
            output_format=description.json_format,
            start_index=0 if description.paging else None,
            count=1000,
            srs_name=None,
        ),
        f"version {description.version}, json format {description.json_format}, paging {description.paging}, count default {description.count_default}",
    ]
    if stored_srs is None:
        verdict = Verdict(
            1, f"feature type offered; no srs stored, default CRS {default.srs}"
        )
    elif stored_srs == default.srs:
        verdict = Verdict(
            1, f"feature type offered, default CRS byte-equal ({stored_srs})"
        )
    elif default.srs and normalise_crs(stored_srs) == normalise_crs(default.srs):
        verdict = Verdict(
            1,
            f"feature type offered, same CRS spelled {default.srs} (stored {stored_srs})",
        )
    elif stored_srs and normalise_crs(stored_srs) in layer.crs:
        verdict = Verdict(
            2,
            f"stored srs {stored_srs} is offered but not the default ({default.srs}); the resource keeps the stored one",
        )
    else:
        verdict = Verdict(
            3, f"stored srs {stored_srs} not offered (default {default.srs})"
        )
    return RowResult(row, route, verdict, None, extra=extra)


def describe(
    address: str,
    kind: Kind,
    fetched: Mapping[str, Fetched],
    cache: Path,
) -> tuple[ServiceDescription | None, str | None]:
    """The engine's description of the address from the cached documents, or
    the refusal it ends in. A later document that was not fetched is a
    network failure for the engine."""
    documents: dict[str, FetchedDocument] = {}
    for _ in range(MAX_ROUNDS):
        try:
            step = inspect_step(address, kind=kind, documents=documents)
        except ServiceRefused as error:
            detail = f": {error.detail}" if error.detail else ""
            status = f" (HTTP {error.upstream_status})" if error.upstream_status else ""
            return None, f"{error.reason}{status}{detail}"
        if isinstance(step, Described):
            return step.description, None
        for url in step.urls:
            entry = fetched.get(url)
            documents[url] = (
                document_of(entry, cache)
                if entry is not None
                else FetchedDocument(url=url, failure="network")
            )
    return None, "more rounds than MAX_ROUNDS"


def _not_compared(fetched: Fetched | None, refused: str, body: bytes) -> str | None:
    """Why a refused service counts as not compared, or None when the refusal
    is the adapter's own verdict on a capabilities document."""
    if fetched is None:
        return "not fetched"
    if fetched.failure == "network":
        return f"not reachable from here ({fetched.error})"
    if fetched.failure == "timeout":
        return "no answer within 20 s"
    if fetched.failure == "refused":
        return f"address refused by the guard ({fetched.error})"
    if fetched.status in (401, 403):
        return f"needs a key (HTTP {fetched.status})"
    if fetched.status is not None and fetched.status >= 400:
        return f"HTTP {fetched.status}"
    if fetched.truncated:
        return None
    if kind_of_document(body) is None:
        return f"the answer is no capabilities document ({refused})"
    return None


def compare_service(
    key: str,
    kind: Kind,
    route: str,
    rows: Sequence[Row],
    address_of: Any,
    fetched: Mapping[str, Fetched],
    cache: Path,
) -> ServiceResult:
    entry = fetched.get(key)
    result = ServiceResult(key=key, kind=kind, route=route, fetched=entry)
    body = b""
    if entry is not None and entry.body_file:
        body = (cache / entry.body_file).read_bytes()
        result.product = server_product(body)
    descriptions: dict[str, tuple[ServiceDescription | None, str | None]] = {}
    for row in rows:
        address = address_of(row)
        if address not in descriptions:
            descriptions[address] = describe(address, kind, fetched, cache)
        description, refused = descriptions[address]
        if description is None:
            result.refused = refused
            reason = _not_compared(entry, refused or "", body)
            if reason is not None:
                result.not_compared = reason
                result.rows.append(RowResult(row, route, Verdict(None, reason), None))
            elif entry is not None and entry.truncated:
                result.rows.append(
                    RowResult(row, route, Verdict(2, EXPLAINED["too_large"]), None)
                )
            elif refused == "empty":
                result.rows.append(
                    RowResult(row, route, Verdict(2, EXPLAINED["empty"]), None)
                )
            else:
                result.rows.append(
                    RowResult(
                        row,
                        route,
                        Verdict(
                            3, f"the engine refuses a capabilities document: {refused}"
                        ),
                        None,
                    )
                )
            continue
        result.description = result.description or description
        result.rows.append(compare_row(row, route, description, body))
    return result


# ---------------------------------------------------------------- report


def _code(text: str | None) -> str:
    if text is None:
        return "none"
    return "`" + redact_credentials(text).replace("`", "'") + "`"


def _differing(first: str, second: str) -> str:
    """The query parameters whose values differ between two URLs."""
    a = dict(parse_qsl(urlsplit(first).query, keep_blank_values=True))
    b = dict(parse_qsl(urlsplit(second).query, keep_blank_values=True))
    names = sorted(name for name in a.keys() | b.keys() if a.get(name) != b.get(name))
    return (
        ", ".join(f"{name} {a.get(name)!r} vs {b.get(name)!r}" for name in names)
        or "the path"
    )


def _class_name(cls: int | None) -> str:
    return {1: "class 1", 2: "class 2", 3: "class 3", None: "not compared"}[cls]


def write_report(
    out: Path,
    services: Sequence[ServiceResult],
    rows: Sequence[Row],
    seconds: float,
    fetched: Mapping[str, Fetched],
) -> None:
    lines: list[str] = []
    add = lines.append
    add("# Live comparison of the connections adapters (milestone 1b)")
    add("")
    add(
        "Generated by packages/python/goatlib/scripts/compare_live_capabilities.py. Contains real hosts and layer names: keep it out of the repository."
    )
    add("")
    add(f"- run time: {seconds:.1f} s; GETs in the cache: {len(fetched)}")
    add(f"- layers read: {len(rows)} ({dict(Counter(row.kind for row in rows))})")
    add("")
    add("## Counts")
    add("")
    add("| route | kind | layers | class 1 | class 2 | class 3 | not compared |")
    add("|---|---|---|---|---|---|---|")
    table: dict[tuple[str, str], Counter[int | None]] = defaultdict(Counter)
    for service in services:
        for result in service.rows:
            table[(service.route, service.kind)][result.cls] += 1
    for (route, kind), counts in sorted(table.items()):
        add(
            f"| {route} | {kind} | {sum(counts.values())} | {counts[1]} | {counts[2]} | {counts[3]} | {counts[None]} |"
        )
    add("")
    add("## Class 3")
    add("")
    for service in services:
        for result in service.rows:
            if result.cls == 3:
                labels = [result.template.label]
                if result.legend and result.legend.cls == 3:
                    labels.append(result.legend.label)
                add(
                    f"- {result.route} {service.kind} {result.row.layer_id}: {'; '.join(labels)} ({_code(service.key)})"
                )
    add("")
    add("## Services")
    for service in services:
        add("")
        add(f"### {service.route} {service.kind}: {_code(service.key)}")
        add("")
        entry = service.fetched
        if entry is not None:
            add(
                f"- fetch: status {entry.status}, failure {entry.failure}, error {entry.error}, {entry.size} bytes, {entry.seconds} s, content type {entry.content_type}, final address {_code(entry.final_url)}"
            )
        description = service.description
        if description is not None:
            refusals = Counter(
                layer.refusal.reason for layer in description.layers if layer.refusal
            )
            add(
                f"- version {description.version}; server product {service.product}; {len(description.layers)} layers; refusals {dict(refusals) or 'none'}; title {_code(description.title)}"
            )
            add(f"- GetMap/GetFeature base {_code(description.get_map_base)}")
        if service.refused:
            add(f"- engine refusal: {service.refused}")
        if service.not_compared:
            add(f"- not compared: {service.not_compared}")
        for result in service.rows:
            row = result.row
            add("")
            add(
                f"#### layer {row.layer_id} ({row.projects} project links): {_class_name(result.cls)}, {result.template.label}"
            )
            add("")
            add(f"- address read: {_code(row.address)}")
            add(f"- stored url: {_code(row.url)}")
            if row.kind == "wfs" or row.alternative:
                add(
                    f"- stored other_properties: {_code(json.dumps(row.other_properties, sort_keys=True))}"
                )
            if result.built is not None:
                add(f"- built template: {_code(result.built.template)}")
                add(
                    f"- built legends: {', '.join(_code(u) for u in result.built.legend_urls) or 'none'}"
                )
                add(
                    f"- stored legends: {', '.join(_code(u) for u in row.other_properties.get('legend_urls') or []) or 'none'}"
                )
                if result.legend is not None:
                    add(
                        f"- legend: {_class_name(result.legend.cls)}, {result.legend.label}"
                    )
                add(
                    f"- server delivery on the address's host: {'built' if result.server else 'refused'}"
                )
            if result.fresh is not None and (
                result.built is None or result.fresh.template != result.built.template
            ):
                add(
                    f"- a fresh pick (default_resource) builds: {_code(result.fresh.template)}"
                )
                if result.built is not None:
                    add(
                        f"- the fresh pick differs from the built template in: {_differing(result.fresh.template, result.built.template)}"
                    )
            for line in result.extra:
                add(
                    f"- {line.split(': ', 1)[0]}: {_code(line.split(': ', 1)[1]) if ': ' in line else line}"
                )
    out.write_text("\n".join(lines) + "\n")


# ---------------------------------------------------------------- main


def first_url_of(address: str, kind: Kind) -> str | None:
    """The first document the engine names for an address of this kind, or
    None for a direct address (or one the engine refuses before any
    document)."""
    try:
        step = inspect_step(address, kind=kind, documents={})
    except ServiceRefused:
        return None
    return step.urls[0] if isinstance(step, NeedDocuments) else None


def _groups(rows: Iterable[Row], key: Any) -> dict[str, list[Row]]:
    groups: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        value = key(row)
        if value is not None:
            groups[value].append(row)
    return groups


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--env",
        type=Path,
        help=".env file with the POSTGRES_* settings (else the environment)",
    )
    parser.add_argument("--db", help="database name (default POSTGRES_DB, else goat)")
    parser.add_argument(
        "--cache", type=Path, required=True, help="directory for the fetched documents"
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="the Markdown report (outside the repository)",
    )
    parser.add_argument(
        "--offline", action="store_true", help="compare from the cache only"
    )
    parser.add_argument(
        "--derive-wmts",
        action="store_true",
        help="also read WMTS capabilities at the RESTful address",
    )
    args = parser.parse_args()
    started = time.monotonic()

    with connect(args.env, args.db) as connection:
        rows = read_rows(connection)

    services: dict[tuple[str, Kind], list[Row]] = defaultdict(list)
    direct: dict[tuple[str, Kind], list[Row]] = defaultdict(list)
    for row in rows:
        url = first_url_of(row.address, row.kind)
        row.service = url or row.address
        (services if url else direct)[(row.service, row.kind)].append(row)
        if args.derive_wmts and row.kind == "wmts" and url and not fetchable(url):
            derived = derived_wmts_address(row)
            row.alternative = (DERIVED, derived) if derived else None
        reduced = reduced_static_address(row.address)
        if url and fetchable(url) and reduced_static_address(url) and reduced:
            row.alternative = (REDUCED, reduced)

    candidates: list[str | None] = [key for key, _ in services if fetchable(key)]
    candidates += [
        first_url_of(row.alternative[1], row.kind) for row in rows if row.alternative
    ]
    wanted = list(dict.fromkeys(url for url in candidates if url))

    args.cache.mkdir(parents=True, exist_ok=True)
    fetched = load_index(args.cache)
    missing = [url for url in wanted if url not in fetched]
    if missing and not args.offline:
        fetched.update(asyncio.run(_fetch_all(missing, args.cache)))
        save_index(args.cache, fetched)

    results: list[ServiceResult] = []
    for (key, kind), members in sorted(direct.items()):
        result = ServiceResult(key=key, kind=kind, route=STORED)
        for row in members:
            step = inspect_step(row.address, kind=kind, documents={})
            assert isinstance(step, Described)
            result.description = step.description
            result.rows.append(compare_row(row, result.route, step.description, b""))
        results.append(result)
    for (key, kind), members in sorted(services.items()):
        if not fetchable(key):
            result = ServiceResult(key=key, kind=kind, route=STORED)
            result.refused = (
                "the engine reads the stored tile template as a capabilities address"
            )
            for row in members:
                result.rows.append(
                    RowResult(
                        row,
                        result.route,
                        Verdict(
                            3,
                            "the engine builds nothing: it asks for capabilities at the stored tile template",
                        ),
                        None,
                    )
                )
            results.append(result)
            continue
        results.append(
            compare_service(
                key, kind, STORED, members, lambda row: row.address, fetched, args.cache
            )
        )
    alternatives = _groups(
        rows,
        lambda row: None
        if row.alternative is None
        else f"{row.alternative[0]}|{row.kind}|{first_url_of(row.alternative[1], row.kind)}",
    )
    described: set[str] = set()
    for group, members in sorted(alternatives.items()):
        route, group_kind, key = group.split("|", 2)
        result = compare_service(
            key,
            cast(Kind, group_kind),
            route,
            members,
            lambda row: cast(tuple[str, str], row.alternative)[1],
            fetched,
            args.cache,
        )
        results.append(result)
        if route == REDUCED and result.description is not None:
            described.update(row.layer_id for row in members)
    # The stored address of a static file the engine asks with the pasted
    # request's parameters, where the same file without them is described.
    for result in results:
        for row_result in result.rows:
            if (
                result.route == STORED
                and row_result.row.layer_id in described
                and row_result.cls is None
            ):
                row_result.template = Verdict(
                    3,
                    "the engine asks the static .xml address with the pasted request's parameters "
                    f"({result.not_compared}); without them the document is read",
                )

    write_report(args.out, results, rows, time.monotonic() - started, fetched)
    counts = Counter(
        (result.route, result.cls) for service in results for result in service.rows
    )
    print(
        json.dumps(
            {
                f"{route} {_class_name(cls)}": n
                for (route, cls), n in sorted(counts.items(), key=str)
            },
            indent=1,
        )
    )


if __name__ == "__main__":
    main()
