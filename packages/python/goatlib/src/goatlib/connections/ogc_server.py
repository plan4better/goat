"""OGC services: one entry for every service a server offers (WMS, WMTS,
WFS, OGC API Tiles), each read and described by its own kind's adapter.

The address decides what is asked:

- a KVP address (one naming ``SERVICE`` or ``REQUEST``, or a static ``.xml``
  file) and a GeoServer address (a path segment ``geoserver``): the WMS, WMTS
  and WFS capabilities of the same base (``capabilities_request_url`` of the
  address without its request parameters). For GeoServer also the WMTS of
  ``<root>/gwc/service/wmts`` and its OGC API landing pages,
  ``<root>/ogc/features/v1`` and ``<root>/ogc/tiles/v1`` (the tiles API's
  conformance and collections with it, in the same round). A GeoServer root
  itself (or its ``/web`` pages) is read at ``<root>/ows``; one of its OGC
  APIs (``<root>/ogc/...``) follows the rules below.
- an OGC API address (a path ending in ``/collections``): only the landing
  page, ``/conformance`` and ``/collections``, never a KVP request.
- any other address: first those three, as an OGC API; the KVP requests only
  once the landing page answered as no landing page (no links ``conformance``
  and ``data``).

Each service that answers gets its description in ``parts``, keyed by offer
kind, and an offer in ``offers`` (address, version, how many layers it
lists, refused ones included). A service whose first document failed or that
its adapter refuses is left out; a WMTS found at the KVP base and under
``/gwc`` keeps the KVP one. In 2a the Features offer is always read with WFS
(``protocol``); the OGC API Features landing page is asked for already, so
the entry needs no new round once its copies exist. The entry itself lists
no layers and draws nothing.

Standard library, pydantic and goatlib.connections only.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar
from urllib.parse import parse_qsl, unquote_plus, urlsplit, urlunsplit

from pydantic import BaseModel

from goatlib.connections import ogcapi_tiles
from goatlib.connections.address import OGC_REQUEST_PARAMS
from goatlib.connections.documents import DocumentRefused, fetch_refusal
from goatlib.connections.limits import DescriptionBudget, check_description_size
from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    Kind,
    MapRequest,
    OfferKind,
    OgcOffer,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.ogc import get_map_base_of, http_address
from goatlib.connections.registry import adapter_for
from goatlib.connections.resources import EmptyResource, LayerResource

# The order offers are listed in.
OFFER_ORDER: tuple[OfferKind, ...] = ("wms", "wmts", "wfs", "ogcapi_tiles")
# The web's label of each offer (``apps/web/i18n``).
OFFER_LABEL_KEYS: dict[OfferKind, str] = {
    "wms": "connection_offer_wms",
    "wmts": "connection_offer_wmts",
    "wfs": "connection_offer_features",
    "ogcapi_tiles": "connection_offer_vector_tiles",
}

_GEOSERVER = "geoserver"
_GWC_WMTS = "/gwc/service/wmts"
_FEATURES_API = "/ogc/features/v1"
_TILES_API = "/ogc/tiles/v1"


@dataclass(frozen=True)
class _Probe:
    """One service asked for: its offer kind and the address its adapter
    reads."""

    kind: OfferKind
    address: str


def _geoserver_root(address: str) -> tuple[str, str] | None:
    """The GeoServer root of the address (scheme, host and path up to the
    segment ``geoserver``, in any case) and the path after it; None for an
    address without that segment."""
    split = urlsplit(address.strip())
    segments = split.path.split("/")
    for index, segment in enumerate(segments):
        if segment.lower() == _GEOSERVER:
            root = urlunsplit(
                (split.scheme, split.netloc, "/".join(segments[: index + 1]), "", "")
            )
            return get_map_base_of(root), "/".join(segments[index + 1 :])
    return None


def _query_names(address: str) -> set[str]:
    return {
        name.lower()
        for name, _ in parse_qsl(
            urlsplit(address.strip()).query, keep_blank_values=True
        )
    }


def _is_kvp(address: str) -> bool:
    """Whether the address names an OGC request (``SERVICE`` or ``REQUEST``)
    or is a static capabilities file."""
    split = urlsplit(address.strip())
    return bool(_query_names(address) & {"service", "request"}) or (
        split.path.lower().endswith(".xml")
    )


def _is_collections(address: str) -> bool:
    return urlsplit(address.strip()).path.rstrip("/").lower().endswith("/collections")


def _kvp_base(address: str, geoserver: tuple[str, str] | None) -> str:
    """The address the WMS, WMTS and WFS capabilities are asked on: without
    the parameters of a pasted request (``OGC_REQUEST_PARAMS``, when it names
    ``REQUEST``), as ``get_map_base_of`` writes it, so the WMS adapter asks
    the same WFS capabilities URL the WFS probe asks. A static ``.xml`` file
    stays as typed. A GeoServer root, or one of its ``/web`` pages, is read
    at ``<root>/ows``, the query kept."""
    typed = address.strip()
    split = urlsplit(typed)
    if split.path.lower().endswith(".xml"):
        return typed
    if geoserver is not None:
        root, rest = geoserver
        if not rest.strip("/") or rest.lower().startswith("web"):
            split = split._replace(path=f"{urlsplit(root).path}/ows")
    if "request" in _query_names(typed):
        kept = [
            segment
            for segment in split.query.split("&")
            if segment
            and unquote_plus(segment.partition("=")[0]).lower()
            not in OGC_REQUEST_PARAMS
        ]
        split = split._replace(query="&".join(kept))
    return get_map_base_of(urlunsplit(split._replace(fragment="")))


def _on_root(root: str, path: str, base: str) -> str:
    """``path`` under the GeoServer root, with the query the KVP base keeps
    (the server's own parameters, a key typed into the address)."""
    query = urlsplit(base).query
    return f"{root}{path}?{query}" if query else f"{root}{path}"


def _kvp_probes(base: str) -> list[_Probe]:
    return [_Probe("wms", base), _Probe("wmts", base), _Probe("wfs", base)]


def _probes(
    address: str, have: Mapping[str, FetchedDocument]
) -> tuple[list[_Probe], list[str]]:
    """The services to ask for, in offer order (a WMTS at the KVP base before
    the one under ``/gwc``), and the documents asked for besides theirs (a
    GeoServer's OGC API Features landing page).
    ``ServiceRefused("invalid")`` for an address that is not http or https."""
    http_address(address)
    if _is_collections(address):
        return [_Probe("ogcapi_tiles", address)], []
    geoserver = _geoserver_root(address)
    if geoserver is not None and geoserver[1].lower().startswith("ogc/"):
        # One of GeoServer's OGC APIs: read as any OGC API address.
        geoserver = None
    if geoserver is not None or _is_kvp(address):
        base = _kvp_base(address, geoserver)
        probes = _kvp_probes(base)
        if geoserver is None:
            return probes, []
        root = geoserver[0]
        probes += [
            _Probe("wmts", _on_root(root, _GWC_WMTS, base)),
            _Probe("ogcapi_tiles", _on_root(root, _TILES_API, base)),
        ]
        features = ogcapi_tiles.landing_url(_on_root(root, _FEATURES_API, base))
        return probes, [features]
    api = _Probe("ogcapi_tiles", address)
    landing = have.get(ogcapi_tiles.landing_url(address))
    if landing is None or ogcapi_tiles.is_landing(landing):
        return [api], []
    return [*_kvp_probes(_kvp_base(address, None)), api], []


def _failed(document: FetchedDocument | None) -> bool:
    return (
        document is None
        or document.failure is not None
        or document.body is None
        or (document.status or 200) >= 400
    )


def _part(
    probe: _Probe, documents: Mapping[str, FetchedDocument]
) -> ServiceDescription | None:
    """The probe's service as its adapter describes it; None when its first
    document failed or the adapter refuses what came back."""
    adapter = adapter_for(probe.kind)
    try:
        first = adapter.documents(probe.address, {})
        if not first or _failed(documents.get(first[0])):
            return None
        return adapter.parse(probe.address, documents)
    except (ServiceRefused, DocumentRefused):
        return None


def _no_offer(documents: Mapping[str, FetchedDocument]) -> ServiceRefused:
    """Why nothing answered, as ``documents.fetch_refusal`` reads a first
    document: ``refused_address`` when the guard refused a request (all go
    to the address's host), ``refused_sign_in`` when one was refused with
    401 or 403, else ``unrecognised``."""
    refusals = [fetch_refusal(document) for document in documents.values()]
    for reason in ("refused_address", "refused_sign_in"):
        found = next((r for r in refusals if r and r.reason == reason), None)
        if found is not None:
            return found
    return ServiceRefused("unrecognised")


class OgcServerAdapter:
    kind: ClassVar[Kind] = "ogc"
    resource_model: ClassVar[type[BaseModel]] = EmptyResource

    def detect(self, address: str) -> ServiceDescription | None:
        """None: a server is always read from its services' documents."""
        return None

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        """What every service still to be asked needs next (its adapter's
        ``documents``), each URL once, in offer order; [] when done."""
        probes, extra = _probes(address, have)
        wanted: list[str] = []
        for probe in probes:
            try:
                wanted += adapter_for(probe.kind).documents(probe.address, have)
            except (ServiceRefused, DocumentRefused):
                continue
        wanted += extra
        return [url for url in dict.fromkeys(wanted) if url not in have]

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The entry: an offer and a part per service that answered.

        ``ServiceRefused``: ``invalid`` for an address that is not http or
        https; when no service answered, ``refused_address`` if the guard
        refused a request, ``refused_sign_in`` if one was refused with 401
        or 403, else ``unrecognised``.
        ``DocumentRefused("too_large")`` for parts that together describe
        more than ``DESCRIPTION_MAX_BYTES``.
        """
        probes, _ = _probes(address, documents)
        parts: dict[OfferKind, ServiceDescription] = {}
        found_at: dict[OfferKind, str] = {}
        for probe in probes:
            if probe.kind in parts:
                continue
            part = _part(probe, documents)
            if part is not None:
                parts[probe.kind] = part
                found_at[probe.kind] = probe.address
        if not parts:
            raise _no_offer(documents)
        ordered = {kind: parts[kind] for kind in OFFER_ORDER if kind in parts}
        budget = DescriptionBudget()
        for part in ordered.values():
            budget.charge_size(len(part.model_dump_json().encode()))
        offers = [
            OgcOffer(
                kind=kind,
                url=found_at[kind],
                version=part.version,
                count=len(part.layers),
                protocol="wfs" if kind == "wfs" else None,
            )
            for kind, part in ordered.items()
        ]
        first = next(iter(ordered.values()))
        description = ServiceDescription(
            kind="ogc",
            address=address.strip(),
            title=first.title,
            multiple=True,
            mode="live",
            direct=False,
            provider=next(
                (part.provider for part in ordered.values() if part.provider), None
            ),
            offers=offers,
            parts={str(kind): part for kind, part in ordered.items()},
        )
        check_description_size(description)
        return description

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        """None to give: the entry's layers belong to its services."""
        raise ValueError("an OGC services entry lists no layers of its own")

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """None: the entry draws nothing, its services do."""
        return None


ADAPTER = OgcServerAdapter()
