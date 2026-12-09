"""The shapes of the fixture layers and the tools a run of the stand-ins
computes with goatlib's own code (``evals.shapes``, ``evals.tool_backends``)."""

from typing import Any

from shapely.geometry import Point, shape

from evals import sql_backends
from evals.backends import _BY_ID, WORKFLOW_LAYERS, _feature_geometry

BY_NUMBER = {layer.layer_project_id: layer for layer in WORKFLOW_LAYERS}


def _dataset(node_id: str, number: int, **more: Any) -> dict[str, Any]:
    data = {"type": "dataset", "layerId": BY_NUMBER[number].layer_id, **more}
    return {"id": node_id, "type": "dataset", "data": data}


def _tool(node_id: str, process_id: str, **config: Any) -> dict[str, Any]:
    data = {"type": "tool", "processId": process_id, "config": config}
    return {"id": node_id, "type": "tool", "data": data}


def _export(node_id: str) -> dict[str, Any]:
    return {"id": node_id, "type": "export", "data": {"type": "export"}}


def _edge(source: str, target: str, handle: str | None = None) -> dict[str, Any]:
    return {
        "id": f"{source}-{target}",
        "source": source,
        "target": target,
        "targetHandle": handle,
    }


def _run(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, Any]:
    return sql_backends.run_sql_steps(
        {"nodes": nodes, "edges": edges}, lambda layer_id: _BY_ID.get(layer_id)
    )


def test_each_point_lies_in_exactly_one_district() -> None:
    districts = [
        shape(_feature_geometry(BY_NUMBER[35], feature))
        for feature in BY_NUMBER[35].features
    ]
    for layer in (BY_NUMBER[51], BY_NUMBER[34], BY_NUMBER[31]):
        for feature in layer.features:
            point = Point(feature["_at"])
            assert sum(district.covers(point) for district in districts) == 1


def test_the_flood_zone_covers_some_stops_but_not_all() -> None:
    zone = shape(_feature_geometry(BY_NUMBER[72], BY_NUMBER[72].features[0]))
    inside = [f for f in BY_NUMBER[51].features if zone.covers(Point(f["_at"]))]
    assert 0 < len(inside) < len(BY_NUMBER[51].features)
    assert zone.area > 0


def test_a_clip_keeps_the_stops_inside_the_zone() -> None:
    nodes = [_dataset("s", 51), _dataset("f", 72), _tool("c", "clip"), _export("e")]
    edges = [
        _edge("s", "c", "input_layer_id"),
        _edge("f", "c", "overlay_layer_id"),
        _edge("c", "e"),
    ]
    result = _run(nodes, edges)["c"]
    zone = shape(_feature_geometry(BY_NUMBER[72], BY_NUMBER[72].features[0]))
    expected = [
        f["name"] for f in BY_NUMBER[51].features if zone.covers(Point(f["_at"]))
    ]
    assert result.error is None and result.table is not None
    assert sorted(row["name"] for row in result.table.rows) == sorted(expected)


def test_steps_are_chained_and_a_join_adds_the_districts_fields() -> None:
    nodes = [
        _dataset("s", 34),
        _dataset("d", 35),
        _tool(
            "j",
            "join",
            use_spatial_relationship=True,
            use_attribute_relationship=False,
            spatial_relationship="intersects",
            add_join_fields=True,
            join_fields=["name"],
        ),
        _tool("c", "centroid"),
    ]
    edges = [
        _edge("s", "j", "target_layer_id"),
        _edge("d", "j", "join_layer_id"),
        _edge("j", "c", "input_layer_id"),
    ]
    results = _run(nodes, edges)
    assert len(results["j"].table.rows) == len(BY_NUMBER[34].features)
    assert {row["join_name"] for row in results["c"].table.rows} <= {
        f["name"] for f in BY_NUMBER[35].features
    }


def test_a_tool_that_refuses_its_settings_fails_the_step() -> None:
    nodes = [_dataset("s", 34), _tool("a", "aggregate_points", area_type="polygon")]
    result = _run(nodes, [_edge("s", "a", "source_layer_id")])["a"]
    assert result.table is None and "Field required" in (result.error or "")


def test_an_export_after_a_filtered_dataset_saves_its_rows() -> None:
    area = {
        "type": "spatial",
        "attribute": "geom",
        "expression": "s_intersects",
        "value": "",
        "layers": [
            {
                "layerId": BY_NUMBER[35].layer_id,
                "name": "Stadtbezirke",
                "filter": {
                    "op": "and",
                    "expressions": [
                        {
                            "type": "logical",
                            "attribute": "name",
                            "expression": "is",
                            "value": "Mitte",
                        }
                    ],
                },
            }
        ],
    }
    nodes = [
        _dataset("s", 51, filter={"op": "and", "expressions": [area]}),
        _export("e"),
    ]
    result = _run(nodes, [_edge("s", "e", "input")])["s"]
    mitte = shape(_feature_geometry(BY_NUMBER[35], BY_NUMBER[35].features[0]))
    assert BY_NUMBER[35].features[0]["name"] == "Mitte"
    inside = [f for f in BY_NUMBER[51].features if mitte.intersects(Point(f["_at"]))]
    assert len(result.table.rows) == len(inside) > 0


def test_a_catchment_is_drawn_as_rings_at_the_modes_speed() -> None:
    """No network to route on: rings around the start points at goatlib's
    default speed, one per step, inner first, with the minutes as cost_step."""
    from evals.sql_backends import Table
    from evals.tool_backends import _catchment

    start = Table(
        "point",
        {"name": "string"},
        (
            {
                "name": "A",
                "_geojson": '{"type": "Point", "coordinates": [12.37, 51.34]}',
                "_at": (12.37, 51.34),
            },
        ),
    )
    table = _catchment({"routing_mode": "walking", "max_cost": 10, "steps": 2}, start)
    assert table.geometry == "polygon"
    assert sorted(row["cost_step"] for row in table.rows) == [5, 10]
    inner = next(row for row in table.rows if row["cost_step"] == 5)
    outer = next(row for row in table.rows if row["cost_step"] == 10)
    # The 10 minute ring leaves the 5 minute disk out: its centre is a hole.
    assert inner["_geom"].startswith("POLYGON") and "), (" in outer["_geom"]


def test_a_drawn_catchment_takes_the_workflows_variables() -> None:
    """A run resolves a variable in the catchment's settings: the drawn one
    reads the minutes from it too, from the start points' input."""
    from evals.sql_backends import Table
    from evals.tool_backends import drawn_catchment

    start = Table(
        "point",
        {"name": "string"},
        (
            {
                "name": "A",
                "_geojson": '{"type": "Point", "coordinates": [12.37, 51.34]}',
                "_at": (12.37, 51.34),
            },
        ),
    )
    nodes: list[dict[str, Any]] = [
        {"id": "shops", "data": {"type": "dataset"}},
        {
            "id": "walk",
            "data": {
                "type": "tool",
                "processId": "catchment_area_v2",
                "config": {
                    "routing_mode": "walking",
                    "max_cost": "{{@minutes}}",
                    "steps": 1,
                },
            },
        },
    ]
    edges = [{"source": "shops", "target": "walk", "targetHandle": "starting_points"}]
    variables = [{"name": "minutes", "type": "number", "defaultValue": 12}]
    table = drawn_catchment(
        nodes[1],
        nodes,
        edges,
        variables,
        lambda node_id: start if node_id == "shops" else None,
    )
    assert table is not None and [row["cost_step"] for row in table.rows] == [12]
