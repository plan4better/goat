"""Where a connection layer's source is kept (connections spec D21, 11.3).

The `layer` row keeps the address the browser draws (`layer.url`, browser
delivery only) and the rest of `other_properties`; the `connection_layer` row
keeps what the layer shows of the connection's service (its resource), the
legend URLs (browser delivery only) and the styles the service offers. One
placement rule for every writer: layer create here, apply (Task 12) and the
project import (Task 13).

Messages never repeat what was sent: an address or a resource may carry a key.
The rules this placement shares with the project import (`is_plain`,
`names_one_service_layer`, `without_service_keys`, `legacy_legend_urls`) and
`SERVICE_KEYS` and `styles_from_legacy` come from goatlib's
`connections.resources`; the ones core's routes import are re-exported here,
so core imports them from one place.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from core.core.config import settings
from core.crud.crud_connection import connection as crud_connection
from core.db.models.connection import Connection
from core.schemas.connection import is_pmtiles
from goatlib.connections.address import host_of
from goatlib.connections.resources import (
    SERVICE_KEYS,
    is_plain,
    legacy_legend_urls,
    names_one_service_layer,
    parse_resource,
    resource_from_legacy,
    styles_from_legacy,
    without_service_keys,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

__all__ = [
    "SERVICE_KEYS",
    "PlacedSource",
    "data_type_of",
    "drawn_from_a_service",
    "is_pmtiles",
    "place_layer_source",
    "place_legacy_source",
    "styles_from_legacy",
    "without_service_keys",
    "write_connection_layer",
]

#: The data types an old client's raster layer is drawn from a service with,
#: whatever its address; a COG only when it is not on GOAT's own storage.
_SERVICE_DATA_TYPES = frozenset({"wms", "wmts", "xyz"})

CONTROL_CHARACTER_IN_SOURCE = "The layer's source contains a control character"
#: The data type a layer of a connection kind has, where it is not the kind:
#: vector tiles of either kind are drawn as `mvt` feature layers.
_DATA_TYPE_OF_KIND = {"vector_tiles": "mvt", "ogcapi_tiles": "mvt"}


def data_type_of(kind: str) -> str:
    """The `layer.data_type` of a layer drawn from a connection of `kind`."""
    return _DATA_TYPE_OF_KIND.get(kind, kind)


@dataclass(frozen=True)
class PlacedSource:
    """Where a connection layer's source goes: `url` on the layer row, the
    rest on its `connection_layer` row."""

    #: `layer.url`: the template the browser draws; None for server delivery.
    url: str | None
    #: The validated resource, `model_dump(exclude_none=True)`.
    resource: dict[str, Any]
    #: Browser delivery only; the gateway builds server delivered legends.
    legend_urls: list[str] | None
    #: `[{name, title, legend_url}]` for a resource naming one service layer,
    #: else None; `legend_url` None for server delivery.
    styles: list[dict[str, Any]] | None


def place_layer_source(
    connection: Connection,
    *,
    data_type: str | None,
    url: str | None,
    legend_urls: Sequence[str] | None,
    resource: Mapping[str, Any],
    styles: Sequence[Mapping[str, Any]] | None = None,
) -> PlacedSource:
    """Where a layer of `connection` keeps its source; ValueError when it
    cannot be drawn from it.

    - `data_type` must be the connection's kind (`mvt` for vector tiles and
      OGC API Tiles), and `resource` must validate for that kind (goatlib's
      `parse_resource`);
    - browser delivery: `url` is required and kept as sent (the template the
      resolve route built, the same trust as a layer's url today), and so
      are the legend URLs; a vector tile template holds no fragment (`#`:
      GOAT's own name for a PMTiles byte range);
    - server delivery, and every layer of a PMTiles file: `url` must be
      None, because the gateway builds every upstream request (D16); no
      legend URLs;
    - `styles` are kept only when the resource names exactly one service
      layer (a WMS resource with one layer, a WMTS resource), each as
      `{name, title, legend_url}`; `legend_url` is None for server delivery;
    - no string in `url`, `legend_urls`, `resource` or `styles` holds a
      control character: Postgres refuses NUL in jsonb and text, so such a
      source would fail after the layer was written.

    The messages are static: they never repeat the address or the resource.
    """
    if data_type != data_type_of(connection.kind):
        raise ValueError("The layer's data type is not the connection's kind")
    if not is_plain(url, legend_urls, resource, styles):
        raise ValueError(CONTROL_CHARACTER_IN_SOURCE)
    try:
        parsed = parse_resource(connection.kind, resource)
    except ValueError:
        # pydantic's text quotes the input, which may carry an address or key.
        raise ValueError(
            "The resource does not describe a layer of this connection"
        ) from None

    # A PMTiles file is read by byte ranges, which only GOAT asks for.
    server = connection.delivery == "server" or (
        data_type == "mvt" and is_pmtiles(connection.url)
    )
    if server:
        if url is not None:
            raise ValueError(
                "A layer shown through GOAT has no address of its own: leave "
                "out the url"
            )
        kept_url, kept_legends = None, None
    else:
        if not url:
            raise ValueError("A layer drawn by the browser needs its url")
        if data_type == "mvt" and "#" in url:
            raise ValueError("A tile template cannot hold a fragment")
        kept_url = url
        kept_legends = list(legend_urls) if legend_urls is not None else None

    kept_styles = None
    if styles and names_one_service_layer(parsed):
        kept_styles = [
            {
                "name": style["name"],
                "title": style.get("title"),
                "legend_url": None if server else style.get("legend_url"),
            }
            for style in styles
        ]
    return PlacedSource(
        url=kept_url,
        resource=parsed.model_dump(mode="json", exclude_none=True),
        legend_urls=kept_legends,
        styles=kept_styles,
    )


def drawn_from_a_service(data_type: str | None, url: str) -> bool:
    """Whether an old client's raster layer with this address is drawn from a
    service, and so gets a connection: a WMS, WMTS or XYZ layer, or a COG
    that is not on GOAT's own storage (that one is GOAT's data)."""
    if data_type in _SERVICE_DATA_TYPES:
        return True
    return data_type == "cog" and host_of(url) not in settings.goat_storage_hosts()


async def place_legacy_source(
    db: AsyncSession,
    *,
    user_id: UUID,
    space_id: UUID,
    folder_id: UUID | None,
    data_type: str,
    url: str,
    other_properties: Mapping[str, Any] | None,
) -> tuple[UUID, PlacedSource] | None:
    """The connection and placement of a layer an old client sent as a url
    and `other_properties` (spec 11.3): the browser delivered connection
    without sign-in that `find_or_create_browser` finds or creates in
    `space_id` (a new one in the space's `home` folder when the caller may
    write it, else in `folder_id`, the layer's folder), the resource
    `resource_from_legacy` reads, the legend URLs that are web addresses
    (`legacy_legend_urls`) and the styles of `other_properties`.

    None when nothing a connection can hold was sent: no service layer can be
    read (a WMS address without LAYERS), a name or URL holds a control
    character, or the address, kind or folder is one a connection refuses.
    The layer is then created unlinked, as before connections; it is never
    refused. A connection is found or created only once the resource, legend
    URLs and styles were read and checked. The caller has checked that it may
    add the layer to `folder_id` (and `drawn_from_a_service`).
    """
    try:
        resource = resource_from_legacy(data_type, url, other_properties)
    except ValueError:
        return None
    resource_data = resource.model_dump(mode="json", exclude_none=True)
    legend_urls = legacy_legend_urls(other_properties)
    styles = styles_from_legacy(other_properties)
    if not is_plain(resource_data, legend_urls, styles):
        return None
    try:
        connection = await crud_connection.find_or_create_browser(
            db,
            user_id=user_id,
            space_id=space_id,
            folder_id=folder_id,
            kind=data_type,
            url=url,
        )
        placed = place_layer_source(
            connection,
            data_type=data_type,
            url=url,
            legend_urls=legend_urls,
            resource=resource_data,
            styles=styles,
        )
    except ValueError:
        return None
    if connection.id is None:
        return None
    return connection.id, placed


async def write_connection_layer(
    db: AsyncSession | AsyncConnection,
    *,
    layer_id: UUID,
    connection_id: UUID | None,
    placed: PlacedSource,
    state: str = "ok",
) -> None:
    """Write the layer's `connection_layer` row, replacing the one it has.

    One raw statement and no commit: on the AUTOCOMMIT session it lands at
    once, and inside `session_manager.transaction()` (apply) it commits with
    the rest. `styles` None is SQL NULL.
    """
    await db.execute(
        text(
            f"INSERT INTO {settings.SCHEMA}.connection_layer "
            "(layer_id, connection_id, resource, legend_urls, styles, state, updated_at) "
            "VALUES (:layer_id, :connection_id, CAST(:resource AS jsonb), "
            ":legend_urls, CAST(:styles AS jsonb), :state, now()) "
            "ON CONFLICT (layer_id) DO UPDATE SET "
            "connection_id = EXCLUDED.connection_id, resource = EXCLUDED.resource, "
            "legend_urls = EXCLUDED.legend_urls, styles = EXCLUDED.styles, "
            "state = EXCLUDED.state, updated_at = now()"
        ),
        {
            "layer_id": layer_id,
            "connection_id": connection_id,
            "resource": json.dumps(placed.resource),
            "legend_urls": placed.legend_urls,
            "styles": None if placed.styles is None else json.dumps(placed.styles),
            "state": state,
        },
    )
