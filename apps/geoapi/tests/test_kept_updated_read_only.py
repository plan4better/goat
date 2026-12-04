"""A copy kept updated from a connection is read-only in the data API (P7).

Every write route funnels through ``get_write_authorized_metadata``, which
answers 409 ``{"code": "kept_updated", "connection_id", "connection_name"}``
for a layer whose ``connection_layer`` schedule is not Off, after the access
checks (so only a caller who may write learns the layer is a copy). The body
is the one processes answers for Update dataset on such a copy; the web
matches on it, so it is spelled out here rather than imported.

Postgres, DuckLake and the caches are stubbed; the lookup's SQL (the Off
schedule, a WFS child naming its parent entry) is covered by
``tests/integration/test_kept_updated_sql.py``.
"""

from collections.abc import Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException

from geoapi.dependencies import LayerInfo
from geoapi.models import (
    BulkDeleteRequest,
    BulkFeatureCreate,
    ColumnCreate,
    ColumnUpdate,
    FeatureCreate,
    FeatureReplace,
    FeatureUpdate,
)
from geoapi.routers import bundle_edits, features_write
from geoapi.services.layer_service import LayerMetadata

OWNER = UUID("11111111-1111-1111-1111-111111111111")
OTHER_USER = UUID("22222222-2222-2222-2222-222222222222")
LAYER_HEX = "abc123def456789012345678901234ab"
ENTRY = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")

KEPT_UPDATED = {
    "code": "kept_updated",
    "connection_id": str(ENTRY),
    "connection_name": "Geodaten Stadt",
}


@pytest.fixture()
def layer_info() -> LayerInfo:
    return LayerInfo(
        layer_id=LAYER_HEX,
        schema_name=f"user_{OWNER.hex}",
        table_name=f"t_{LAYER_HEX}",
    )


def _metadata() -> LayerMetadata:
    return LayerMetadata(
        layer_id=LAYER_HEX,
        name="Baumkataster",
        geometry_type="Point",
        bounds=[-180, -90, 180, 90],
        columns=[
            {"name": "geom", "type": "geometry", "json_type": "geometry"},
            {"name": "art", "type": "VARCHAR", "json_type": "string"},
        ],
        user_id=OWNER.hex,
    )


@asynccontextmanager
async def _write(field_config: dict[str, Any]) -> Any:
    yield SimpleNamespace(field_config=field_config, counters=None)


@pytest.fixture()
def copy_row() -> dict[str, Any]:
    """What the lookup finds for the layer; a test sets ``row`` (None: a
    plain layer, or a copy whose schedule is Off)."""
    return {"row": None}


@pytest.fixture()
def stubs(copy_row: dict[str, Any]) -> Iterator[MagicMock]:
    """The write routes with Postgres, DuckLake and the caches stubbed; the
    owner calls, so the guard is reached past the owner's fast path."""
    router_layers = MagicMock()
    router_layers._pool = None
    router_layers.get_layer_metadata = AsyncMock(side_effect=lambda _: _metadata())
    router_layers.user_can_edit_layer = AsyncMock(return_value=False)

    guard_layers = MagicMock()
    guard_layers._pool = object()
    guard_layers.fetchrow = AsyncMock(side_effect=lambda *_: copy_row["row"])

    writer = MagicMock()
    writer.create_feature = MagicMock(return_value="1")
    writer.create_features_bulk = MagicMock(return_value=["1", "2"])
    writer.update_feature_properties = MagicMock(return_value=True)
    writer.replace_feature = MagicMock(return_value=True)
    writer.delete_feature = MagicMock(return_value=True)
    writer.delete_features_bulk = MagicMock(return_value=2)
    writer.add_column_with_sql = MagicMock(return_value=None)
    writer.rename_column = MagicMock(return_value=None)
    writer.delete_column = MagicMock(return_value=None)

    with (
        patch.object(features_write, "layer_service", router_layers),
        patch("geoapi.services.kept_updated.layer_service", guard_layers),
        patch.object(
            features_write, "layer_is_bundle_member", AsyncMock(return_value=False)
        ),
        patch.object(features_write, "feature_write_service", writer),
        patch.object(
            features_write,
            "locked_layer_write",
            lambda layer_id: _write({}),
        ),
        patch.object(features_write, "_load_field_config", AsyncMock(return_value={})),
        patch.object(features_write, "forget_serial_counter", AsyncMock()),
        patch.object(features_write, "rename_serial_counter", AsyncMock()),
        patch.object(features_write, "_invalidate_caches_and_pmtiles", AsyncMock()),
        patch.object(features_write, "_settle_schema_caches", AsyncMock()),
    ):
        yield writer


# The nine write routes (bundle edits through ``authorize_edit``, which the
# batch endpoint calls first), each with a minimal valid request; the second
# item is the writer method the route reaches when it is allowed.
ROUTES = {
    "create": (
        lambda info, user: features_write.create_features(
            info, user, FeatureCreate(properties={"art": "Linde"})
        ),
        "create_feature",
    ),
    "create_bulk": (
        lambda info, user: features_write.create_features(
            info, user, BulkFeatureCreate(features=[FeatureCreate(), FeatureCreate()])
        ),
        "create_features_bulk",
    ),
    "update": (
        lambda info, user: features_write.update_feature(
            info, user, FeatureUpdate(properties={"art": "Eiche"}), itemId="1"
        ),
        "update_feature_properties",
    ),
    "replace": (
        lambda info, user: features_write.replace_feature(
            info, user, FeatureReplace(), itemId="1"
        ),
        "replace_feature",
    ),
    "delete": (
        lambda info, user: features_write.delete_feature(info, user, itemId="1"),
        "delete_feature",
    ),
    "bulk_delete": (
        lambda info, user: features_write.bulk_delete_features(
            info, user, BulkDeleteRequest(ids=["1", "2"])
        ),
        "delete_features_bulk",
    ),
    "add_column": (
        lambda info, user: features_write.add_column(
            info, user, ColumnCreate(name="hoehe", kind="number")
        ),
        "add_column_with_sql",
    ),
    "update_column": (
        lambda info, user: features_write.update_column(
            info, user, ColumnUpdate(new_name="baumart"), columnName="art"
        ),
        "rename_column",
    ),
    "delete_column": (
        lambda info, user: features_write.delete_column(info, user, columnName="art"),
        "delete_column",
    ),
    "bundle_edits": (
        lambda info, user: bundle_edits.authorize_edit(info, user),
        None,
    ),
}


@pytest.mark.parametrize("route", ROUTES)
async def test_a_kept_updated_copy_answers_409(
    route: str, layer_info: LayerInfo, stubs: MagicMock, copy_row: dict[str, Any]
) -> None:
    copy_row["row"] = {"connection_id": ENTRY, "connection_name": "Geodaten Stadt"}
    call, method = ROUTES[route]

    with pytest.raises(HTTPException) as exc:
        await call(layer_info, OWNER)

    assert exc.value.status_code == 409
    assert exc.value.detail == KEPT_UPDATED
    # Refused before anything is written.
    assert stubs.method_calls == []


@pytest.mark.parametrize("route", ROUTES)
async def test_a_copy_that_is_off_or_a_plain_layer_writes_as_before(
    route: str, layer_info: LayerInfo, stubs: MagicMock, copy_row: dict[str, Any]
) -> None:
    copy_row["row"] = None
    call, method = ROUTES[route]

    result = await call(layer_info, OWNER)

    assert result is not None
    if method is not None:
        getattr(stubs, method).assert_called_once()


async def test_the_bundle_edit_endpoint_is_refused_before_it_reads_the_bundle(
    layer_info: LayerInfo, stubs: MagicMock, copy_row: dict[str, Any]
) -> None:
    copy_row["row"] = {"connection_id": ENTRY, "connection_name": "Geodaten Stadt"}
    resolve = AsyncMock()
    with patch.object(bundle_edits, "resolve_bundle_member", resolve):
        with pytest.raises(HTTPException) as exc:
            await bundle_edits.apply_bundle_edits(
                MagicMock(),
                layer_info,
                OWNER,
                bundle_edits.BundleEditBatch(base_revision=1),
            )

    assert exc.value.status_code == 409
    assert exc.value.detail == KEPT_UPDATED
    resolve.assert_not_awaited()


async def test_a_copy_of_a_purged_connection_names_no_entry(
    layer_info: LayerInfo, stubs: MagicMock, copy_row: dict[str, Any]
) -> None:
    """The copy keeps its schedule once its connection is purged; the 409
    then names no connection, as processes answers it."""
    copy_row["row"] = {"connection_id": None, "connection_name": None}

    with pytest.raises(HTTPException) as exc:
        await features_write.delete_feature(layer_info, OWNER, itemId="1")

    assert exc.value.status_code == 409
    assert exc.value.detail == {
        "code": "kept_updated",
        "connection_id": None,
        "connection_name": None,
    }


async def test_a_caller_who_may_not_write_learns_nothing_about_the_copy(
    layer_info: LayerInfo, stubs: MagicMock, copy_row: dict[str, Any]
) -> None:
    """403 wins over 409: the access checks run first."""
    copy_row["row"] = {"connection_id": ENTRY, "connection_name": "Geodaten Stadt"}

    with pytest.raises(HTTPException) as exc:
        await features_write.delete_feature(layer_info, OTHER_USER, itemId="1")

    assert exc.value.status_code == 403


async def test_a_non_owner_who_may_write_is_refused_too(
    layer_info: LayerInfo, stubs: MagicMock, copy_row: dict[str, Any]
) -> None:
    copy_row["row"] = {"connection_id": ENTRY, "connection_name": "Geodaten Stadt"}
    features_write.layer_service.user_can_edit_layer.return_value = True

    with pytest.raises(HTTPException) as exc:
        await features_write.delete_feature(layer_info, OTHER_USER, itemId="1")

    assert exc.value.status_code == 409
    assert exc.value.detail == KEPT_UPDATED


async def test_without_a_pool_nothing_is_refused() -> None:
    """Like the bundle-member check: an app that has not finished starting
    refuses nothing here (every other step needs the pool anyway)."""
    from geoapi.services import kept_updated

    service = MagicMock()
    service._pool = None
    service.fetchrow = AsyncMock()
    with patch.object(kept_updated, "layer_service", service):
        assert await kept_updated.kept_updated_by(LAYER_HEX) is None
        await kept_updated.refuse_if_kept_updated(LAYER_HEX)
    service.fetchrow.assert_not_awaited()
