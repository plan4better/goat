"""The house style check as the assistant hands it to the model."""

from types import SimpleNamespace
from typing import Any

from goatlib.style.house_check import house_issues

from assistant.maps.state import MapRead
from assistant.styles.house import house_views, map_layers, with_house_issues
from assistant.styles.view import MAX_ISSUES, IssueView
from tests.test_map_update import MapState, _Services

BLUES = ["#d4e5f2", "#90bfdb", "#5396c1", "#2f6fa5", "#1f3f66"]


def _result(limits: list[float]) -> dict[str, Any]:
    classes = []
    for i, color in enumerate(BLUES):
        k: dict[str, Any] = {"id": f"c{i + 1}", "fill": {"color": color}}
        if i > 0:
            k["from"] = limits[i - 1]
        if i < 4:
            k["to"] = limits[i]
        classes.append(k)
    return {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"fill": {"color": "#cccccc", "opacity": 0.8}},
        "classify": [
            {
                "id": "d",
                "field": "d",
                "title": "Density",
                "method": "quantile",
                "count": 5,
                "classes": classes,
            }
        ],
    }


def _read(
    rows: dict[int, dict[str, Any]], tree: list[dict[str, Any]], styles: dict[int, dict]
) -> MapRead:
    return MapRead(
        project={},
        rows=rows,
        groups=[{"id": 1, "name": "G"}],
        document={"layers": tree},
        styles=styles,
    )


def _row(i: int, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": i,
        "name": name,
        "type": "feature",
        "feature_layer_geometry_type": "polygon",
        **extra,
    }


def _env() -> Any:
    return _Services(MapState()).env


def test_the_layers_are_listed_top_first_with_the_style_being_written() -> None:
    read = _read(
        {1: _row(1, "Result"), 2: _row(2, "Land use")},
        [{"type": "layer", "id": 2}, {"type": "layer", "id": 1}],
        {
            2: {
                "active": {
                    "id": "s",
                    "document": {
                        "version": "1.0.0",
                        "kind": "vector",
                        "symbol": {"fill": {"color": "#c8c8c8", "opacity": 0.9}},
                    },
                }
            }
        },
    )
    layers = map_layers(read, 1, _result([10, 20, 30, 40]))
    assert [lyr.name for lyr in layers] == ["Land use", "Result"]
    assert layers[1].document is not None and layers[1].document["classify"]


def test_a_layer_in_a_hidden_group_is_hidden_and_locked_layers_are_left_out() -> None:
    read = _read(
        {1: _row(1, "A"), 2: _row(2, "B"), 3: _row(3, "C", locked=True)},
        [
            {
                "type": "group",
                "id": 1,
                "visible": False,
                "children": [{"type": "layer", "id": 1}],
            },
            {"type": "layer", "id": 2, "visible": False},
            {"type": "layer", "id": 3},
        ],
        {},
    )
    layers = map_layers(read, 9, None)
    assert [(lyr.name, lyr.visible) for lyr in layers] == [("A", False), ("B", False)]


def test_a_map_service_under_a_covering_result_is_named() -> None:
    """Landsberg: the heavy rain hint map (WMS) lay under the settlement areas,
    filled at 0.8, and could not be seen. A map service enters the check as a
    layer without geometry, and a table never."""
    read = _read(
        {
            1: _row(1, "Siedlungsflächen"),
            2: {"id": 2, "name": "Fließwege", "type": "raster"},
            3: {"id": 3, "name": "Tabelle", "type": "table"},
        },
        [
            {"type": "layer", "id": 1},
            {"type": "layer", "id": 2},
            {"type": "layer", "id": 3},
        ],
        {
            2: {
                "active": {
                    "id": "w",
                    "document": {
                        "version": "1.0.0",
                        "kind": "raster",
                        "render": {"type": "image"},
                    },
                }
            }
        },
    )
    layers = map_layers(read, 1, _result([10, 20, 30, 40]))
    assert [(lyr.name, lyr.geometry) for lyr in layers] == [
        ("Siedlungsflächen", "polygon"),
        ("Fließwege", None),
    ]
    issues = house_issues(1, layers)
    assert any(
        i.code == "hidden_under_result"
        and "'Fließwege' lies under 'Siedlungsflächen'" in i.message
        for i in issues
    )


def test_a_covered_result_and_unrounded_limits_reach_the_model() -> None:
    read = _read(
        {1: _row(1, "Result"), 2: _row(2, "Land use")},
        [{"type": "layer", "id": 2}, {"type": "layer", "id": 1}],
        {
            2: {
                "active": {
                    "id": "s",
                    "document": {
                        "version": "1.0.0",
                        "kind": "vector",
                        "symbol": {"fill": {"color": "#c8c8c8", "opacity": 0.9}},
                    },
                }
            }
        },
    )
    env = _env()
    views = house_views(env, read, 1, _result([1957.385, 3402.118, 5611.77, 8120.4]))
    assert {v.code for v in views} == {"unrounded_breaks", "result_covered"}
    assert {v.level for v in views} == {"info", "warning"}


def test_the_colour_blind_note_is_given_once_per_layer_and_answer() -> None:
    doc = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"fill": {"color": "#ccc", "opacity": 0.8}},
        "classify": [
            {
                "id": "d",
                "field": "d",
                "title": "Density",
                "method": "quantile",
                "count": 5,
                "palette": "colorbrewer:RdYlGn",
                "round": True,
            }
        ],
    }
    read = _read({1: _row(1, "Result")}, [{"type": "layer", "id": 1}], {})
    env = _env()
    first = with_house_issues(env, 1, [], house_views(env, read, 1, doc))
    assert [v.code for v in first] == ["red_to_green"]
    assert house_views(env, read, 1, doc) == []


def _many(level: str, n: int) -> list[IssueView]:
    return [
        IssueView(level=level, code=f"x{i}", path="/a", message="m") for i in range(n)
    ]  # type: ignore[arg-type]


def test_house_warnings_survive_a_long_list_of_issues() -> None:
    env = _env()
    warning = IssueView(level="warning", code="result_covered", path="", message="m")
    merged = with_house_issues(env, 1, _many("info", MAX_ISSUES), [warning])
    assert len(merged) == MAX_ISSUES
    assert merged[0].code == "result_covered"


def test_errors_stay_ahead_of_house_issues_and_the_list_is_in_level_order() -> None:
    env = _env()
    house = [IssueView(level="info", code="unrounded_breaks", path="", message="m")]
    merged = with_house_issues(env, 1, [*_many("error", 3), *_many("info", 40)], house)
    assert [i.level for i in merged[:3]] == ["error"] * 3
    assert "unrounded_breaks" in {i.code for i in merged}
    levels = [i.level for i in merged]
    assert levels == sorted(levels, key=["error", "warning", "info"].index)


def test_a_once_note_that_did_not_survive_the_cap_is_not_marked_given() -> None:
    env = _env()
    note = IssueView(level="info", code="red_to_green", path="", message="m")
    many = [
        IssueView(level="info", code=f"h{i}", path="", message="m")
        for i in range(MAX_ISSUES)
    ]
    merged = with_house_issues(env, 1, [], [*many, note])
    assert "red_to_green" not in {i.code for i in merged}
    assert "house:red_to_green:1" not in env.notes_given
    kept = with_house_issues(env, 1, [], [note])
    assert [i.code for i in kept] == ["red_to_green"]
    assert "house:red_to_green:1" in env.notes_given


def test_nothing_for_a_missing_document() -> None:
    assert house_views(_env(), _read({}, [], {}), 1, None) == []


def test_the_notes_about_the_rest_of_the_map_are_given_once_per_layer_and_answer() -> (
    None
):
    doc = _result([10, 20, 30, 40])
    del doc["classify"][0]["title"]
    doc["classify"][0]["field"] = "residents_total"
    read = _read({1: _row(1, "Result")}, [{"type": "layer", "id": 1}], {})
    env = _env()
    first = with_house_issues(env, 1, [], house_views(env, read, 1, doc))
    assert {v.code for v in first} >= {"legend_title", "count_on_areas"}
    again = {v.code for v in house_views(env, read, 1, doc)}
    assert not again & {"legend_title", "count_on_areas"}


async def test_loud_point_layers_without_a_recorded_count_are_counted_once() -> None:
    """A workflow's result or an upload has no count in core; the check counts
    a visible, loud point layer beside a result once per answer, so
    busy_points can name it."""
    from assistant.styles.house import counted_points

    loud = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"marker": {"color": "#e8590c", "icon": "goat:shop"}},
    }
    rows = {1: _row(1, "Result"), 2: _row(2, "Shops")}
    rows[1]["feature_layer_geometry_type"] = "polygon"
    rows[2]["feature_layer_geometry_type"] = "point"
    rows[2]["layer_id"] = "l-shops"
    read = _read(
        rows,
        [{"type": "layer", "id": 2}, {"type": "layer", "id": 1}],
        {2: {"active": {"id": "s", "document": loud}}},
    )
    calls: list[str] = []

    async def call(service: str, method: str, path: str, **kw: Any) -> Any:
        calls.append(path)
        return {"count": 600}

    env = SimpleNamespace(feature_counts={}, call=call)
    doc = _result([10, 20, 30, 40])
    assert await counted_points(env, read, 1, doc) == {2: 600}  # type: ignore[arg-type]
    assert await counted_points(env, read, 1, doc) == {2: 600}  # type: ignore[arg-type]
    assert calls == ["/processes/feature-count/execution"]
    # No result edited: nothing is counted.
    none = SimpleNamespace(feature_counts={}, call=call)
    plain = {"version": "1.0.0", "kind": "vector"}
    assert await counted_points(none, read, 1, plain) == {}  # type: ignore[arg-type]


def test_a_map_change_names_every_layer_a_fill_now_covers_or_mixes_with() -> None:
    """Landsberg (07.12.2026): after the move, the districts in orange from a
    second run stayed shown under the hexagon grid and the colours mixed; only
    points and lines were named after a move then."""
    from goatlib.style.house_check import MapLayer

    from assistant.tools.map_edits import covering_notes

    def classified(colour: str, opacity: float) -> dict:
        return {
            "version": "1.0.0",
            "kind": "vector",
            "symbol": {"fill": {"color": colour, "opacity": opacity}},
            "classify": [
                {
                    "id": "v",
                    "field": "v",
                    "method": "manual",
                    "classes": [
                        {"id": "a", "to": 1, "fill": {"color": "#fdbe85"}},
                        {"id": "b", "from": 1, "fill": {"color": colour}},
                    ],
                }
            ],
        }

    grid = MapLayer(1, "Plätze je Kind", "polygon", True, classified("#2c7bb6", 0.75))
    districts = MapLayer(2, "Je Gemarkung", "polygon", True, classified("#d94701", 0.8))
    kitas = MapLayer(
        3,
        "Kitas",
        "point",
        True,
        {"version": "1.0.0", "kind": "vector", "symbol": {"marker": {"size": 4}}},
    )
    note = covering_notes([grid, districts, kitas])
    assert note is not None
    assert "'Je Gemarkung' lies under the result 'Plätze je Kind'" in note
    assert "'Kitas' lies under the result 'Plätze je Kind'" in note
    # Each said once, and nothing once the districts are hidden and the
    # Kitas on top.
    assert note.count("'Je Gemarkung' lies under") == 1
    hidden = MapLayer(2, "Je Gemarkung", "polygon", False, districts.document)
    assert covering_notes([kitas, grid, hidden]) is None
