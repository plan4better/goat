"""The inspect engine: what a service address needs read, what it describes,
and the forms a description takes for the browser and for storage.

The engine never fetches. ``inspect_step`` is called in rounds: it names the
documents it still needs (``NeedDocuments``) until it has them, then gives
the description (``Described``). The caller (geoapi's inspect route and
description cache, a tools worker) fetches each round, on the server or
through the browser, and stops after ``MAX_ROUNDS`` rounds.

Pydantic and goatlib.connections at import, so core can import it on the
slim image: the adapters, and defusedxml with them, load when a kind is
first used (``registry.adapter_for``).
"""

from collections.abc import Callable, Mapping, Sequence
from typing import cast
from urllib.parse import parse_qsl, unquote_plus, urlsplit, urlunsplit

from pydantic import BaseModel

from goatlib.connections.address import (
    OGC_REQUEST_PARAMS,
    host_of,
    key_param_of,
    key_params_in,
    one_subdomain,
    strip_query_param,
)
from goatlib.connections.auth import append_query_segment
from goatlib.connections.documents import DocumentRefused, fetch_refusal, parse_xml
from goatlib.connections.limits import INSPECT_MAX_BYTES, fetched_bytes
from goatlib.connections.model import (
    DETAIL_MAX_CHARS,
    Delivery,
    FetchedDocument,
    Kind,
    MapRequest,
    Refusal,
    ServiceDescription,
    ServiceLayer,
    ServiceRefused,
)
from goatlib.connections.ogc import (
    OgcKind,
    capabilities_request_url,
    http_address,
    kind_of_document,
)
from goatlib.connections.registry import (
    ADAPTER_MODULES,
    adapter_for,
    detect_direct,
    kind_of_address,
)
from goatlib.connections.resources import LayerResource
from goatlib.utils.credentials import (
    redact_credentials,
    redact_secrets,
    replace_secrets,
)

# The most rounds of documents one inspection asks for: the capabilities,
# then for a WMS the WFS capabilities of the same address.
MAX_ROUNDS = 3

# The kinds whose adapters name every document themselves: ``inspect_step``
# asks them for documents until they need none, then for the description.
DOCUMENT_KINDS: frozenset[Kind] = frozenset({"ogc", "ogcapi_tiles", "vector_tiles"})

# The parameters a pasted request names its layers in, lower case.
_LAYER_PARAMS = frozenset({"layers", "layer", "typename", "typenames"})
# The root elements of an OGC exception report, and the elements holding its
# text, by name without namespace.
_EXCEPTION_REPORTS = frozenset({"ExceptionReport", "ServiceExceptionReport"})
_EXCEPTION_TEXTS = frozenset({"ExceptionText", "ServiceException"})


class NeedDocuments(BaseModel):
    """The documents to fetch before the next step, by URL."""

    urls: list[str]


class Described(BaseModel):
    """What the service offers."""

    description: ServiceDescription


def service_host(address: str) -> str | None:
    """The host a connection's requests go to: ``host_of`` the address with
    its subdomain placeholder filled as in the one template the gateway
    requests (``one_subdomain``: ``{s}`` as ``a``, ``{switch:...}`` as its
    first entry); ``host_of`` the raw address would give
    ``{s}.tile.example.org``.

    Callers pass ``service_host(connection.url)`` as ``connection_host``
    (``resolve``, the adapters' ``map_request``) and as ``UpstreamAuth.host``
    (``auth.apply_auth``), so a subdomain service is compared and signed on
    the host its tiles are requested from. ``for_browser`` applies it to its
    ``address`` itself.
    """
    return host_of(one_subdomain(address))


def _local(tag: str) -> str:
    """An element's name without its namespace."""
    return tag.rpartition("}")[2]


def _pasted_request(address: str) -> list[tuple[str, str]] | None:
    """The decoded query pairs of an address that pastes a request other than
    ``GetCapabilities`` (a GetMap, GetTile or GetFeature); None for any
    other address. ``REQUEST`` is matched in any case, as
    ``capabilities_request_url`` matches it."""
    pairs = parse_qsl(urlsplit(address).query, keep_blank_values=True)
    request = next((value for name, value in pairs if name.lower() == "request"), None)
    if request is None or request.lower() == "getcapabilities":
        return None
    return pairs


def _reduced(address: str) -> str:
    """The address the adapters read: a pasted request without its
    ``OGC_REQUEST_PARAMS`` (matched by decoded, lower-cased name, as
    ``capabilities_request_url`` drops them) and without a fragment, the
    server's own parameters kept exactly as typed; any other address as it
    is. Expects an address ``capabilities_request_url`` accepted."""
    if _pasted_request(address) is None:
        return address
    split = urlsplit(address)
    kept = [
        segment
        for segment in split.query.split("&")
        if segment
        and unquote_plus(segment.partition("=")[0]).lower() not in OGC_REQUEST_PARAMS
    ]
    return urlunsplit(split._replace(query="&".join(kept), fragment=""))


def _preselect(address: str, description: ServiceDescription) -> list[str]:
    """The layers a pasted request names (``LAYERS``, ``LAYER``,
    ``TYPENAME`` or ``TYPENAMES``, comma separated) that the description
    lists, each once, in the order named; [] for any other address."""
    pairs = _pasted_request(address)
    if pairs is None:
        return []
    named = (
        part.strip()
        for name, value in pairs
        if name.lower() in _LAYER_PARAMS
        for part in value.split(",")
    )
    offered = {layer.name for layer in description.layers}
    return [name for name in dict.fromkeys(named) if name in offered]


def _first_body(document: FetchedDocument) -> bytes:
    """The body of the first document, or the refusal its fetch ended in
    (``documents.fetch_refusal``)."""
    refusal = fetch_refusal(document)
    if refusal is not None or document.body is None:
        raise refusal or ServiceRefused("unreachable")
    return document.body


def exception_detail(body: bytes, secrets: Sequence[str]) -> str | None:
    """The text of an OGC exception report (``ExceptionReport`` or
    ``ServiceExceptionReport``, which servers send with HTTP 200, to a
    capabilities request here and to a GetFeature page of a WFS copy): its
    ``ExceptionText`` and ``ServiceException`` elements joined by a space,
    each run of whitespace one space, redacted and then cut to
    ``DETAIL_MAX_CHARS``, so no cut leaves part of a secret or a credential
    unredacted. Each element's text loses the ``secrets`` as written
    (``replace_secrets``) before its whitespace is collapsed, so a secret
    holding a run of spaces is still found; the joined text then passes
    through ``redact_credentials``. Secrets go first: the other way round,
    the user info rule would end a password holding an ``@`` at that ``@``
    and leave the rest of it. None for any other document and for a report
    without text."""
    try:
        root = parse_xml(body)
    except ServiceRefused:
        return None
    if _local(root.tag) not in _EXCEPTION_REPORTS:
        return None
    texts = (
        " ".join(replace_secrets("".join(element.itertext()), secrets).split())
        for element in root.iter()
        if isinstance(element.tag, str) and _local(element.tag) in _EXCEPTION_TEXTS
    )
    text = " ".join(text for text in texts if text)
    return redact_credentials(text)[:DETAIL_MAX_CHARS] if text else None


def _first_kind(body: bytes, kind: Kind | None, secrets: Sequence[str]) -> OgcKind:
    """The kind of capabilities the first document is; ``unrecognised`` for
    a document that is none, with the text of an exception report as its
    ``detail``, and for one of another kind than ``kind``.

    ``kind_of_document`` is asked first and the exception report is looked
    for only when it finds no kind: a report is never a capabilities
    document, so this gives the answer the report check before the kind
    check would, and a capabilities document is parsed only once here.
    ``DocumentRefused`` propagates."""
    found = kind_of_document(body)
    if found is None:
        raise ServiceRefused("unrecognised", detail=exception_detail(body, secrets))
    if kind is not None and found != kind:
        raise ServiceRefused("unrecognised")
    return found


def _documents_step(
    address: str, kind: Kind, documents: Mapping[str, FetchedDocument]
) -> NeedDocuments | Described:
    """A step for a kind of ``DOCUMENT_KINDS``: the documents its adapter
    still names, else what it parses from them. Once the documents fetched
    hold more than ``INSPECT_MAX_BYTES`` none is asked any more, and the
    adapter parses what it has. ``ServiceRefused``:
    ``invalid`` for an address that is not http or https, ``unrecognised``
    for a kind without an adapter yet, ``document_refused`` for a document
    refused (``DocumentRefused``), and whatever the adapter refuses with.
    A subdomain placeholder in the host (a tile template's) is read filled
    (``one_subdomain``)."""
    http_address(one_subdomain(address))
    if kind not in ADAPTER_MODULES:
        raise ServiceRefused("unrecognised")
    adapter = adapter_for(kind)
    try:
        # Past the read budget nothing more is asked; the adapter refuses
        # what it could not finish (``limits.INSPECT_MAX_BYTES``).
        if fetched_bytes(documents) <= INSPECT_MAX_BYTES:
            wanted = adapter.documents(address, documents)
            missing = [url for url in dict.fromkeys(wanted) if url not in documents]
            if missing:
                return NeedDocuments(urls=missing)
        return Described(description=adapter.parse(address, documents))
    except DocumentRefused:
        raise ServiceRefused("document_refused") from None


def inspect_step(
    address: str,
    *,
    kind: Kind | None,
    documents: Mapping[str, FetchedDocument],
    secrets: Sequence[str] = (),
) -> NeedDocuments | Described:
    """The next step of reading the service at ``address``: the documents to
    fetch, or the description once every document is in ``documents``.

    Without a ``kind``, the address's shape names one first
    (``registry.kind_of_address``: a ``.pmtiles`` file, a TileJSON, a
    ``{z}/{x}/{y}.pbf`` or ``.mvt`` template are vector tiles, never an XYZ
    raster); a ``kind`` given is kept. A direct address (a tile template, a
    COG; only ``kind`` when given) is described at once; an ``xyz`` or
    ``cog`` address that is none is ``unrecognised``. A kind of
    ``DOCUMENT_KINDS`` (an OGC services entry, OGC API Tiles, vector tiles)
    names every document through its adapter (``_documents_step``): its
    rounds are its adapter's ``documents``, then ``parse``. Otherwise the
    first document is the capabilities request of the address as typed
    (``capabilities_request_url``, which reads the kind from the typed
    address and drops a pasted request itself). Only the
    first document is checked here (``_first_body``, ``_first_kind``); later
    ones are the adapter's business, so a failed WFS capabilities only
    leaves ``also_wfs`` None, and a failed first document ends the
    inspection before any later one is asked for. A server that
    answers with another kind than the one asked for (an address naming no
    kind is asked as a WMS) is read as the kind it answered with: its answer
    stands for that kind's capabilities request too.

    The adapters, ``get_map_base`` and ``description.address`` see the
    address without a pasted request's parameters (``_reduced``);
    ``description.preselect`` holds the layers the pasted request names
    (``_preselect``). Each step parses the documents it has before it asks
    for more, so a service without layers is refused before its WFS
    capabilities are fetched.

    ``ServiceRefused``: ``invalid`` for an address that is not http or
    https, ``document_refused`` for a document refused before or while it
    is read (``DocumentRefused``: size, entities, the layer and description
    caps), and whatever the first document or the adapter refuses with.
    ``detail`` is redacted with ``secrets`` (the sign-in's, ``redact_secrets``)
    before it is cut, so a secret across the cut leaves no prefix; a string
    raises ``TypeError``. The caller counts the rounds (``MAX_ROUNDS``) and
    may redact ``detail`` once more.
    """
    if isinstance(secrets, str):
        # Every character of the string would be a secret of its own.
        raise TypeError("secrets must be a sequence of strings, not a string")
    typed = address.strip()
    if kind is None:
        kind = kind_of_address(typed)
    direct = detect_direct(typed, kind)
    if direct is not None:
        return Described(description=direct)
    if kind in DOCUMENT_KINDS:
        return _documents_step(typed, kind, documents)
    if kind == "xyz" or kind == "cog":
        http_address(typed)
        raise ServiceRefused("unrecognised")
    # Only the OGC kinds are left.
    first_url = capabilities_request_url(typed, cast(OgcKind | None, kind))
    first = documents.get(first_url)
    if first is None:
        return NeedDocuments(urls=[first_url])
    reduced = _reduced(typed)
    try:
        found = _first_kind(_first_body(first), kind, secrets)
        adapter = adapter_for(found)
        # Where the adapter looks for its capabilities; another URL when the
        # server answered with another kind than asked for.
        own = capabilities_request_url(reduced, found)
        if own not in documents:
            documents = {**documents, own: first}
        description = adapter.parse(reduced, documents)
        wanted = adapter.documents(reduced, documents)
    except DocumentRefused:
        raise ServiceRefused("document_refused") from None
    missing = [url for url in dict.fromkeys(wanted) if url not in documents]
    if missing:
        return NeedDocuments(urls=missing)
    preselect = _preselect(typed, description)
    return Described(
        description=description.model_copy(update={"preselect": preselect})
    )


def resolve(
    description: ServiceDescription,
    resource: LayerResource,
    *,
    delivery: Delivery,
    connection_host: str | None,
) -> MapRequest | None:
    """What the map loads for the resource (the adapter's ``map_request``);
    None when it is not offered.

    Server delivery: also None without a ``connection_host``, or when the
    built template or a built legend URL is on another host, compared by
    ``host_of`` the URL as it will be sent. A second check behind the
    adapters' (a WMS legend on another host has already become a
    GetLegendGraphic request by then); for a direct address (XYZ, COG) it is
    the only one. Callers pass ``service_host(connection.url)``.
    """
    request = adapter_for(description.kind).map_request(
        description, resource, delivery=delivery, connection_host=connection_host
    )
    if request is None or delivery != "server":
        return request
    sent = (request.template, *request.legend_urls)
    if connection_host is None or any(host_of(url) != connection_host for url in sent):
        return None
    return request


def _map_texts(
    description: ServiceDescription, change: Callable[[str], str]
) -> ServiceDescription:
    """The description with ``change`` applied to every text a person reads:
    its title, provider and attribution, each layer's title, abstract, group
    title and group id (a WMS builds the id from the titles of unnamed
    groups), and each style's title. A change that gives the same text for the same text
    keeps the layers of one group together."""

    def optional(text: str | None) -> str | None:
        return None if text is None else change(text)

    layers = [
        layer.model_copy(
            update={
                "title": change(layer.title),
                "abstract": optional(layer.abstract),
                "group_title": optional(layer.group_title),
                "group_id": change(layer.group_id),
                "styles": [
                    style.model_copy(update={"title": optional(style.title)})
                    for style in layer.styles
                ],
            }
        )
        for layer in description.layers
    ]
    return description.model_copy(
        update={
            "title": change(description.title),
            "provider": optional(description.provider),
            "attribution": optional(description.attribution),
            "layers": layers,
        }
    )


def _map_urls(
    description: ServiceDescription, change: Callable[[str], str]
) -> ServiceDescription:
    """The description with ``change`` applied to every URL it holds:
    ``address``, ``get_map_base``, ``tile_kvp_base``, ``tile_template``,
    each offer's ``url``, each layer's ``resource_template`` and ``browser``
    request, each style's ``legend_url``. Not the ``parts``: each is a
    description of its own (``_per_part``)."""

    def optional(url: str | None) -> str | None:
        return None if url is None else change(url)

    def request(found: MapRequest | None) -> MapRequest | None:
        if found is None:
            return None
        return found.model_copy(
            update={
                "template": change(found.template),
                "legend_urls": [change(url) for url in found.legend_urls],
            }
        )

    layers = [
        layer.model_copy(
            update={
                "resource_template": optional(layer.resource_template),
                "browser": request(layer.browser),
                "styles": [
                    style.model_copy(update={"legend_url": optional(style.legend_url)})
                    for style in layer.styles
                ],
            }
        )
        for layer in description.layers
    ]
    return description.model_copy(
        update={
            "address": change(description.address),
            "get_map_base": optional(description.get_map_base),
            "tile_kvp_base": optional(description.tile_kvp_base),
            "tile_template": optional(description.tile_template),
            "offers": [
                offer.model_copy(update={"url": change(offer.url)})
                for offer in description.offers
            ],
            "layers": layers,
        }
    )


def _per_part(
    description: ServiceDescription,
    form: Callable[[ServiceDescription], ServiceDescription],
) -> ServiceDescription:
    """``form`` of an OGC services entry without its parts, and of each part
    as the description of its own service. Only for a description with
    parts: ``form`` calls back here for one with parts."""
    parts = {kind: form(part) for kind, part in description.parts.items()}
    entry = form(description.model_copy(update={"parts": {}}))
    return entry.model_copy(update={"parts": parts})


def _map_namespaces(
    description: ServiceDescription, change: Callable[[str], str]
) -> ServiceDescription:
    """The description with ``change`` applied to the URI of each layer's
    namespace (a WFS's prefixed type names). A namespace URI is a name the
    server writes, never fetched, so ``_map_urls`` (which ``from_storage``
    puts keys back with) leaves it alone, while the key parameters and the
    secrets are taken out of it as out of a URL."""
    layers = [
        layer
        if layer.namespace is None
        else layer.model_copy(
            update={"namespace": (layer.namespace[0], change(layer.namespace[1]))}
        )
        for layer in description.layers
    ]
    return description.model_copy(update={"layers": layers})


def _server_layer(
    layer: ServiceLayer,
    refusal: Refusal | None,
    legend_path: Callable[[str, int], str] | None,
    served: Callable[[str], bool],
) -> ServiceLayer:
    """A layer as a browser receives it for server delivery: no upstream
    address, and each legend the gateway serves (``served`` of its URL, on
    a layer that is not refused) a gateway path, ``legend_path`` of the
    layer's name and the style's index; any other legend, and every legend
    before a connection exists, none."""
    styles = [
        style.model_copy(
            update={
                "legend_url": legend_path(layer.name, n)
                if style.legend_url
                and legend_path is not None
                and refusal is None
                and served(style.legend_url)
                else None
            }
        )
        for n, style in enumerate(layer.styles)
    ]
    return layer.model_copy(
        update={
            "refusal": refusal,
            "styles": styles,
            "resource_template": None,
            "browser": None,
        }
    )


def for_browser(
    description: ServiceDescription,
    *,
    delivery: Delivery,
    address: str,
    secrets: Sequence[str],
    key_param: str | None,
    legend_path: Callable[[str, int], str] | None,
    part_legend_path: Callable[[str], Callable[[str, int], str] | None] | None = None,
) -> ServiceDescription:
    """The description as a browser receives it; secrets never leave the
    server.

    ``address`` is the connection's stored address, or the typed one before
    a connection exists; it never carries the sign-in's key.

    Browser delivery: every layer gets ``browser``, what the map loads for
    it in the service's defaults (None for a refused layer or a WFS); the
    URL fields stay. Server delivery: no upstream address reaches the
    browser. A layer of a live description whose request cannot be built
    on the connection's host (``service_host(address)``: a WMTS resource
    URL, or a static WMS file's GetMap address, on another host) is refused
    as ``other_host``, since the gateway sends only to that host; so is
    every layer of a WFS whose GetFeature address (``get_map_base``, a
    static file's) is on another host, where a server copy would send the
    sign-in's requests.
    A PMTiles layer is never refused so: the gateway reads the file by
    range, with no template.
    Then ``get_map_base``, ``tile_kvp_base``, ``tile_template``, each
    ``resource_template`` and ``browser`` are dropped, the description's
    address becomes ``address``, and each legend the gateway serves becomes
    ``legend_path(layer, n)``: none for a refused layer (``other_host``
    included), for a WMTS legend on another host (the gateway drops it) and
    without ``legend_path``.

    Both: the texts (``_map_texts``) pass through ``redact_secrets`` with
    ``secrets``, ``key_param`` is stripped from every URL left, and a WFS
    namespace URI (kept, GetFeature names it) loses ``key_param`` and the
    secrets. Browser delivery also replaces the secrets in the URL fields
    (``replace_secrets``); they are the sign-in's, so a key typed into the
    address stays.

    An OGC services entry's parts each get ``part_for_browser``, with
    ``part_legend_path(kind)`` as the legend path of the part of that offer
    kind (none without it); the offers' URLs are treated as URL fields.
    """
    if description.parts:
        entry = for_browser(
            description.model_copy(update={"parts": {}}),
            delivery=delivery,
            address=address,
            secrets=secrets,
            key_param=key_param,
            legend_path=legend_path,
        )
        parts = {
            kind: part_for_browser(
                part,
                delivery=delivery,
                address=address,
                secrets=secrets,
                key_param=key_param,
                legend_path=None
                if part_legend_path is None
                else part_legend_path(kind),
            )
            for kind, part in description.parts.items()
        }
        return entry.model_copy(update={"parts": parts})
    adapter = adapter_for(description.kind)
    # The first layer of each name, the one ``description.layer`` finds.
    first: dict[str, ServiceLayer] = {}
    for layer in description.layers:
        first.setdefault(layer.name, layer)

    def request(layer: ServiceLayer, wanted: Delivery) -> MapRequest | None:
        """``resolve`` of the layer's default resource. The adapters look up
        only the layers a resource names (``description.layer``, a scan of
        every layer), so each layer is resolved on a copy that lists only
        the layer of its name, and the form takes time linear in the
        number of layers."""
        alone = description.model_copy(update={"layers": [first[layer.name]]})
        resource = adapter.default_resource(alone, [layer.name])
        host = None if wanted == "browser" else service_host(address)
        return resolve(alone, resource, delivery=wanted, connection_host=host)

    if delivery == "browser":
        layers = [
            layer.model_copy(
                update={
                    "browser": None
                    if layer.refusal is not None
                    else request(layer, "browser")
                }
            )
            for layer in description.layers
        ]
        form = description.model_copy(update={"layers": layers})
    else:
        host = service_host(address)
        foreign_copy = (
            description.mode == "copy"
            and description.get_map_base is not None
            and host_of(description.get_map_base) != host
        )

        def served(legend: str) -> bool:
            # A WMS legend on another host becomes GetLegendGraphic on the
            # GetMap address; a WMTS one has nothing to become and is dropped.
            return description.kind != "wmts" or host_of(legend) == host

        # A PMTiles file has no template: the gateway reads it by range.
        by_range = description.tile_format == "pmtiles"
        layers = []
        for layer in description.layers:
            refusal = layer.refusal
            if refusal is None and (
                foreign_copy
                or (
                    description.mode == "live"
                    and not by_range
                    and request(layer, "server") is None
                )
            ):
                refusal = Refusal(reason="other_host")
            layers.append(_server_layer(layer, refusal, legend_path, served))
        form = description.model_copy(
            update={
                "address": address,
                "get_map_base": None,
                "tile_kvp_base": None,
                "tile_template": None,
                "layers": layers,
            }
        )
    form = _map_texts(form, lambda text: redact_secrets(text, secrets))

    def without_key(url: str) -> str:
        return strip_query_param(url, key_param) if key_param else url

    if delivery == "browser":
        # The sign-in's secrets; a key typed into the address is none of them.
        form = _map_urls(form, lambda url: replace_secrets(without_key(url), secrets))
    elif key_param:
        form = _map_urls(form, without_key)
    return _map_namespaces(form, lambda uri: replace_secrets(without_key(uri), secrets))


def part_for_browser(
    part: ServiceDescription,
    *,
    delivery: Delivery,
    address: str,
    secrets: Sequence[str],
    key_param: str | None,
    legend_path: Callable[[str, int], str] | None,
) -> ServiceDescription:
    """One service of an OGC services entry as a browser receives it: the
    ``for_browser`` form of the service it describes, built on the part's
    own address (whose host decides which layers are refused
    ``other_host``). Server delivery: the form then names ``address``, the
    entry's own address, instead of the part's, so no upstream address
    reaches the browser for a part either; browser delivery keeps the
    part's address, which the browser requests. ``legend_path`` names this
    part's legends (the entry and the offer kind)."""
    form = for_browser(
        part,
        delivery=delivery,
        address=part.address,
        secrets=secrets,
        key_param=key_param,
        legend_path=legend_path,
    )
    if delivery == "server":
        form = form.model_copy(update={"address": address})
    return form


def for_storage(
    description: ServiceDescription, *, secrets: Sequence[str]
) -> ServiceDescription:
    """The form stored in ``customer.connection.service_description``: what
    the gateway needs to build upstream requests again, without a key or a
    secret.

    Every URL field (``_map_urls``) loses every query parameter
    ``key_params_in`` names, in any spelling (``strip_query_param``,
    placeholders kept as they are), and then each secret in ``secrets``
    (``replace_secrets``: the secrets alone, no credential rule, so an
    address that only looks like it holds a password keeps working; one
    that holds a secret loses it). A WFS namespace URI is treated the same
    way (``_map_namespaces``). Every text (``_map_texts``) passes through
    ``redact_secrets``. Each layer's ``browser`` is dropped (``for_browser``
    builds it again).
    The URL fields are otherwise kept: the gateway builds upstream requests
    from them, ``from_storage`` puts back a key the connection's own address
    carries, and ``apply_auth`` adds the sign-in to each request. An OGC
    services entry's parts are stored the same way, each on its own
    (``_per_part``).
    """
    if description.parts:
        return _per_part(description, lambda one: for_storage(one, secrets=secrets))

    def stored_url(url: str) -> str:
        for name in key_params_in(url):
            url = strip_query_param(url, name)
        return replace_secrets(url, secrets)

    def stored_text(text: str) -> str:
        return redact_secrets(text, secrets)

    without_browser = description.model_copy(
        update={
            "layers": [
                layer.model_copy(update={"browser": None})
                for layer in description.layers
            ]
        }
    )
    stored = _map_texts(_map_urls(without_browser, stored_url), stored_text)
    return _map_namespaces(stored, stored_url)


def from_storage(
    description: ServiceDescription, *, address: str
) -> ServiceDescription:
    """The stored form (``for_storage``) with the keys the connection's own
    ``address`` carries put back: a key typed into the address of a browser
    delivered connection, which the user chose to keep in the address.

    For each parameter ``key_params_in(address)`` names, every URL field on
    the address's host (``service_host`` on both sides) loses it in any
    spelling and gets it back as the address writes it, appended to its
    query, placeholders kept. Nothing else changes. A sign-in key is never
    in the stored address and comes back per request through ``apply_auth``.
    An OGC services entry's parts get the same keys back (``_per_part``).
    """
    if description.parts:
        return _per_part(description, lambda one: from_storage(one, address=address))
    names = key_params_in(address)
    if not names:
        return description
    query = address.partition("#")[0].partition("?")[2]
    segments = [segment for segment in query.split("&") if key_param_of(segment)]
    host = service_host(address)

    def put_back(url: str) -> str:
        if service_host(url) != host:
            return url
        for name in names:
            url = strip_query_param(url, name)
        for segment in segments:
            url = append_query_segment(url, segment)
        return url

    return _map_urls(description, put_back)
