"""What the thumbnail job sends the thumbnail page (spec 10): every drawn layer
with its active style, top first, and a content hash that follows the look."""

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from goatlib.tasks.generate_thumbnails import (
    ItemToProcess,
    layer_payload,
    project_layer_payload,
    project_view_state,
    thumbnail_data,
)

pytestmark = pytest.mark.unit

RED = {"version": "1.0.0", "kind": "vector", "symbol": {"fill": {"color": "#aa0000"}}}
BLUE = {"version": "1.0.0", "kind": "vector", "symbol": {"fill": {"color": "#0000aa"}}}


def link(id: int, order: int, **extra: Any) -> dict[str, Any]:
    return {
        "layer_project_id": id,
        "layer_id": str(uuid.UUID(int=id)),
        "group_id": None,
        "order": order,
        "visible": True,
        "name": f"L{id}",
        "type": "feature",
        "feature_layer_geometry_type": "polygon",
        "url": None,
        "data_type": None,
        "other_properties": None,
        "extent": None,
        "folder_id": None,
        "style": None,
        "default_style": None,
        **extra,
    }


def test_the_payload_carries_active_styles_visibility_and_tree_order() -> None:
    groups = [
        {
            "id": 5,
            "name": "G",
            "parent_id": None,
            "order": 0,
            "visible": False,
            "expanded": True,
        }
    ]
    layers = project_layer_payload(
        groups,
        [
            link(1, 2, style=RED),
            link(2, 1, default_style=BLUE),
            link(3, 3, group_id=5, style=RED),
            link(4, 4, visible=False, style=RED),
            link(5, 0, type="table"),
            link(
                6,
                5,
                type="raster",
                data_type="wms",
                feature_layer_geometry_type=None,
                other_properties={"tile_size": 256, "layers": ["a"], "legend": "x"},
            ),
        ],
    )
    assert [layer["id"] for layer in layers] == [2, 1, 6]
    assert [layer["style"] for layer in layers[:2]] == [BLUE, RED]
    assert all(layer["visible"] for layer in layers)
    # Only the tile size: a service's layer names travel in its url.
    assert layers[2]["other_properties"] == {"tile_size": 256}
    assert layers[2]["style"]["kind"] == "raster"
    assert "properties" not in layers[0]


def test_a_stored_time_slider_value_travels_with_the_layer() -> None:
    """The thumbnail page has no slider: it draws the step the project stored, and
    every time where none is stored."""
    timed = {**RED, "time": {"field": "year", "step": 1}}
    stored = layer_payload(link(1, 0, style=timed, time_value=2016))
    assert stored["entry"] == {"time": {"value": 2016}}
    unset = layer_payload(link(2, 0, style=timed, time_value=None))
    assert "entry" not in unset


def test_a_dataset_without_a_default_row_gets_the_default_style() -> None:
    layer = layer_payload(link(9, 0) | {"layer_project_id": None})
    assert layer["style"]["symbol"]["fill"] and layer["visible"] is True


def item(style: dict[str, Any]) -> ItemToProcess:
    return ItemToProcess(
        type="project",
        id=uuid.UUID(int=1),
        updated_at=datetime.now(timezone.utc),
        old_thumbnail_url=None,
        layers=[layer_payload(link(1, 0, style=style))],
    )


def test_a_stamps_only_recompute_keeps_the_hash() -> None:
    classified = {
        **RED,
        "classify": [
            {
                "field": "v",
                "method": "quantile",
                "count": 2,
                "classes": [{"to": 1}, {"from": 1}],
            }
        ],
    }
    stamped = {
        **classified,
        "classify": [
            {
                **classified["classify"][0],
                "computed": {
                    "at": "2026-10-25T00:00:00Z",
                    "data": "ducklake:2",
                    "scope": "dataset",
                },
            }
        ],
    }
    restamped = {
        **stamped,
        "classify": [
            {
                **stamped["classify"][0],
                "computed": {
                    "at": "2026-10-26T00:00:00Z",
                    "data": "ducklake:3",
                    "scope": "dataset",
                },
            }
        ],
    }
    assert (
        item(stamped).compute_content_hash() == item(restamped).compute_content_hash()
    )


def test_a_style_edit_changes_the_hash() -> None:
    assert item(RED).compute_content_hash() != item(BLUE).compute_content_hash()


TILTED = {
    "latitude": 47.49,
    "longitude": 11.09,
    "zoom": 13,
    "bearing": 30,
    "pitch": 60,
    "mode": "3d",
    "projection": "globe",
}


def project_item(scene: dict[str, Any] | None, view: dict[str, Any]) -> ItemToProcess:
    return ItemToProcess(
        type="project",
        id=uuid.UUID(int=1),
        updated_at=datetime.now(timezone.utc),
        old_thumbnail_url=None,
        view_state=project_view_state(view),
        scene=scene,
    )


def test_a_3d_project_sends_its_scene_and_view_mode() -> None:
    """3D spec 10: the project thumbnail shows the saved 3D view with its scene."""
    scene = {"terrain": {"exaggeration": 2}}
    data = thumbnail_data(project_item(scene, TILTED))
    assert data["scene"] == scene
    assert data["viewState"]["mode"] == "3d"
    assert data["viewState"]["projection"] == "globe"
    assert data["viewState"]["pitch"] == 60


def test_a_scene_change_renews_the_thumbnail() -> None:
    scene = {"terrain": {"exaggeration": 2}}
    assert (
        project_item(scene, TILTED).compute_content_hash()
        != project_item(None, TILTED).compute_content_hash()
    )


def test_a_view_without_3d_keys_keeps_its_hash() -> None:
    """A view stored before 3D has no mode or projection: its payload and hash
    stay as they were, so no thumbnail is redrawn for nothing."""
    flat = {"latitude": 48.1, "longitude": 11.5, "zoom": 12, "bearing": 0, "pitch": 0}
    view = project_view_state(flat)
    assert view == flat
    data = thumbnail_data(project_item(None, flat))
    assert "scene" not in data and "mode" not in data["viewState"]


def test_a_layer_thumbnail_stays_flat_without_a_scene() -> None:
    item = ItemToProcess(
        type="layer",
        id=uuid.UUID(int=2),
        updated_at=datetime.now(timezone.utc),
        old_thumbnail_url=None,
        layer_type="feature",
        bounds=[11.0, 48.0, 11.2, 48.2],
    )
    data = thumbnail_data(item)
    assert data["viewState"]["pitch"] == 0
    assert "scene" not in data


CONNECTION = uuid.UUID(int=0xC1)

#: The keys of an unlinked layer's payload: what every stored thumbnail hash was
#: computed from.
UNLINKED_KEYS = {
    "id",
    "layer_id",
    "name",
    "type",
    "feature_layer_geometry_type",
    "url",
    "data_type",
    "other_properties",
    "extent",
    "folder_id",
    "query",
    "visible",
    "style",
}


def linked(id: int, delivery: str, **extra: Any) -> dict[str, Any]:
    """A raster layer drawn from a saved connection, as the queries read it."""
    fields: dict[str, Any] = dict(
        type="raster",
        data_type="wms",
        feature_layer_geometry_type=None,
        url=None if delivery == "server" else "https://wms.example.org/?LAYERS=a",
        other_properties=json.dumps({"tile_size": 512, "layers": ["a"]}),
        link_layer_id=uuid.UUID(int=id),
        link_connection_id=CONNECTION,
        link_state="ok",
        link_legend_urls=["https://wms.example.org/legend-a.png"],
        link_styles=json.dumps(
            [
                {
                    "name": "night",
                    "title": "Night",
                    "legend_url": "https://wms.example.org/night.png",
                }
            ]
        ),
        connection_summary_id=CONNECTION,
        connection_name="Aerial",
        connection_kind="wms",
        connection_status="ok",
        connection_delivery=delivery,
        connection_allow_public=False,
        connection_trashed=False,
    )
    return link(id, 0, **{**fields, **extra})


def test_payload_carries_connection_summary() -> None:
    """The thumbnail page asks the gateway for a server delivered layer: it gets
    the connection, and neither an address nor legends of the service."""
    payload = layer_payload(linked(6, "server"))
    assert payload["url"] is None
    assert payload["connection"] == {
        "id": str(CONNECTION),
        "name": "Aerial",
        "kind": "wms",
        "status": "ok",
        "delivery": "server",
        "allow_public": False,
        "trashed": False,
    }
    assert payload["connection_state"] == "ok"
    assert payload["connection_legend_urls"] is None
    assert payload["connection_styles"] == [
        {"name": "night", "title": "Night", "legend_url": None}
    ]
    assert payload["other_properties"] == {"tile_size": 512}


def test_browser_delivery_keeps_its_legends() -> None:
    payload = layer_payload(linked(7, "browser"))
    assert payload["url"] == "https://wms.example.org/?LAYERS=a"
    assert payload["connection_legend_urls"] == ["https://wms.example.org/legend-a.png"]
    assert payload["connection_styles"] == [
        {
            "name": "night",
            "title": "Night",
            "legend_url": "https://wms.example.org/night.png",
        }
    ]


def test_the_state_follows_the_connection() -> None:
    assert (
        layer_payload(linked(8, "server", connection_trashed=True))["connection_state"]
        == "source_missing"
    )
    assert (
        layer_payload(linked(8, "server", connection_status="needs_sign_in"))[
            "connection_state"
        ]
        == "needs_sign_in"
    )
    assert (
        layer_payload(linked(8, "server", link_state="no_longer_offered"))[
            "connection_state"
        ]
        == "no_longer_offered"
    )
    # The connection is gone: no summary, and the source is missing.
    gone = layer_payload(
        linked(8, "server", link_connection_id=None, connection_summary_id=None)
    )
    assert gone["connection"] is None
    assert gone["connection_state"] == "source_missing"
    assert gone["connection_legend_urls"] is None


def test_a_vector_tile_layer_names_its_source_layer() -> None:
    """The page draws a vector tile layer's tiles with the layer's source
    layer, as a layer read names it; other linked layers carry no such key,
    so their hash stays."""
    payload = layer_payload(
        linked(
            9,
            "server",
            type="feature",
            data_type="mvt",
            feature_layer_geometry_type="polygon",
            connection_kind="vector_tiles",
            link_source_layer="buildings",
        )
    )
    assert payload["connection_source_layer"] == "buildings"
    assert payload["data_type"] == "mvt"
    tiles = layer_payload(
        linked(9, "server", connection_kind="ogcapi_tiles", link_source_layer="roads")
    )
    assert tiles["connection_source_layer"] == "roads"
    wms = layer_payload(linked(9, "server", link_source_layer="ignored"))
    assert "connection_source_layer" not in wms


def test_payload_of_unlinked_layer_unchanged() -> None:
    """No connection keys for a layer without a link, so its thumbnail's hash
    stays what it was."""
    payload = layer_payload(link(1, 0, style=RED))
    assert set(payload) == UNLINKED_KEYS
    raster = layer_payload(
        link(
            2,
            0,
            type="raster",
            data_type="xyz",
            url="https://tiles.example.org/{z}/{x}/{y}.png",
            other_properties={"tile_size": 256},
        )
    )
    assert set(raster) == UNLINKED_KEYS
    assert raster["url"] == "https://tiles.example.org/{z}/{x}/{y}.png"
