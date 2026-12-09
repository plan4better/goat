"""Which part of a service a layer shows (its resource), per kind.

Pydantic and the standard library only, so core can validate a layer's
resource on the slim image. A resource names layers and options, never an
address: the address belongs to the connection. Unknown fields are refused,
so a resource cannot carry one in.

``resource_from_legacy`` reads the same from what today's layers store (the
tile template in ``layer.url`` and ``other_properties``), for the backfill and
for clients that still send that form; ``styles_from_legacy`` reads the styles
a one-layer service offers from there, and ``SERVICE_KEYS`` names the keys
that leave ``other_properties`` once a layer is drawn from a connection.

The rules core's layer placement and the project import share live here too,
so they cannot drift apart: ``is_plain`` (no control character in any nested
string), ``names_one_service_layer``, ``without_service_keys``,
``web_legend_url`` and ``legacy_legend_urls``, ``valid_connection_config``
and ``legacy_connection_name``.
"""

import json
import re
from collections.abc import Iterator, Mapping
from typing import Any, Self, cast
from urllib.parse import parse_qsl, urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Resource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WmsResource(_Resource):
    layers: list[str] = Field(min_length=1)
    # One per layer, "" for the server's default; a GetMap names one style per
    # layer. Empty when none was chosen; any other length is refused.
    styles: list[str] = []
    format: str | None = None
    version: str | None = None
    crs: str | None = None

    @model_validator(mode="after")
    def _one_style_per_layer(self) -> Self:
        if self.styles and len(self.styles) != len(self.layers):
            raise ValueError("styles names one style per layer, or none")
        return self


class WmtsResource(_Resource):
    layer: str
    tile_matrix_set: str | None = None
    style: str | None = None
    format: str | None = None


class WfsResource(_Resource):
    type_name: str
    srs: str | None = None


class OgcApiTilesResource(_Resource):
    """One source layer of an OGC API vector tileset: the collection (None
    for tiles of the whole dataset), the tile matrix set and the layer's id
    in the tiles."""

    collection: str | None
    tileset: str
    source_layer: str


class VectorTileResource(_Resource):
    """One source layer of a vector tileset (TileJSON, PMTiles or a tile
    template): the layer's id in the tiles."""

    source_layer: str


class EmptyResource(_Resource):
    """A direct address (an XYZ or WMTS REST template, a COG): the address is
    the layer."""


LayerResource = (
    WmsResource
    | WmtsResource
    | WfsResource
    | OgcApiTilesResource
    | VectorTileResource
    | EmptyResource
)

RESOURCE_MODELS: dict[str, type[BaseModel]] = {
    "wms": WmsResource,
    "wmts": WmtsResource,
    "wfs": WfsResource,
    "xyz": EmptyResource,
    "cog": EmptyResource,
    "ogcapi_tiles": OgcApiTilesResource,
    "vector_tiles": VectorTileResource,
}


def _model_for(kind: str) -> type[BaseModel]:
    try:
        return RESOURCE_MODELS[kind]
    except KeyError:
        raise ValueError(f"unknown connection kind: {kind!r}") from None


def parse_resource(kind: str, data: Mapping[str, Any]) -> LayerResource:
    """The resource of a layer of this kind; ``ValueError`` for an unknown kind,
    a field the model does not have or a missing one. An empty WMTS resource is
    a direct REST template."""
    model = EmptyResource if kind == "wmts" and not data else _model_for(kind)
    return cast(LayerResource, model.model_validate(data))


def _query(url: str | None) -> dict[str, str]:
    """The query parameters by upper-cased name. The last occurrence wins:
    today's templates put the server's own query in front of the request
    parameters, so a parameter the user typed into the address comes first."""
    if not url:
        return {}
    pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    return {name.upper(): value for name, value in pairs}


def _value(params: Mapping[str, str], name: str) -> str | None:
    """A parameter's value; a placeholder still in braces is no value."""
    value = params.get(name)
    if value is None or (value.startswith("{") and value.endswith("}")):
        return None
    return value


def _layers_of(other_properties: Mapping[str, Any] | None) -> list[str]:
    """``other_properties.layers`` as a list of names: a list of strings or a
    comma-separated string; any other shape names no layer."""
    value = (other_properties or {}).get("layers")
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        return []
    return [name for name in value if isinstance(name, str) and name]


def _legacy_wms(
    url: str | None, other_properties: Mapping[str, Any] | None
) -> WmsResource:
    params = _query(url)
    names = params.get("LAYERS", "").split(",")
    if not any(names):
        names = _layers_of(other_properties)
    styles: list[str] = []
    if "STYLES" in params:
        # One per layer: a bare STYLES= is the default style of every layer.
        styles = params["STYLES"].split(",")[: len(names)]
        styles += [""] * (len(names) - len(styles))
    # An empty name (a,,b) goes together with the style at its position, so no
    # style moves onto another layer.
    kept = [index for index, name in enumerate(names) if name]
    return WmsResource(
        layers=[names[index] for index in kept],
        styles=[styles[index] for index in kept] if styles else [],
        format=_value(params, "FORMAT") or None,
        version=_value(params, "VERSION") or None,
        crs=_value(params, "CRS") or _value(params, "SRS") or None,
    )


#: A WMTS url whose path holds one of these is a direct tile template.
_TILE_TEMPLATES = ("{z}/{x}/{y}", "{z}/{x}/{-y}")


def _direct_tiles(url: str | None) -> bool:
    """Whether the url's path (not a KVP query) is a z/x/y tile template."""
    return bool(url) and any(
        template in str(url).split("?", 1)[0] for template in _TILE_TEMPLATES
    )


def _legacy_wmts(
    url: str | None, other_properties: Mapping[str, Any] | None
) -> LayerResource:
    layers = _layers_of(other_properties)
    if not layers or _direct_tiles(url):
        return EmptyResource()
    params = _query(url)
    # An empty STYLE= is a real choice (GeoWebCache names its style ""); an
    # empty tile matrix set or format names nothing.
    return WmtsResource(
        layer=layers[0],
        tile_matrix_set=_value(params, "TILEMATRIXSET") or None,
        style=_value(params, "STYLE"),
        format=_value(params, "FORMAT") or None,
    )


def _legacy_wfs(other_properties: Mapping[str, Any] | None) -> WfsResource:
    layers = _layers_of(other_properties)
    if not layers:
        raise ValueError("a WFS layer names no feature type")
    return WfsResource(type_name=layers[0], srs=(other_properties or {}).get("srs"))


def resource_from_legacy(
    kind: str, url: str | None, other_properties: Mapping[str, Any] | None
) -> LayerResource:
    """The resource today's layer fields describe.

    WMS: the GetMap template's ``LAYERS``, ``STYLES``, ``FORMAT``, ``VERSION``
    and ``CRS`` (or ``SRS``), the layers falling back to
    ``other_properties.layers`` (a list or a comma-separated string). WMTS:
    ``other_properties.layers[0]``, with the tile matrix set, style and format
    of a KVP template; a template without layers, or one whose path holds a
    ``{z}/{x}/{y}`` or ``{z}/{x}/{-y}`` tile template (whatever the layers),
    is a direct address with an empty resource. A REST template in WMTS
    order (``{z}/{y}/{x}``) keeps its layer.
    WFS: ``other_properties.layers[0]`` and ``srs``. An empty value is None, except a WMTS STYLE.
    ``ValueError`` for an unknown kind or a WMS or WFS layer that names none.
    """
    _model_for(kind)
    if kind == "wms":
        return _legacy_wms(url, other_properties)
    if kind == "wmts":
        return _legacy_wmts(url, other_properties)
    if kind == "wfs":
        return _legacy_wfs(other_properties)
    return EmptyResource()


#: The keys of ``other_properties`` that describe a layer's service. None of
#: them stays in a connection layer's ``other_properties``: the connection
#: and its ``connection_layer`` row hold that. ``service_styles`` is where
#: today's web keeps the styles a one-layer service offers; ``tile_size`` is a
#: rendering hint, not connection data, and stays.
SERVICE_KEYS: tuple[str, ...] = (
    "url",
    "layers",
    "srs",
    "width",
    "height",
    "legend_urls",
    "service_styles",
)

#: The bounds of the styles a connection layer keeps: a style's name and
#: title, its legend URL, and how many styles.
STYLE_TEXT_MAX = 255
STYLE_LEGEND_URL_MAX = 4096
OFFERED_STYLES_MAX = 50


def _text(value: object, limit: int) -> str | None:
    """A string within ``limit`` characters, else None."""
    return value if isinstance(value, str) and len(value) <= limit else None


def styles_from_legacy(
    other_properties: Mapping[str, Any] | None,
) -> list[dict[str, Any]] | None:
    """The styles a service offers, from ``other_properties.service_styles``
    (``{name, title, legendUrl}``, as today's web stores them), in the shape
    a connection layer keeps them (``{name, title, legend_url}``), in the
    service's order.

    None without the key. An entry that is not an object, has no name that is
    a non-empty string, or breaks a bound (a name or title over
    ``STYLE_TEXT_MAX`` characters, a legend URL over ``STYLE_LEGEND_URL_MAX``)
    is skipped; a title or legend URL that is not a string is None. At most the
    first ``OFFERED_STYLES_MAX`` styles are kept. None when no style is left.
    """
    entries = (other_properties or {}).get("service_styles")
    if not isinstance(entries, list):
        return None
    styles: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        name, title, legend_url = (
            entry.get("name"),
            entry.get("title"),
            entry.get("legendUrl"),
        )
        if not isinstance(name, str) or not name or len(name) > STYLE_TEXT_MAX:
            continue
        if isinstance(title, str) and len(title) > STYLE_TEXT_MAX:
            continue
        if isinstance(legend_url, str) and len(legend_url) > STYLE_LEGEND_URL_MAX:
            continue
        styles.append(
            {
                "name": name,
                "title": _text(title, STYLE_TEXT_MAX),
                "legend_url": _text(legend_url, STYLE_LEGEND_URL_MAX),
            }
        )
    return styles[:OFFERED_STYLES_MAX] or None


# --- rules core's layer placement and the project import share ---------------

#: A connection's name, at most.
CONNECTION_NAME_MAX = 255
#: The JSON of a connection's `config`, at most (core's `CONFIG_MAX_BYTES`).
CONFIG_MAX_BYTES = 4096
#: Legend URLs a connection layer keeps, at most (core's `LEGEND_URLS_MAX`).
LEGEND_URLS_MAX = 50
#: An HTTP token (RFC 7230 tchar): the name an API key travels under, as a
#: query parameter or a header (core's `HTTP_TOKEN_PATTERN`).
HTTP_TOKEN_PATTERN = r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$"

# C0 control characters and DEL. Postgres refuses NUL in text and jsonb, and
# the error it raises quotes the statement's values.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_HTTP_TOKEN = re.compile(HTTP_TOKEN_PATTERN)
#: What core's `ConnectionConfig` fills in before it measures the settings.
_CONFIG_DEFAULTS: dict[str, Any] = {
    "version": None,
    "title": None,
    "api_key_in": "query",
    "api_key_name": "apikey",
    "layer_count": None,
}


def _strings(value: Any) -> Iterator[str]:
    """Every string in a JSON-like value, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def is_plain(*values: Any) -> bool:
    """Whether no string in the values, keys included, at any depth, holds a
    C0 control character or DEL."""
    return not any(
        _CONTROL_CHARACTERS.search(text) for value in values for text in _strings(value)
    )


def names_one_service_layer(resource: BaseModel) -> bool:
    """Whether the resource names exactly one service layer: a WMS resource
    with one layer, or a WMTS resource. Only then does a connection layer
    keep the styles the service offers."""
    return isinstance(resource, WmtsResource) or (
        isinstance(resource, WmsResource) and len(resource.layers) == 1
    )


def without_service_keys(
    other_properties: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """``other_properties`` without ``SERVICE_KEYS``, as a new dict; None
    stays None (a layer without properties keeps none)."""
    if other_properties is None:
        return None
    return {k: v for k, v in other_properties.items() if k not in SERVICE_KEYS}


def web_legend_url(value: Any) -> str | None:
    """The value when it is a legend URL a browser may load: an http or
    https address with a host (and a numeric port, if any), no control
    character, at most ``STYLE_LEGEND_URL_MAX`` characters; else None.
    Core's ``check_legend_url`` applies the same rule to typed URLs."""
    if (
        not isinstance(value, str)
        or len(value) > STYLE_LEGEND_URL_MAX
        or _CONTROL_CHARACTERS.search(value)
    ):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        parts.port  # noqa: B018 - raises for a port that is not a number
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    return value


def legacy_legend_urls(
    other_properties: Mapping[str, Any] | None,
) -> list[str] | None:
    """``other_properties.legend_urls`` as a connection layer keeps them: the
    entries ``web_legend_url`` accepts, at most ``LEGEND_URLS_MAX``. None
    when the key holds no list."""
    value = (other_properties or {}).get("legend_urls")
    if not isinstance(value, list):
        return None
    return [url for url in value if web_legend_url(url)][:LEGEND_URLS_MAX]


def valid_connection_config(config: Any) -> bool:
    """Whether ``config`` is settings core's ``ConnectionConfig`` stores as
    they are: an object; ``api_key_in`` "query" or "header" and
    ``api_key_name`` an HTTP token of 1 to 64 characters, where present;
    ``version`` and ``title`` text and ``layer_count`` a whole number, where
    present and not null; no control character in any string; at most
    ``CONFIG_MAX_BYTES`` of JSON, counted as core counts it (with the
    defaults it fills in). Other keys are kept, as core keeps them."""
    if not isinstance(config, Mapping) or not is_plain(config):
        return False
    if "api_key_in" in config and config["api_key_in"] not in ("query", "header"):
        return False
    name = config.get("api_key_name", "apikey")
    if not isinstance(name, str) or not _HTTP_TOKEN.match(name):
        return False
    for key in ("version", "title"):
        if config.get(key) is not None and not isinstance(config[key], str):
            return False
    count = config.get("layer_count")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool)):
        return False
    stored = {**_CONFIG_DEFAULTS, **config}
    try:
        size = len(json.dumps(stored, ensure_ascii=False).encode())
    except (TypeError, ValueError):
        return False
    return size <= CONFIG_MAX_BYTES


def legacy_connection_name(host: str, kind: str) -> str:
    """The name of a connection made for an old client's layer, an
    archive's layer or the backfill: "<host> (<KIND>)", the host shortened so
    the name keeps to ``CONNECTION_NAME_MAX`` characters."""
    suffix = f" ({kind.upper()})"
    return host[: CONNECTION_NAME_MAX - len(suffix)] + suffix
