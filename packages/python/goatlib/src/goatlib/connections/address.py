"""Addresses of saved connections: normalising, key parameters and hosts.

Standard library only, because core imports it on the slim image. The
normalised form is what "the same connection" means for the duplicate notice,
the backfill grouping and the project import: two addresses a user would call
the same service must compare equal, so request parameters that only describe
one particular map or tile request (``SERVICE``, ``LAYERS``, ``BBOX``) do not
count for the OGC kinds, while everything else the user typed (a MapServer
``map=`` path, a vendor parameter) does.

Query strings are never re-encoded. Parameters are matched by their decoded
name, and the ones that stay are passed on exactly as typed (``%20`` stays
``%20``, ``+`` stays ``+``, ``{z}`` and ``map=/maps/a.map`` stay readable).

A tile template's subdomain placeholder (``{s}``, ``{switch:a,b}``) stays in
the normalised address as typed: it is read with the placeholder filled
(``one_subdomain``), so a list in the host is not taken for a port, but the
browser spreads its tiles over every subdomain the address names, so two
templates that name other subdomains (``{s}`` and ``a``, ``{switch:a,b}`` and
``{switch:b,a}``) are not the same connection.

``normalize_address`` raises ``ValueError`` for an address ``urllib`` cannot
parse (an unclosed IPv6 bracket, a port that is not a number), with a message
that repeats neither the address nor ``urllib``'s words. The other
functions work on the text and do not raise; ``host_of`` gives ``None`` when
there is no usable host, because it feeds comparisons and no host never equals
a host.
"""

import re
from urllib.parse import SplitResult, unquote_plus, urlsplit, urlunsplit

# Query parameters that can carry a credential (GeoLibre's registry, including
# Azure SAS, S3 and GCS signed links). Compared case-insensitively with "-" and
# "_" ignored, so "X-Amz-Signature" is "x_amz_signature". Redaction and
# stripping on the server use all of them; the web's hint uses a shorter list.
KEY_PARAM_NAMES: tuple[str, ...] = (
    "key",
    "apikey",
    "api_key",
    "token",
    "access_token",
    "authkey",
    "auth",
    "subscription_key",
    "signature",
    "sig",
    "se",
    "sp",
    "sv",
    "sr",
    "st",
    "skoid",
    "x_amz_signature",
    "x_amz_credential",
    "x_amz_security_token",
    "x_goog_signature",
    "x_goog_credential",
)

# Parameters of one particular OGC request, dropped when normalising a WMS,
# WMTS or WFS address. Lower case, compared with the lower-cased name only.
OGC_REQUEST_PARAMS: frozenset[str] = frozenset(
    {
        "service",
        "request",
        "version",
        "acceptversions",
        "layers",
        "layer",
        "styles",
        "style",
        "bbox",
        "width",
        "height",
        "format",
        "crs",
        "srs",
        "transparent",
        "bgcolor",
        "exceptions",
        "tilematrixset",
        "tilematrix",
        "tilerow",
        "tilecol",
        "typename",
        "typenames",
        "outputformat",
        "sld",
        "sld_body",
        "time",
        "elevation",
        "dpi",
        "map_resolution",
        "format_options",
        "i",
        "j",
        "x",
        "y",
        "info_format",
        "query_layers",
        "feature_count",
        "count",
        "maxfeatures",
        "startindex",
        "resulttype",
        "srsname",
        "propertyname",
        "featureid",
        "resourceid",
        "sortby",
        "filter",
        "cql_filter",
    }
)

# An OGC services entry (``ogc``) is typed as one of its services' addresses.
_OGC_KINDS = frozenset({"wms", "wmts", "wfs", "ogc"})
# Kinds that may be typed as an OGC API address, whose ``f`` (the answer's
# format) names no other service.
_OGC_API_KINDS = frozenset({"ogc", "ogcapi_tiles"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _fold(name: str) -> str:
    """The key a parameter name is compared by: no case, no "-" or "_"."""
    return name.lower().replace("-", "").replace("_", "")


# "apikey" and "api_key" are one name once folded; the first one listed wins.
_KEY_PARAMS_BY_FOLD: dict[str, str] = {}
for _name in KEY_PARAM_NAMES:
    _KEY_PARAMS_BY_FOLD.setdefault(_fold(_name), _name)


def _name_of(segment: str) -> str:
    """The decoded name of a raw query segment (``a%20b=1`` gives ``a b``)."""
    return unquote_plus(segment.partition("=")[0])


def _split_query(url: str) -> tuple[str, list[str], str]:
    """The text before the query, its raw ``&`` segments, the fragment (``#`` first)."""
    rest, hash_sign, fragment = url.partition("#")
    base, _, query = rest.partition("?")
    return base, query.split("&") if query else [], hash_sign + fragment


def _canonical_netloc(split: SplitResult) -> str:
    """User info as typed, host in lower case, port unless it is the default.

    The host and port are read with a subdomain placeholder filled
    (``one_subdomain``); the placeholder itself stays, the host in lower
    case."""
    netloc = split.netloc
    filled = urlsplit(f"{split.scheme}://{one_subdomain(netloc)}")
    host = filled.hostname
    port = filled.port
    if host is None:
        return netloc
    userinfo, at, hostport = netloc.rpartition("@")
    if one_subdomain(hostport) == hostport:
        if ":" in host:  # IPv6 literal, the brackets are not part of the hostname
            host = f"[{host}]"
    else:
        # The port's colon is the last one: a placeholder comes before it.
        if port is not None or hostport.endswith(":"):
            hostport = hostport.rpartition(":")[0]
        # Host names ignore case, so a subdomain list is lowered too; any
        # other placeholder keeps its case (`{S}` is not `{s}`).
        host = "".join(
            part
            if part.startswith("{") and not _SUBDOMAIN_LIST.fullmatch(part)
            else part.lower()
            for part in _PLACEHOLDER.split(hostport)
        )
    if port is not None and port != _DEFAULT_PORTS.get(split.scheme):
        host = f"{host}:{port}"
    return f"{userinfo}{at}{host}"


def normalize_address(kind: str, url: str) -> str:
    """The address two users would agree is the same service.

    Scheme and host in lower case, the default port dropped, the fragment
    dropped. For ``wms``, ``wmts``, ``wfs`` and ``ogc`` the OGC request
    parameters are removed (matched by lower-cased name) and the others kept
    as typed, in order; empty segments (``a=1&&b=2``) go. ``ogc`` and
    ``ogcapi_tiles`` also lose ``f``. For any other kind (``xyz``, ``cog``)
    path and query are left as they are. A subdomain placeholder in the
    host stays as typed (see the module docstring). Raises ``ValueError``
    for an address ``urllib`` cannot parse, never naming the address.
    """
    try:
        return _normalized(kind, url)
    except ValueError:
        raise ValueError("The address cannot be read") from None


def _normalized(kind: str, url: str) -> str:
    split = urlsplit(url.strip())
    query = split.query
    dropped = OGC_REQUEST_PARAMS if kind in _OGC_KINDS else frozenset()
    if kind in _OGC_API_KINDS:
        dropped = dropped | {"f"}
    if dropped:
        query = "&".join(
            segment
            for segment in query.split("&")
            if segment and _name_of(segment).lower() not in dropped
        )
    return urlunsplit((split.scheme, _canonical_netloc(split), split.path, query, ""))


def strip_query_param(url: str, name: str) -> str:
    """The URL without any occurrence of the query parameter ``name``.

    The name is matched the way ``key_params_in`` matches: case-insensitive,
    ``-`` and ``_`` ignored, so ``x_amz_signature`` strips ``X-Amz-Signature``.
    Everything else stays exactly as typed, and a URL that does not carry the
    parameter comes back unchanged.
    """
    base, segments, fragment = _split_query(url)
    wanted = _fold(name)
    kept = [segment for segment in segments if _fold(_name_of(segment)) != wanted]
    if len(kept) == len(segments):
        return url
    query = "&".join(kept)
    return f"{base}?{query}{fragment}" if query else f"{base}{fragment}"


def key_param_of(segment: str) -> str | None:
    """The ``KEY_PARAM_NAMES`` entry a raw query segment's name stands for, or None.

    The name is decoded, then compared case-insensitively with ``-`` and ``_``
    ignored: ``X-Amz-Signature=...`` gives ``x_amz_signature`` and
    ``api%5Fkey=...`` gives ``apikey``. The one matcher behind ``key_params_in``
    and ``goatlib.utils.credentials.redact_credentials``.
    """
    return _KEY_PARAMS_BY_FOLD.get(_fold(_name_of(segment)))


def key_params_in(url: str) -> list[str]:
    """The ``KEY_PARAM_NAMES`` present in the query, each once, in URL order.

    The registry's spelling is returned, not the URL's, and names that fold to
    the same key (``api_key`` and ``apikey``) are reported once.
    """
    found: list[str] = []
    for segment in _split_query(url)[1]:
        key = key_param_of(segment)
        if key is not None and key not in found:
            found.append(key)
    return found


# A tile template's own list of subdomains, as host labels: `{switch:a,b,c}`
# (JOSM's form; core's `TILE_SUBDOMAIN_LIST`, the web's `SUBDOMAIN_LIST`).
_SUBDOMAIN_LIST = re.compile(r"\{switch:([A-Za-z0-9-]+)(?:,[A-Za-z0-9-]+)*\}")

# Any placeholder in braces, kept by the split.
_PLACEHOLDER = re.compile(r"(\{[^{}]*\})")


def one_subdomain(address: str) -> str:
    """The address with its subdomain placeholder filled with the one
    subdomain a single template is requested from: ``{s}`` with ``a``, a
    ``{switch:...}`` list with its first entry. The browser spreads its tiles
    over all of them; whoever requests one template (the gateway, a sign-in's
    host) uses this one, so its host compares and signs alike everywhere."""
    return _SUBDOMAIN_LIST.sub(lambda match: match[1], address).replace("{s}", "a")


def host_of(url: str) -> str | None:
    """The host in lower case, or None when the address has none."""
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None
