# Standard Libraries
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict
from uuid import UUID

# Third-party Libraries
from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    status,
)
from fastapi_pagination import Page
from fastapi_pagination import Params as PaginationParams
from goatlib.utils.layer_address import layer_shown
from pydantic import UUID4, BaseModel
from sqlalchemy import select, text
from sqlmodel import SQLModel

# Local application imports
from core.core import authz
from core.core.config import settings
from core.core.content import (
    read_content_by_id,
)
from core.core.layer_address import shortened_layers
from core.crud import crud_keep_updated
from core.crud.crud_connection import (
    LAYER_READ_FIELDS,
    VECTOR_TILE_KINDS,
    LayerLink,
    layer_links,
    layer_read_fields,
)
from core.crud.crud_connection import connection as crud_connection
from core.crud.crud_folder import folder as crud_folder
from core.crud.crud_layer import layer as crud_layer
from core.crud.crud_space import space as crud_space
from core.db.models._link_model import BundleLayerLink
from core.db.models.connection import Connection
from core.db.models.folder import Folder
from core.db.models.layer import (
    FeatureDataType,
    FeatureType,
    Layer,
    LayerType,
    RasterDataType,
)
from core.db.models.user import User
from core.db.session import AsyncSession, session_manager
from core.deps.auth import auth, auth_z
from core.endpoints.deps import get_db, get_user_id
from core.schemas.common import OrderEnum
from core.schemas.error import FolderNotFoundError, HTTPErrorHandler
from core.schemas.keep_updated import (
    ColumnsInUseRead,
    ReviewIn,
    ReviewResult,
    ScheduleIn,
    ScheduleOut,
)
from core.schemas.layer import (
    ILayerGet,
    ILayerRead,
    IRasterCreate,
    IRasterLayerRead,
    IVectorTileCreate,
)
from core.schemas.layer import (
    request_examples as layer_request_examples,
)
from core.services import geoapi
from core.services.connection_layers import (
    SERVICE_KEYS,
    PlacedSource,
    drawn_from_a_service,
    is_pmtiles,
    place_layer_source,
    place_legacy_source,
    without_service_keys,
    write_connection_layer,
)
from core.services.processes import execute_process
from core.services.style import insert_dataset_default

logger = logging.getLogger(__name__)

router = APIRouter()

#: The fields of `IRasterCreate` that go to the `connection_layer` row, not
#: to the layer.
_CONNECTION_FIELDS = {"connection_id", "resource", "legend_urls", "styles"}
#: The connection kinds a raster layer can be drawn from.
_RASTER_KINDS = frozenset(kind.value for kind in RasterDataType)
#: Keys of a `PUT /layer/{id}` body that belong to the layer's link, never
#: to the layer: dropped at the top level (no layer column has these names).
_BODY_LINK_KEYS = frozenset({*_CONNECTION_FIELDS, *LAYER_READ_FIELDS})
#: Keys named after a link, dropped from every layer's `other_properties`.
#: Through `LAYER_READ_FIELDS` this also reserves the Keep updated read
#: fields (`schedule`, `refresh_status`, ...): no layer data may use them.
_LINK_NAMED_KEYS = frozenset({"connection_id", "resource", *LAYER_READ_FIELDS})
#: Also dropped from a linked layer's `other_properties`: its connection
#: layer row holds them.
_LINKED_LAYER_KEYS = frozenset({*_LINK_NAMED_KEYS, *_CONNECTION_FIELDS, *SERVICE_KEYS})
SERVER_LAYER_URL = (
    "A layer shown through GOAT has no address of its own: leave out the url"
)
#: The 400 of a schedule for a layer that is no copy.
NOT_A_COPY = "Only copies can be kept updated"
#: `detail.code` of the 409 asking before a schedule replaces edits (P7).
EDITS_SINCE_REFRESH = "edits_since_refresh"
#: `detail.code` of the 409 of a review action for another review than the
#: copy holds: a run ended since the dialog opened.
REVIEW_CHANGED = "review_changed"
#: The most columns one columns-in-use request names.
MAX_COLUMNS = 100


async def _store_cog_extent(
    session: AsyncSession, layer_id: UUID, access_token: str, *, replace: bool = False
) -> str | None:
    """A COG layer's extent: its file's bounds, as geoapi reads them from the
    header (core has no raster reader). Returns the stored extent as WKT, or
    None; a failure is logged and leaves the layer without one, which the web
    then asks geoapi for. A new layer gets one only if it was created without
    one; a layer given another file (`replace`) gets the new file's, and
    without them loses the old file's."""
    try:
        bounds = await geoapi.raster_bounds(layer_id, access_token=access_token)
        if bounds is None:
            logger.info("Raster layer %s: its file has no bounds on earth", layer_id)
    except Exception as error:
        logger.warning("Raster layer %s: no bounds from its file: %s", layer_id, error)
        bounds = None
    if bounds is None and not replace:
        return None
    layer = f"{settings.SCHEMA}.layer"
    if bounds is None:
        statement = text(f"UPDATE {layer} SET extent = NULL WHERE id = :id")
        params: dict[str, Any] = {"id": layer_id}
    else:
        only_missing = "" if replace else " AND extent IS NULL"
        statement = text(
            f"UPDATE {layer} "
            "SET extent = ST_Multi(ST_MakeEnvelope(:w, :s, :e, :n, 4326)) "
            f"WHERE id = :id{only_missing} RETURNING ST_AsText(extent)"
        )
        west, south, east, north = bounds
        params = {"id": layer_id, "w": west, "s": south, "e": east, "n": north}
    try:
        result = await session.execute(statement, params)
        extent = None if bounds is None else result.scalar_one_or_none()
        await session.commit()
        return extent
    except Exception as error:
        await session.rollback()
        logger.warning(
            "Raster layer %s: its extent was not stored: %s", layer_id, error
        )
        return None


@dataclass(frozen=True)
class _Link:
    """Where a new layer's source goes: the connection its `connection_layer`
    row names, or, for a service of an OGC services entry made on first use
    (`service`: its kind and address), the entry."""

    #: The connection the row names; the entry when `service` is set.
    connection_id: UUID
    placed: PlacedSource
    #: The service to find or make (`connection_child`) and link instead.
    service: tuple[str, str] | None = None
    #: The connection the caller used (Recent): the entry for a service.
    used_id: UUID | None = None


async def _write_link(session: AsyncSession, layer_id: UUID, link: _Link) -> None:
    """The new layer's connection_layer row; for a service made on first use,
    the service and the row in one transaction (spec 7.2). The layer is
    already committed (the engine commits each statement), so if the row
    cannot be written the layer is deleted again rather than left without
    its source, and the answer is a neutral 500: the error's own text
    quotes the statement's values (an address, legend URLs)."""
    try:
        if link.service is None:
            await write_connection_layer(
                session,
                layer_id=layer_id,
                connection_id=link.connection_id,
                placed=link.placed,
            )
        else:
            kind, url = link.service
            async with session_manager.transaction() as conn:
                service_id = (
                    await conn.execute(
                        text(
                            f"SELECT {settings.SCHEMA}.connection_child("
                            ":entry, :kind, :url)"
                        ),
                        {"entry": link.connection_id, "kind": kind, "url": url},
                    )
                ).scalar_one()
                await write_connection_layer(
                    conn,
                    layer_id=layer_id,
                    connection_id=service_id,
                    placed=link.placed,
                )
    except Exception as error:
        logger.error(
            "Layer %s deleted again: its connection_layer row could not be "
            "written (%s)",
            layer_id,
            type(error).__name__,
        )
        await session.rollback()
        await session.execute(
            text(f"DELETE FROM {settings.SCHEMA}.layer WHERE id = :id"),
            {"id": layer_id},
        )
        await session.commit()
        raise HTTPException(
            status_code=500, detail="The layer could not be linked to its connection"
        ) from None


async def _layer_space(
    session: AsyncSession, folder_id: UUID | None, user_id: UUID
) -> UUID:
    """The space a new layer goes to: its folder's own, as a new project does
    (pinning it to the caller's personal space refused every team folder
    with a 404), else the caller's personal space. 404 for a folder that is
    gone or the caller cannot read, 403 for one they can read but not
    write. Call outside HTTPErrorHandler: it would turn these into a 500."""
    if folder_id is None:
        return (await crud_space.ensure_personal(session, user_id)).id
    folder = await session.get(Folder, folder_id)
    if folder is None or folder.deleted_at is not None or folder.space_id is None:
        raise HTTPException(status_code=404, detail="Folder not found")
    if not await authz.can(session, "folder", folder_id, user_id, "write"):
        # Readable but not writable: 403. Not even readable: as if absent.
        if await authz.can(session, "folder", folder_id, user_id, "read"):
            raise HTTPException(
                status_code=403, detail="Not allowed to write this folder"
            )
        raise HTTPException(status_code=404, detail="Folder not found")
    return folder.space_id


@dataclass(frozen=True)
class _Source:
    """The connection a new layer is drawn from, as placement sees it."""

    #: What `place_layer_source` places against: the connection, or the
    #: service to make (its kind and the offer's address), with the entry's
    #: delivery either way (it lives on the entry).
    target: Connection
    #: The connection the layer's row names, or the entry of a service made
    #: on first use.
    connection_id: UUID
    #: The service to make, (kind, address); None for an existing one.
    service: tuple[str, str] | None
    #: The entry the caller added a layer from (Recent).
    used_id: UUID


async def _drawn_from(
    session: AsyncSession,
    user_id: UUID,
    connection_id: UUID,
    offer: str | None,
    kinds: frozenset[str],
    wrong_kind: str,
) -> _Source:
    """The source of a new layer drawn from `connection_id` (read on it,
    else 404): a connection of one of `kinds` (a service of an OGC services
    entry included), or an OGC services entry and the service it `offer`s,
    made on first use. 400 for another kind, an entry without `offer`, an
    `offer` the entry's server does not offer, or an `offer` without an
    entry. Writes nothing."""
    connection = await crud_connection.get_readable(
        session, connection_id, user_id, "read"
    )
    if connection.kind == "ogc":
        if offer is None:
            raise HTTPException(
                status_code=400,
                detail="Name the service of the OGC services entry (offer)",
            )
        offers = (connection.config or {}).get("offers")
        offered = next(
            (
                item
                for item in (offers if isinstance(offers, list) else [])
                if isinstance(item, dict) and item.get("kind") == offer
            ),
            None,
        )
        if offered is None or not isinstance(offered.get("url"), str):
            raise HTTPException(
                status_code=400, detail="The server does not offer this service"
            )
        target = Connection(
            name=connection.name,
            kind=offer,
            url=offered["url"],
            delivery=connection.delivery,
        )
        return _Source(target, connection_id, (offer, offered["url"]), connection_id)
    if offer is not None:
        raise HTTPException(
            status_code=400,
            detail="Only an OGC services entry has services to choose from",
        )
    if connection.kind not in kinds:
        raise HTTPException(status_code=400, detail=wrong_kind)
    entry = await crud_connection.entry_of(session, connection_id)
    target = Connection(
        name=connection.name,
        kind=connection.kind,
        url=connection.url,
        delivery=entry.delivery,
    )
    assert entry.id is not None
    return _Source(target, connection_id, None, entry.id)


async def _drawn_through_goat(
    session: AsyncSession, layer_id: UUID, link: LayerLink
) -> bool:
    """Whether a linked raster layer is shown through GOAT (server delivery),
    so it has no address of its own: its connection says so, or, once the
    connection is gone, the layer has no address (a browser delivered layer
    always has one). A feature or table layer has no url to set."""
    row = (
        await session.execute(select(Layer.type, Layer.url).where(Layer.id == layer_id))
    ).one_or_none()
    if row is None or row.type != LayerType.raster:
        return False
    if link.summary is not None:
        return link.summary.delivery == "server"
    return row.url is None


@router.post(
    "/raster",
    summary="Create a new raster layer",
    response_model=IRasterLayerRead,
    status_code=201,
    description="Generate a new layer based on a URL for a raster service hosted externally.",
    dependencies=[Depends(auth_z)],
)
async def create_layer_raster(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    access_token: str = Depends(auth),
    layer_in: IRasterCreate = Body(
        ...,
        examples=[layer_request_examples["create"]],
        description="Layer to create",
    ),
) -> BaseModel:
    """Create a new raster layer from a service hosted externally."""

    space_id = await _layer_space(async_session, layer_in.folder_id, user_id)

    # Where the layer's source goes (connections spec D21, 11.3), settled
    # before the layer is written: every refusal happens here, outside
    # HTTPErrorHandler. The engine commits each statement on its own, so the
    # layer and its connection_layer row are two commits; whatever could fail
    # the second (a control character Postgres refuses) is refused here, and
    # `_write_link` deletes the layer again if the row still cannot be written.
    # `offer` names the service a link is made with: no layer column.
    values = layer_in.model_dump(exclude={*_CONNECTION_FIELDS, "offer"})
    data_type = layer_in.data_type.value if layer_in.data_type else None
    linked: _Link | None = None
    unlinked = False
    if layer_in.connection_id is not None:
        source = await _drawn_from(
            async_session,
            user_id,
            layer_in.connection_id,
            layer_in.offer,
            _RASTER_KINDS,
            "A raster layer is drawn from a WMS, WMTS, XYZ or COG connection",
        )
        try:
            placed = place_layer_source(
                source.target,
                data_type=data_type,
                url=layer_in.url,
                legend_urls=layer_in.legend_urls,
                resource=layer_in.resource or {},
                styles=[style.model_dump() for style in layer_in.styles or []],
            )
        except ValueError as error:
            # The messages are static: they never repeat the url or a key.
            raise HTTPException(status_code=400, detail=str(error)) from None
        linked = _Link(source.connection_id, placed, source.service, source.used_id)
    elif (
        data_type is not None
        and layer_in.url is not None
        and drawn_from_a_service(data_type, layer_in.url)
    ):
        # An old client: a connection found or created for its address.
        legacy = await place_legacy_source(
            async_session,
            user_id=user_id,
            space_id=space_id,
            folder_id=layer_in.folder_id,
            data_type=data_type,
            url=layer_in.url,
            other_properties=values.get("other_properties"),
        )
        linked = None if legacy is None else _Link(*legacy)
        unlinked = linked is None
    if linked is not None:
        values["url"] = linked.placed.url
        if values.get("other_properties") is not None:
            values["other_properties"] = without_service_keys(
                values["other_properties"]
            )

    with HTTPErrorHandler():
        layer = IRasterLayerRead(
            **(
                await crud_layer.create(
                    db=async_session,
                    obj_in=Layer(
                        **values, user_id=user_id, space_id=space_id
                    ).model_dump(),
                )
            ).model_dump()
        )
    # Outside HTTPErrorHandler: its 500 detail would quote the failed
    # statement's values.
    if linked is not None:
        await _write_link(async_session, layer.id, linked)
        links = await layer_links(async_session, [layer.id])
        layer = layer.model_copy(update=layer_read_fields(links.get(layer.id)))
    elif unlinked:
        # The layer id only: the address may carry a key.
        logger.warning(
            "Raster layer %s created without a connection: no service layer "
            "could be read from what was sent",
            layer.id,
        )

    with HTTPErrorHandler():
        if linked is not None and linked.used_id is not None:
            await crud_connection.touch_used(async_session, linked.used_id, user_id)
        # A map service's extent comes with the request (its capabilities); a
        # COG's from its file.
        if layer.data_type == RasterDataType.cog and layer.extent is None:
            extent = await _store_cog_extent(async_session, layer.id, access_token)
            if extent is not None:
                layer = layer.model_copy(update={"extent": extent})
        # Its default style (spec 9.8 for map services): goatlib's, written by core.
        await insert_dataset_default(async_session, layer.id)
    return layer


@router.post(
    "/vector-tiles",
    summary="Create a new vector tile layer",
    response_model=ILayerRead,
    response_model_exclude_none=True,
    status_code=201,
    dependencies=[Depends(auth_z)],
)
async def create_layer_vector_tiles(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    layer_in: IVectorTileCreate = Body(..., description="Layer to create"),
) -> ILayerRead:
    """A feature layer drawn live from vector tiles (spec 7.5): needs write
    on the folder and read on the connection, a vector tiles connection or
    an OGC services entry with `offer` ogcapi_tiles (its service is made on
    first use). The layer is `data_type` mvt with the geometry type given;
    its source layer lives in its `connection_layer` row. It has no table
    in GOAT, so nothing is imported. A PMTiles file is read by byte ranges
    through GOAT, so its layers take no browser template (422). As with a
    raster layer, a project adds it with its own request."""
    space_id = await _layer_space(async_session, layer_in.folder_id, user_id)
    source = await _drawn_from(
        async_session,
        user_id,
        layer_in.connection_id,
        layer_in.offer,
        VECTOR_TILE_KINDS,
        "A vector tile layer is drawn from a vector tiles connection",
    )
    if layer_in.url is not None and is_pmtiles(source.target.url):
        raise HTTPException(
            status_code=422,
            detail="A PMTiles file is read through GOAT: leave out the url",
        )
    try:
        placed = place_layer_source(
            source.target,
            data_type=FeatureDataType.mvt.value,
            url=layer_in.url,
            legend_urls=None,
            resource=layer_in.resource,
        )
    except ValueError as error:
        # The messages are static: they never repeat the url or a key.
        raise HTTPException(status_code=400, detail=str(error)) from None

    with HTTPErrorHandler():
        created = await crud_layer.create(
            db=async_session,
            obj_in=Layer(
                name=layer_in.name,
                description=layer_in.description,
                folder_id=layer_in.folder_id,
                extent=layer_in.extent,
                user_id=user_id,
                space_id=space_id,
                type=LayerType.feature,
                feature_layer_type=FeatureType.standard,
                feature_layer_geometry_type=layer_in.geometry_type,
                data_type=FeatureDataType.mvt,
                url=placed.url,
            ).model_dump(),
        )
    assert created.id is not None
    link = _Link(source.connection_id, placed, source.service, source.used_id)
    # Outside HTTPErrorHandler: its 500 detail would quote the failed
    # statement's values.
    await _write_link(async_session, created.id, link)
    with HTTPErrorHandler():
        await crud_connection.touch_used(async_session, source.used_id, user_id)
        await insert_dataset_default(async_session, created.id)
    links = await layer_links(async_session, [created.id])
    return ILayerRead.model_validate(
        {**created.model_dump(), **layer_read_fields(links.get(created.id))}
    )


class LayerWriteAccess(BaseModel):
    """Whether the caller may edit a layer's rows."""

    can_write: bool
    #: A copy kept updated from a connection: its next refresh replaces
    #: edits, and the data routes refuse them (P7).
    kept_updated: bool = False


@router.get(
    "/{layer_id}/write-access",
    summary="Whether the caller may edit a layer",
    response_model=LayerWriteAccess,
    status_code=200,
    dependencies=[Depends(auth_z)],
)
async def read_layer_write_access(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    layer_id: UUID4 = Path(..., description="The ID of the layer"),
) -> LayerWriteAccess:
    """Whether the caller may edit the layer (``layer_write_allowed``). The
    workflow's "Save as dataset" warns with it before a run. `kept_updated`
    uses the predicate geoapi's write routes refuse edits by (a schedule
    that is not Off), so the two never disagree."""
    schema = settings.SCHEMA
    row = (
        await async_session.execute(
            text(
                f"SELECT {schema}.layer_write_allowed(:layer, :user) AS can_write, "
                f"EXISTS (SELECT 1 FROM {schema}.connection_layer "
                "WHERE layer_id = :layer AND schedule_freq <> 'off') AS kept_updated"
            ),
            {"layer": layer_id, "user": user_id},
        )
    ).one()
    return LayerWriteAccess(
        can_write=bool(row.can_write), kept_updated=bool(row.kept_updated)
    )


@router.get(
    "/{layer_id}",
    summary="Retrieve a layer by its ID",
    response_model=ILayerRead,
    response_model_exclude_none=True,
    status_code=200,
    dependencies=[Depends(auth_z)],
)
async def read_layer(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    layer_id: UUID4 = Path(
        ...,
        description="The ID of the layer to get",
        examples=["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
    ),
) -> ILayerRead:
    """Retrieve a layer by its ID. A remote raster file's address and a WFS
    copy's source address come without their query string to a caller who
    cannot edit the layer."""
    layer = await read_content_by_id(
        async_session=async_session, id=layer_id, model=Layer, crud_content=crud_layer
    )
    row = layer.model_dump()
    catalog = layer.catalog_external_uid is not None
    if layer.id in await shortened_layers(
        async_session, user_id, [(layer.id, row, catalog)]
    ):
        row = dict(layer_shown(row, catalog=catalog, can_edit=False))

    # The owner, as the listing endpoint reports it. A catalog layer has no
    # user_id, so it keeps `owned_by` None.
    owner = (
        await async_session.get(User, layer.user_id)
        if getattr(layer, "user_id", None)
        else None
    )
    owned_by = (
        {
            "id": str(owner.id),
            "firstname": owner.firstname,
            "lastname": owner.lastname,
            "avatar": owner.avatar,
        }
        if owner
        else None
    )

    links = await layer_links(async_session, [layer_id])
    return ILayerRead.model_validate(
        {
            **row,
            "owned_by": owned_by,
            **layer_read_fields(links.get(layer_id)),
        }
    )


@router.post(
    "",
    response_model=Page[ILayerRead],
    response_model_exclude_none=True,
    status_code=200,
    summary="Retrieve a list of layers using different filters including a spatial filter. If not filter is specified, all layers will be returned.",
    dependencies=[Depends(auth_z)],
)
async def read_layers(
    async_session: AsyncSession = Depends(get_db),
    page_params: PaginationParams = Depends(),
    user_id: UUID4 = Depends(get_user_id),
    obj_in: ILayerGet = Body(
        None,
        description="Layer to get",
    ),
    team_id: UUID | None = Query(
        None,
        description="The ID of the team to get the layers from",
        examples=["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
    ),
    organization_id: UUID | None = Query(
        None,
        description="The ID of the organization to get the layers from",
        examples=["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
    ),
    order_by: str = Query(
        None,
        description="Specify the column name that should be used to order. You can check the Layer model to see which column names exist.",
        examples=["created_at"],
    ),
    order: OrderEnum = Query(
        "descendent",
        description="Specify the order to apply. There are the option ascendent or descendent.",
        examples=["descendent"],
    ),
) -> Page:
    """This endpoints returns a list of layers based one the specified filters."""

    with HTTPErrorHandler():
        # Make sure that team_id and organization_id are not both set
        if team_id is not None and organization_id is not None:
            raise ValueError("Only one of team_id and organization_id can be set.")

        # Get layers from CRUD
        layers = await crud_layer.get_layers_with_filter(
            async_session=async_session,
            user_id=user_id,
            params=obj_in,
            order_by=order_by,
            order=order,
            page_params=page_params,
            team_id=team_id,
            organization_id=organization_id,
        )
        # One query for the page's links, never one per layer.
        links = await layer_links(async_session, [item["id"] for item in layers.items])
        layers.items = [
            {**item, **layer_read_fields(links.get(item["id"]))}
            for item in layers.items
        ]

    return layers


@router.put(
    "/{layer_id}",
    response_model=ILayerRead,
    response_model_exclude_none=True,
    status_code=200,
    dependencies=[Depends(auth_z)],
)
async def update_layer(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    access_token: str = Depends(auth),
    layer_id: UUID4 = Path(
        ...,
        description="The ID of the layer to get",
        examples=["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
    ),
    layer_in: Dict[Any, Any] = Body(
        ..., examples=[layer_request_examples["update"]], description="Layer to update"
    ),
) -> ILayerRead:
    # `public_read` opens the dataset to every signed-in user in every
    # organization: an owner's decision. Editors may write the data and even
    # share it inside their own circle, but not open it to everyone.
    if "public_read" in layer_in:
        role = await authz.effective_role(async_session, "layer", layer_id, user_id)
        if role != "owner":
            raise HTTPException(
                status_code=403, detail="Only the owner may change public_read"
            )
    # The connection_layer row is written by server code only (spec D21):
    # this route writes the layer, and nothing named after its link reaches
    # it. A linked layer's service keys live on that row, so they are dropped
    # from its other_properties too.
    link = (await layer_links(async_session, [layer_id])).get(layer_id)
    layer_in = {
        key: value for key, value in layer_in.items() if key not in _BODY_LINK_KEYS
    }
    if isinstance(layer_in.get("other_properties"), dict):
        dropped = _LINK_NAMED_KEYS if link is None else _LINKED_LAYER_KEYS
        layer_in["other_properties"] = {
            key: value
            for key, value in layer_in["other_properties"].items()
            if key not in dropped
        }
    if (
        link is not None
        and layer_in.get("url") is not None
        and await _drawn_through_goat(async_session, layer_id, link)
    ):
        # Static: the url may carry a key.
        raise HTTPException(status_code=400, detail=SERVER_LAYER_URL)
    target_folder_id = layer_in.get("folder_id")
    if target_folder_id is not None:
        # Outside HTTPErrorHandler below: authz.require raises HTTPException
        # directly, which HTTPErrorHandler does not know how to map and
        # would otherwise turn into a 500.
        layer = await crud_layer.get(async_session, id=layer_id)
        if layer is None:
            raise HTTPException(status_code=404, detail="Layer not found")
        try:
            await crud_folder.assert_same_space(
                async_session,
                folder_id=UUID(str(target_folder_id)),
                space_id=layer.space_id,
            )
        except FolderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await authz.require(
            async_session, "folder", UUID(str(target_folder_id)), user_id, "write"
        )

    with HTTPErrorHandler():
        before = await crud_layer.get(async_session, id=layer_id)
        old_url = before.url if before is not None else None
        result: SQLModel = await crud_layer.update(
            async_session=async_session,
            id=layer_id,
            layer_in=layer_in,
        )
    # A COG given another file gets that file's extent, unless one was sent.
    if (
        getattr(result, "type", None) == LayerType.raster
        and getattr(result, "data_type", None) == RasterDataType.cog
        and getattr(result, "url", None) != old_url
        and "extent" not in layer_in
    ):
        await _store_cog_extent(async_session, layer_id, access_token, replace=True)
        await async_session.refresh(result)

    # The update cannot change the link, so the one read above is current.
    return ILayerRead.model_validate({**result.model_dump(), **layer_read_fields(link)})


@router.delete(
    "/{layer_id}",
    summary="Delete a layer",
    status_code=204,
    dependencies=[Depends(auth_z)],
)
async def delete_layer(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    layer_id: UUID4 = Path(
        ...,
        description="The ID of the layer to delete",
        examples=["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
    ),
) -> None:
    """Soft delete a layer: sets `deleted_at` — the row, its grants
    and its DuckLake data stay untouched until the trash retention window
    expires and the purge task removes them. A layer that belongs to a
    bundle must be deleted through the bundle instead (refused here with
    409) so the bundle stays together.
    """
    await authz.require(async_session, "layer", layer_id, user_id, "delete")

    is_bundle_member = (
        await async_session.execute(
            select(BundleLayerLink.id)
            .where(BundleLayerLink.layer_id == layer_id)
            .limit(1)
        )
    ).first() is not None
    if is_bundle_member:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This layer belongs to a bundle — delete the bundle instead",
        )

    layer = await crud_layer.get(async_session, id=layer_id)
    if layer is None or layer.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Layer not found"
        )

    layer.deleted_at = datetime.now(timezone.utc)
    async_session.add(layer)
    await async_session.commit()
    return None


@router.put(
    "/{layer_id}/schedule",
    summary="Set how often a copy is kept updated",
    response_model=ScheduleOut,
    status_code=200,
    dependencies=[Depends(auth_z)],
)
async def set_layer_schedule(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    layer_id: UUID4 = Path(..., description="The ID of the copy"),
    schedule_in: ScheduleIn = Body(...),
) -> ScheduleOut:
    """Needs write on the layer, which must be a copy (a WFS connection's,
    standalone or in an OGC services entry). Turning the schedule on for a
    copy with edits since its last good read answers 409
    `{"code": "edits_since_refresh", "since"}` unless `confirm_replace_edits`:
    the next refresh replaces them. Answers the stored schedule and its next
    refresh (None while Off, paused or stopped by a review)."""
    await authz.require(async_session, "layer", layer_id, user_id, "write")
    schedule = schedule_in.schedule(schedule_in.tz)
    async with session_manager.transaction() as conn:
        copy = await crud_keep_updated.copy_of_layer(conn, layer_id, lock=True)
        if copy is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=NOT_A_COPY
            )
        if (
            crud_keep_updated.asks_before(copy, schedule)
            and not schedule_in.confirm_replace_edits
        ):
            since = copy.last_success_at
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": EDITS_SINCE_REFRESH,
                    "since": since.astimezone(timezone.utc).isoformat()
                    if since
                    else None,
                },
            )
        now = await crud_keep_updated.database_now(conn)
        row = await crud_keep_updated.set_schedule(conn, copy, schedule, now=now)
    return ScheduleOut.of(row)


@router.post(
    "/{layer_id}/review",
    summary="Answer a copy's held refresh",
    response_model=ReviewResult,
    response_model_exclude_unset=True,
    status_code=200,
    dependencies=[Depends(auth_z)],
)
async def review_layer(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    access_token: str = Depends(auth),
    layer_id: UUID4 = Path(..., description="The ID of the copy"),
    review_in: ReviewIn = Body(...),
) -> ReviewResult:
    """Needs write on the layer, which must be a copy. Each action answers one
    review (`review.reason`), Turn off any:

    - `keep_empty` (zero_rows), `refresh_anyway` (column_removed): the next
      run skips that check, and runs now; answers the schedule.
    - `turn_off`: Keep updated Off, the copy kept, the review gone; answers
      the schedule.
    - `import_as_new` (geometry_changed): imports the feature type again as
      a new layer with the same schedule, in the old layer's folder and in no
      project, and turns the old layer off; answers the import's `job_id`.
    - `apply_replacements` (column_removed): `replacements` maps each removed
      column the review names to the column that replaces it in the layer's
      and its project layers' styles, labels, popups and filters (None turns
      that use off), then runs now; answers `projects_changed` and
      `published_project_ids`: every published project the caller can read
      whose published version still shows a replaced column (until it is
      published again, the next refresh holds on it).

    An action for another review than the copy holds (a run ended since)
    answers 409 `{"code": "review_changed"}`."""
    await authz.require(async_session, "layer", layer_id, user_id, "write")
    action = review_in.action
    changed = HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail={"code": REVIEW_CHANGED}
    )
    async with session_manager.transaction() as conn:
        copy = await crud_keep_updated.copy_of_layer(conn, layer_id, lock=True)
        if copy is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=NOT_A_COPY
            )
        if not crud_keep_updated.answers_review(copy, action):
            raise changed
        if action in crud_keep_updated.WAIVES:
            row = await crud_keep_updated.waive_and_queue(conn, copy, action)
            return ReviewResult(schedule=ScheduleOut.of(row))
        if action == "turn_off":
            now = await crud_keep_updated.database_now(conn)
            row = await crud_keep_updated.turn_off(conn, copy, now=now)
            return ReviewResult(schedule=ScheduleOut.of(row))
        if action == "import_as_new":
            # Submitted with the row locked: a refused import leaves the
            # copy held, and a run cannot end in between.
            try:
                inputs = await crud_keep_updated.import_inputs(conn, copy)
            except crud_keep_updated.NoFeatureTypeError:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="The copy names no feature type to import",
                )
            job_id = await execute_process(
                process_id="layer_import", inputs=inputs, access_token=access_token
            )
            now = await crud_keep_updated.database_now(conn)
            await crud_keep_updated.turn_off(conn, copy, now=now)
            return ReviewResult(job_id=job_id)
        replacements = review_in.replacements or {}
        if not set(replacements) <= set(crud_keep_updated.review_columns(copy)):
            raise changed
        try:
            replaced = await crud_keep_updated.apply_replacements(
                conn, copy, replacements, user_id=user_id
            )
        except crud_keep_updated.BreaksStyleError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The replacement would leave a style that is not valid",
            )
        return ReviewResult(
            projects_changed=replaced.projects_changed,
            published_project_ids=replaced.published_project_ids,
        )


@router.get(
    "/{layer_id}/columns-in-use",
    summary="Where a layer's columns are used",
    response_model=ColumnsInUseRead,
    response_model_exclude_unset=True,
    status_code=200,
    dependencies=[Depends(auth_z)],
)
async def read_columns_in_use(
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    layer_id: UUID4 = Path(..., description="The ID of the layer"),
    columns: str | None = Query(
        None,
        description=(
            "Comma-separated column names; by default the columns the copy's "
            "review names"
        ),
        examples=["betreiber,name"],
    ),
) -> ColumnsInUseRead:
    """Needs read on the layer. For each column something uses, the places
    using it (the Review dialog's list, read as the refresh job reads it). A
    place in a project the caller cannot open shows only its kind and "In a
    project you cannot open"."""
    await authz.require(async_session, "layer", layer_id, user_id, "read")
    if columns is None:
        review = (
            await async_session.execute(
                text(
                    f"SELECT review FROM {settings.SCHEMA}.connection_layer "
                    "WHERE layer_id = :l"
                ),
                {"l": layer_id},
            )
        ).scalar_one_or_none()
        detail = review.get("detail") if isinstance(review, dict) else None
        named = detail.get("columns") if isinstance(detail, dict) else None
        names = [c for c in named or [] if isinstance(c, str)]
    else:
        names = list(dict.fromkeys(c.strip() for c in columns.split(",") if c.strip()))
    if len(names) > MAX_COLUMNS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"At most {MAX_COLUMNS} columns",
        )
    return ColumnsInUseRead(
        columns=await crud_keep_updated.columns_in_use_read(
            async_session, layer_id, names, user_id
        )
    )
