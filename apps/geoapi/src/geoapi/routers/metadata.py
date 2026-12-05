"""Metadata router for OGC API collection and conformance endpoints."""

import logging
from typing import Annotated, Any, cast
from uuid import UUID

import asyncpg
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from goatlib.connections.model import ServiceDescription
from goatlib.connections.resources import OgcApiTilesResource, VectorTileResource
from goatlib.utils.generated_fields import DEFAULT_SERIAL_START, is_generated_kind

from geoapi.config import settings
from geoapi.dependencies import LayerInfo, LayerInfoDep, get_layer_info
from geoapi.deps.authz import require_layer_read
from geoapi.ducklake_pool import ducklake_pool
from geoapi.http_cache import apply_cache_headers, build_query_etag, not_modified
from geoapi.models import (
    Collection,
    Conformance,
    Extent,
    LandingPage,
    Link,
    Queryables,
    SpatialExtent,
)
from geoapi.routers.features_write import layer_is_bundle_member
from geoapi.routers.tiles import get_layer_version
from geoapi.services.computed_columns import fetch_field_config
from geoapi.services.connection_store import LayerConnection, connection_store
from geoapi.services.layer_service import layer_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Metadata"])


def _kind_from_json_type(json_type: str, json_format: str | None = None) -> str:
    """Infer the field kind from the JSON-schema type/format for columns without explicit metadata."""
    if json_format == "date-time":
        return "datetime"
    if json_type in ("number", "integer"):
        return "number"
    if json_type == "boolean":
        return "boolean"
    return "string"


async def _load_field_config(layer_info: LayerInfo) -> dict[str, Any]:
    """Fetch the layer's field_config JSONB from PG.

    Returns an empty dict if no PG pool is initialised (dev/test path).
    Genuine connection errors propagate so the caller fails the request.
    """
    pool = layer_service._pool
    if not pool:
        return {}
    async with pool.acquire() as conn:
        return await fetch_field_config(
            cast("asyncpg.Connection[asyncpg.Record]", conn),
            UUID(layer_info.layer_id),
        )


def _apply_field_config_to_properties(
    properties: dict[str, dict[str, Any]],
    field_config: dict[str, Any],
    *,
    in_bundle: bool = False,
) -> None:
    """Augment each property entry with kind, is_computed, is_locked,
    is_protected, is_generated, allowed_values and display_config.

    Mutates *properties* in-place. Skips geometry entries (those that have
    a ``$ref`` key instead of a ``type`` key).

    ``in_bundle`` says the layer belongs to a bundle, which is the only case
    where a column can be protected — the server decides which, so an editor
    renders the answer rather than re-deriving the rule.
    """
    for name, prop in properties.items():
        if "$ref" in prop:
            # Geometry reference entry — no field-config augmentation needed.
            continue
        entry = field_config.get(name, {})
        json_type = prop.get("type", "string")
        json_format = prop.get("format")
        prop["kind"] = entry.get("kind") or _kind_from_json_type(json_type, json_format)
        prop["is_computed"] = entry.get("is_computed", False)
        # Maintained by whatever owns the layer — a bundle, typically — so no
        # editor may offer it. Separate from is_computed: a locked column's
        # value comes from somewhere the layer cannot express, so there is no
        # formula to show and nothing to recompute on demand.
        prop["is_locked"] = entry.get("is_locked", False)
        # The bundle brought this column, so it may be reformatted but not
        # dropped or renamed. Columns the user added carry `user_added` and are
        # theirs to remove; a layer outside a bundle protects nothing.
        prop["is_protected"] = in_bundle and not entry.get("user_added", False)
        # A fixed vocabulary for the column, if it has one: an editor offers
        # these rather than a free text box. `allow_other` says whether they are
        # the only accepted values or merely the suggested ones.
        # What a new feature gets when this column is left blank: the editor
        # seeds it so the user sees the value that will be stored, rather than
        # an empty box that fills itself in on save.
        if entry.get("default_value") is not None:
            prop["default_value"] = entry["default_value"]
        if entry.get("allowed_values"):
            prop["allowed_values"] = entry["allowed_values"]
            prop["allow_other"] = entry.get("allow_other", False)
        prop["display_config"] = entry.get("display_config", {})
        # Filled by the server on create and never changed afterwards, so an
        # editor shows it read-only — "assigned automatically" until saved.
        prop["is_generated"] = is_generated_kind(entry.get("kind"))
        if entry.get("kind") == "serial":
            prop["start"] = entry.get("start", DEFAULT_SERIAL_START)
        if entry.get("kind") == "formula":
            # The expression (for the editor) and the result kind (drives
            # value formatting and formatting options in the frontend).
            prop["formula"] = entry.get("formula")
            prop["output_kind"] = entry.get("output_kind", "string")


# OGC conformance classes
CONFORMANCE_CLASSES = [
    # Common
    "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/core",
    "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/landingPage",
    "http://www.opengis.net/spec/ogcapi-common-2/1.0/conf/collections",
    "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/json",
    "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/oas30",
    # Features
    "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/core",
    "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/geojson",
    "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/oas30",
    "http://www.opengis.net/spec/ogcapi-features-3/1.0/conf/filter",
    "http://www.opengis.net/spec/ogcapi-features-3/1.0/conf/features-filter",
    # Tiles
    "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/core",
    "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/mvt",
    "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/tileset",
    "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/tilesets-list",
]


@router.get(
    "/",
    summary="Landing page",
    response_model=LandingPage,
)
async def landing_page(request: Request) -> LandingPage:
    """OGC API landing page."""
    base_url = str(request.base_url).rstrip("/")

    return LandingPage(
        title=settings.APP_NAME,
        description="OGC Features and Tiles API for GOAT layers",
        links=[
            Link(
                href=base_url,
                rel="self",
                type="application/json",
                title="Landing page",
            ),
            Link(
                href=f"{base_url}/api",
                rel="service-desc",
                type="application/vnd.oai.openapi+json;version=3.0",
                title="OpenAPI definition",
            ),
            Link(
                href=f"{base_url}/api.html",
                rel="service-doc",
                type="text/html",
                title="API documentation",
            ),
            Link(
                href=f"{base_url}/conformance",
                rel="conformance",
                type="application/json",
                title="Conformance classes",
            ),
            Link(
                href=f"{base_url}/collections/{{collectionId}}",
                rel="data",
                type="application/json",
                title="Collection metadata (Template)",
                templated=True,
            ),
            Link(
                href=f"{base_url}/collections/{{collectionId}}/items",
                rel="data",
                type="application/geo+json",
                title="Collection items (Template)",
                templated=True,
            ),
            Link(
                href=f"{base_url}/collections/{{collectionId}}/tiles/{{tileMatrixSetId}}/{{z}}/{{x}}/{{y}}",
                rel="data",
                type="application/vnd.mapbox-vector-tile",
                title="Vector tiles (Template)",
                templated=True,
            ),
            Link(
                href=f"{base_url}/tileMatrixSets",
                rel="data",
                type="application/json",
                title="Tile matrix sets",
            ),
        ],
    )


@router.get(
    "/conformance",
    summary="Conformance classes",
    response_model=Conformance,
)
async def conformance() -> Conformance:
    """List supported OGC conformance classes."""
    return Conformance(conformsTo=CONFORMANCE_CLASSES)


@router.get(
    "/collections/{collectionId}",
    summary="Collection metadata",
    response_model=Collection,
    dependencies=[Depends(require_layer_read)],
)
async def get_collection(
    request: Request,
    response: Response,
    layer_info: LayerInfoDep,
    if_none_match: str | None = Header(default=None, alias="if-none-match"),
) -> Collection | Response:
    """Get metadata for a specific collection."""
    etag = build_query_etag(
        layer_info.layer_id,
        get_layer_version(layer_info.layer_id),
        ducklake_pool.pinned_snapshot_id,
        params={"kind": "collection"},
    )
    if cached := not_modified(if_none_match, etag):
        return cached

    metadata = await layer_service.get_layer_metadata(layer_info)
    if not metadata:
        raise HTTPException(status_code=404, detail="Collection not found")

    base_url = str(request.base_url).rstrip("/")
    collection_id = layer_info.layer_id

    links = [
        Link(
            href=f"{base_url}/collections/{collection_id}",
            rel="self",
            type="application/json",
        ),
        Link(
            href=f"{base_url}/collections/{collection_id}/items",
            rel="items",
            type="application/geo+json",
            title="Items",
        ),
        Link(
            href=f"{base_url}/collections/{collection_id}/queryables",
            rel="queryables",
            type="application/schema+json",
            title="Queryables",
        ),
    ]

    # Add tiles links if layer has geometry
    if metadata.has_geometry:
        links.extend(
            [
                Link(
                    href=f"{base_url}/collections/{collection_id}/tiles",
                    rel="tiles",
                    type="application/json",
                    title="Tiles",
                ),
                Link(
                    href=f"{base_url}/collections/{collection_id}/tiles/WebMercatorQuad/tilejson.json",
                    rel="describedby",
                    type="application/json",
                    title="TileJSON",
                ),
            ]
        )

    extent = None
    if metadata.bounds:
        extent = Extent(spatial=SpatialExtent(bbox=[metadata.bounds]))

    apply_cache_headers(response, etag)
    return Collection(
        id=collection_id,
        title=metadata.name,
        links=links,
        extent=extent,
    )


@router.get(
    "/collections/{collectionId}/queryables",
    summary="Collection queryables",
    response_model=Queryables,
    dependencies=[Depends(require_layer_read)],
)
async def get_queryables(
    request: Request,
    response: Response,
    collection_id: Annotated[str, Path(alias="collectionId")],
    temp: Annotated[
        bool, Query(description="Temp layer mode (skip DuckLake lookup)")
    ] = False,
    if_none_match: str | None = Header(default=None, alias="if-none-match"),
) -> Queryables | Response:
    """Get queryable properties for a collection. A layer drawn live from
    vector tiles (``mvt``) has no table: its fields are its source layer's
    (``_mvt_queryables``), answered before any DuckLake lookup."""
    if not temp:
        found = await _mvt_queryables(request, collection_id)
        if found is not None:
            return found
    layer_info = await get_layer_info(collection_id, temp)
    # field_config lives in PG, not DuckLake: editing it (kind, formula,
    # display_config) rotates neither the layer version nor the pinned
    # snapshot, so it must be part of the fingerprint itself — otherwise
    # a 304 would serve stale field metadata forever.
    field_config = await _load_field_config(layer_info)
    etag = build_query_etag(
        layer_info.layer_id,
        get_layer_version(layer_info.layer_id),
        ducklake_pool.pinned_snapshot_id,
        params={"kind": "queryables", "field_config": field_config},
    )
    if cached := not_modified(if_none_match, etag):
        return cached

    metadata = await layer_service.get_layer_metadata(layer_info)
    if not metadata:
        raise HTTPException(status_code=404, detail="Collection not found")

    base_url = str(request.base_url).rstrip("/")
    collection_id = layer_info.layer_id

    # Build properties from column info, excluding hidden fields
    properties: dict[str, dict[str, Any]] = {}
    for col in metadata.columns:
        col_name = col["name"]
        # Skip hidden fields (e.g., bbox columns)
        if col_name in settings.HIDDEN_FIELDS:
            continue
        if col_name == "geom":
            properties["geom"] = {"$ref": "https://geojson.org/schema/Geometry.json"}
        else:
            prop: dict[str, Any] = {
                "name": col_name,
                "type": col["json_type"],
            }
            if col.get("format"):
                prop["format"] = col["format"]
            properties[col_name] = prop

    # Augment each property with field-config metadata (kind, is_computed, display_config).
    _apply_field_config_to_properties(
        properties,
        field_config,
        in_bundle=await layer_is_bundle_member(layer_info.layer_id),
    )

    apply_cache_headers(response, etag)
    return Queryables(
        title=collection_id,
        properties=properties,
        id_=f"{base_url}/collections/{collection_id}/queryables",
    )


# A vector tile source layer's field types, as TileJSON, PMTiles metadata and
# OGC API Tiles name them (in any case), by the JSON schema type queryables
# give; anything else is read as text.
_VECTOR_FIELD_TYPES = {
    "number": "number",
    "float": "number",
    "double": "number",
    "real": "number",
    "integer": "integer",
    "int": "integer",
    "boolean": "boolean",
    "bool": "boolean",
}


def _source_layer(layer: LayerConnection) -> str | None:
    """The service layer name an ``mvt`` layer's resource draws; None for a
    layer drawn as images (a WMS, a WMTS, a tile template)."""
    resource = layer.resource
    if isinstance(resource, VectorTileResource):
        return resource.source_layer
    if isinstance(resource, OgcApiTilesResource):
        if resource.collection is None:
            return resource.source_layer
        return f"{resource.collection}/{resource.source_layer}"
    return None


async def _vector_description(layer: LayerConnection) -> ServiceDescription | None:
    """The stored description of the layer's connection; for a service of an
    OGC services entry never read on its own, that service's part of the
    entry's stored description."""
    connection = layer.connection
    stored = await connection_store.stored_description(connection.id)
    if stored is not None:
        return stored.description
    if connection.entry_id is None or connection.entry_id == connection.id:
        return None
    entry = await connection_store.stored_description(connection.entry_id)
    if entry is None:
        return None
    return entry.description.parts.get(connection.kind)


async def _mvt_queryables(request: Request, collection_id: str) -> Queryables | None:
    """The queryables of an ``mvt`` layer: one property per field of its
    source layer in the stored description, typed as the service names it
    (``_VECTOR_FIELD_TYPES``), with the layer's field configuration as any
    layer's. None for a layer that is no live vector tile layer, and when
    the connection store cannot be read (logged; the table lookup answers
    then). The store keeps every read, a layer without a connection
    included, for ``CACHE_TTL_SECONDS``, so a table layer's queryables cost
    at most one query a minute here. Read access was checked by the route
    (``require_layer_read``)."""
    try:
        layer = await connection_store.layer(collection_id)
    except Exception as error:  # noqa: BLE001 - the table lookup still answers
        logger.warning(
            "queryables.connection_layer_failed error=%s", type(error).__name__
        )
        return None
    if layer is None or layer.deleted or layer.connection.deleted:
        return None
    name = _source_layer(layer)
    if name is None:
        return None
    description = await _vector_description(layer)
    source = description.layer(name) if description is not None else None
    properties: dict[str, dict[str, Any]] = {
        field: {
            "name": field,
            "type": _VECTOR_FIELD_TYPES.get(kind.lower(), "string"),
        }
        for field, kind in (source.fields if source is not None else {}).items()
    }
    field_config = await _load_field_config(
        LayerInfo(layer_id=layer.layer_id, schema_name="", table_name="")
    )
    _apply_field_config_to_properties(properties, field_config)
    base_url = str(request.base_url).rstrip("/")
    return Queryables(
        title=layer.layer_id,
        properties=properties,
        id_=f"{base_url}/collections/{layer.layer_id}/queryables",
    )
