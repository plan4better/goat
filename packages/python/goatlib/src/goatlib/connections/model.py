"""What a service offers, as every adapter describes it.

Pydantic only, so core can import it on the slim image. Every field an adapter
fills is declared here with its default; a kind that does not use a field
leaves the default. The JSON form is ``model_dump(mode="json")``: tuples
become lists and come back as tuples on ``model_validate``.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

Kind = Literal[
    "wms", "wmts", "wfs", "xyz", "cog", "ogc", "ogcapi_tiles", "vector_tiles"
]
# The services an OGC services entry (kind ``ogc``) finds on one server.
OfferKind = Literal["wms", "wmts", "wfs", "ogcapi_tiles"]
# The ``status_detail`` of a service its entry's server no longer offers
# (status ``failed``, its layers ``no_longer_offered``). Only an apply on the
# entry (core) sets or clears it: no status writer (core's browser reports,
# the gateway, the refresh engine) changes a row that holds it. The web shows
# it as written.
NO_LONGER_OFFERED_BY_THE_SERVER = "No longer offered by the server"
GeometryType = Literal["point", "line", "polygon"]
Delivery = Literal["browser", "server"]
# How one upstream request ended, for the gateway's metrics and the fetcher.
Outcome = Literal["ok", "upstream_error", "refused", "timeout"]
FailureReason = Literal[
    "invalid",
    "unreachable",
    "refused_sign_in",
    "unrecognised",
    "empty",
    "document_refused",
    "refused_address",
]
# The longest service error text a refusal carries.
DETAIL_MAX_CHARS = 300


class ServiceRefused(Exception):  # noqa: N818
    """The service cannot be described: an address that is no service, an
    answer that is no capabilities document, a document without layers.

    ``detail`` is the service's own error text, already redacted by whoever
    raises it and cut to ``DETAIL_MAX_CHARS``; None when there is none.
    """

    def __init__(
        self,
        reason: FailureReason,
        *,
        upstream_status: int | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason: FailureReason = reason
        self.upstream_status = upstream_status
        self.detail = detail


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class Refusal(_Frozen):
    """Why a layer the service lists cannot be drawn by GOAT."""

    reason: Literal["projection", "no_tiles", "format", "grid", "other_host"]
    crs: list[str] = []


class LayerStyle(_Frozen):
    name: str
    title: str | None = None
    legend_url: str | None = None
    is_default: bool = False


class TileGrid(_Frozen):
    """The tile matrix set a WMTS layer is drawn on, and the prefix its
    matrix identifiers carry before the zoom level."""

    tile_matrix_set: str
    prefix: str = ""


class MapRequest(_Frozen):
    """What the map loads for a layer: one tile template and its legends. For
    the gateway a subdomain placeholder is already filled with one subdomain
    (``address.one_subdomain``); an XYZ template for the browser keeps it.

    ``tile_size`` is the width and height in pixels of the images a WMS
    template asks for, the size the map must draw each tile at: the template
    and the map's source take it from here, so they cannot differ. None for
    every other kind, whose service decides its tile size."""

    template: str
    legend_urls: list[str] = []
    tile_size: int | None = None


class ServiceLayer(_Frozen):
    name: str
    title: str
    abstract: str | None = None
    # WGS84 west, south, east, north.
    bbox: tuple[float, float, float, float] | None = None
    # Normalised as EPSG:<code>.
    crs: list[str] = []
    styles: list[LayerStyle] = []
    formats: list[str] = []
    group_id: str = "root"
    group_title: str | None = None
    tile_matrix_sets: list[str] = []
    grid: TileGrid | None = None
    # WMTS: every linked set the map draws as z/x/y, in link order; ``grid``
    # is the first of them.
    grids: list[TileGrid] = []
    # WMTS: the ResourceURL template the tiles are built from.
    resource_template: str | None = None
    # WFS: the default CRS as the service names it.
    default_crs: str | None = None
    # WFS: prefix and URI of a prefixed type name.
    namespace: tuple[str, str] | None = None
    refusal: Refusal | None = None
    # Filled only in the form a browser receives.
    browser: MapRequest | None = None
    # Vector tiles: the geometry type of a source layer, None when unknown.
    geometry_type: GeometryType | None = None
    # Vector tiles: field name to type as the service names it, and whether
    # the service names them at all (a bare template does not).
    fields: dict[str, str] = {}
    fields_known: bool = True
    minzoom: int | None = None
    maxzoom: int | None = None
    # OGC API Tiles: the tile matrix set of the tileset the layer is drawn
    # from (``WebMercatorQuad``).
    tileset: str | None = None


class AlsoWfs(_Frozen):
    """A WMS whose address also answers as a WFS."""

    version: str | None = None
    count: int


class OgcOffer(_Frozen):
    """One service an OGC services entry found on the server: its address and
    version, and how many layers it lists (refused ones included)."""

    kind: OfferKind
    url: str
    version: str | None
    count: int
    # The Features offer: the protocol its feature types are read with; WFS
    # until OGC API Features copies exist.
    protocol: Literal["wfs", "ogcapi_features"] | None = None


class ServiceDescription(_Frozen):
    kind: Kind
    # The address the documents were read from, or the direct address.
    address: str
    title: str
    multiple: bool
    mode: Literal["live", "copy"]
    direct: bool
    version: str | None = None
    provider: str | None = None
    layers: list[ServiceLayer] = []
    # The address map or feature requests are built on: WMS GetMap, and WFS
    # GetFeature for capabilities read from a static file.
    get_map_base: str | None = None
    # WMTS: the address KVP GetTile requests are built on.
    tile_kvp_base: str | None = None
    # WMS 1.3.0: the widest and highest map image the service draws
    # (``Service/MaxWidth``, ``Service/MaxHeight``); None when it names none.
    max_width: int | None = None
    max_height: int | None = None
    # WFS: the GetFeature output formats, and the first one naming JSON.
    output_formats: list[str] = []
    json_format: str | None = None
    also_wfs: AlsoWfs | None = None
    # WFS: ImplementsResultPaging, and CountDefault or DefaultMaxFeatures.
    paging: bool = False
    count_default: int | None = None
    # The layers a pasted GetMap address names that the service offers, in
    # that order.
    preselect: list[str] = []
    # An OGC services entry: the services found, in the order WMS, WMTS,
    # WFS, OGC API Tiles, and the description of each by offer kind. The
    # entry itself lists no layers.
    offers: list[OgcOffer] = []
    parts: dict[str, "ServiceDescription"] = {}
    # Vector tiles: the tile encoding, the template every layer shares (None
    # for PMTiles and for OGC API Tiles, whose layers carry their own), the
    # zoom levels and the attribution.
    tile_format: Literal["mvt", "pmtiles"] | None = None
    tile_template: str | None = None
    minzoom: int | None = None
    maxzoom: int | None = None
    attribution: str | None = None

    def layer(self, name: str) -> ServiceLayer | None:
        """The layer with this name, or None when the service lists none."""
        return next((layer for layer in self.layers if layer.name == name), None)


class FetchedDocument(_Frozen):
    """A document an adapter asked for, as the fetcher or the browser got it:
    a status and body, or how the request failed."""

    url: str
    status: int | None = None
    body: bytes | None = None
    failure: Literal["network", "timeout", "refused"] | None = None
