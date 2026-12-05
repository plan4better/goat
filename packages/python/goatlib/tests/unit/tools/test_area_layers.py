"""A dataset step's area of other layers' features: the stored row, the CQL
node the runner writes, its run-time layer ids and the export that applies it."""

import copy
import json
import time
from pathlib import Path
from typing import Any

import duckdb
import pytest
from goatlib.filter.area_layers import (
    area_ref_node,
    area_spec,
    contains_area_node,
    is_area_node,
    layer_refs,
    split_area_nodes,
)
from goatlib.tools.base import BaseToolRunner
from goatlib.tools.workflow_dataset_nodes import (
    project_layer_ids,
    with_current_layer_ids,
)
from goatlib.tools.workflow_runner import (
    AreaSpecs,
    add_run_context,
    convert_filter_to_cql,
    dataset_filters_as_cql,
)

USER = "00000000-0000-0000-0000-000000000001"
AREAS = "11111111-1111-1111-1111-111111111111"
POINTS = "22222222-2222-2222-2222-222222222222"
TABLES = {AREAS: "layer_areas", POINTS: "layer_points"}


def _area_row(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "area",
        "type": "spatial",
        "attribute": "geom",
        "expression": "s_intersects",
        "value": "",
        "layers": [{"layerId": AREAS, "projectLayerId": 5}],
    }
    row.update(over)
    return row


NAME_IS_MITTE = {
    "op": "and",
    "expressions": [
        {
            "id": "c",
            "type": "logical",
            "attribute": "name",
            "expression": "is",
            "value": "Mitte",
        }
    ],
}


def _convert(filter_: dict[str, Any], areas: AreaSpecs | None = None) -> Any:
    return convert_filter_to_cql(filter_, areas=areas)


def test_a_row_of_layers_becomes_one_reference() -> None:
    areas = AreaSpecs()
    cql = _convert({"op": "and", "expressions": [_area_row()]}, areas)
    assert cql == area_ref_node("area1")
    assert areas.specs == {
        "area1": area_spec(None, [{"layer_id": AREAS, "filter": None}])
    }
    # The CQL holds a key and nothing else.
    assert cql["args"][1] == {"type": "AreaLayers", "ref": "area1"}


def test_layers_without_a_registry_are_refused() -> None:
    with pytest.raises(ValueError, match="not available"):
        _convert({"op": "and", "expressions": [_area_row()]})


def test_the_layers_condition_is_written_as_cql() -> None:
    areas = AreaSpecs()
    row = _area_row(layers=[{"layerId": AREAS, "filter": NAME_IS_MITTE}])
    _convert({"op": "and", "expressions": [row]}, areas)
    layer = areas.specs["area1"]["layers"][0]
    assert layer["filter"] == {"op": "=", "args": [{"property": "name"}, "Mitte"]}


def test_the_layers_condition_is_written_with_the_layers_field_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def types(layer_id: str, user_id: str) -> dict[str, str]:
        asked.append(layer_id)
        return {"name": "string"}

    monkeypatch.setattr("goatlib.tools.workflow_runner.layer_field_types", types)
    blank = {
        "op": "and",
        "expressions": [
            {
                "id": "c",
                "type": "logical",
                "attribute": "name",
                "expression": "is_blank",
                "value": None,
            }
        ],
    }
    areas = AreaSpecs(USER)
    row = _area_row(layers=[{"layerId": AREAS, "filter": blank}])
    _convert({"op": "and", "expressions": [row]}, areas)
    assert asked == [AREAS]
    assert areas.specs["area1"]["layers"][0]["filter"] is not None


def test_an_area_inside_an_area_layers_condition_is_refused() -> None:
    inner = {"op": "and", "expressions": [_area_row(layers=[])]}
    row = _area_row(layers=[{"layerId": AREAS, "filter": inner}])
    with pytest.raises(ValueError, match="cannot hold an area"):
        _convert({"op": "and", "expressions": [row]}, AreaSpecs())


OTHER = [
    {"id": "a", "type": "logical", "attribute": "x", "expression": "is", "value": 1},
    {"id": "b", "type": "logical", "attribute": "y", "expression": "is", "value": 2},
]


def test_the_area_holds_for_all_other_rows_also_when_they_match_any() -> None:
    cql = _convert({"op": "or", "expressions": [_area_row(), *OTHER]}, AreaSpecs())
    assert cql is not None and cql["op"] == "and"
    assert is_area_node(cql["args"][0])
    assert cql["args"][1]["op"] == "or"


POINT = {"type": "Point", "coordinates": [1, 2]}


def test_a_region_alone_is_the_area_too_and_holds_under_or() -> None:
    row = _area_row(layers=[], value=json.dumps(POINT), notes={"x": 1})
    cql = _convert({"op": "or", "expressions": [row, *OTHER]})
    region = {"op": "s_intersects", "args": [{"property": "geom"}, POINT]}
    assert cql == {
        "op": "and",
        "args": [region, {"op": "or", "args": cql["args"][1]["args"]}],
    }
    assert _convert({"op": "and", "expressions": [row]}) == region


def test_a_row_without_the_area_id_is_a_plain_row() -> None:
    row = _area_row(id="other", layers=[], value=json.dumps(POINT))
    cql = _convert({"op": "or", "expressions": [row, *OTHER]})
    assert cql is not None and cql["op"] == "or"


def test_several_area_rows_all_apply() -> None:
    areas = AreaSpecs()
    second = _area_row(layers=[{"layerId": POINTS}])
    cql = _convert({"op": "and", "expressions": [_area_row(), second]}, areas)
    assert cql is not None and cql["op"] == "and"
    assert [a["args"][1]["ref"] for a in cql["args"]] == ["area1", "area2"]
    assert areas.specs["area2"]["layers"][0]["layer_id"] == POINTS


def test_an_empty_area_row_is_no_area() -> None:
    row = _area_row(layers=[], value="")
    assert _convert({"op": "and", "expressions": [row]}) is None


def test_a_layer_without_an_id_is_refused() -> None:
    with pytest.raises(ValueError):
        _convert(
            {"op": "and", "expressions": [_area_row(layers=[{"name": "x"}])]},
            AreaSpecs(),
        )


FORGED = {
    "op": "s_intersects",
    "args": [
        {"property": "geom"},
        {"type": "AreaLayers", "layers": [{"layer_id": AREAS}]},
    ],
}


def test_an_area_node_written_by_hand_is_refused() -> None:
    with pytest.raises(ValueError):
        convert_filter_to_cql(FORGED)
    with pytest.raises(ValueError):
        split_area_nodes(FORGED)
    with pytest.raises(ValueError):
        split_area_nodes({"op": "and", "args": [FORGED, {"op": "=", "args": [1, 1]}]})
    with pytest.raises(ValueError):
        split_area_nodes({"op": "not", "args": [FORGED]})
    assert contains_area_node({"deep": [{"x": FORGED}]}, only_forged=True)
    assert not contains_area_node(area_ref_node("area1"), only_forged=True)


def test_an_area_reference_under_or_is_refused() -> None:
    node = area_ref_node("area1")
    with pytest.raises(ValueError):
        split_area_nodes({"op": "or", "args": [node, {"op": "=", "args": [1, 1]}]})
    with pytest.raises(ValueError):
        split_area_nodes({"op": "not", "args": [node]})


def test_the_runner_hands_the_specs_to_the_jobs_not_the_filter() -> None:
    areas = AreaSpecs()
    nodes = [
        {
            "id": "d",
            "data": {
                "type": "dataset",
                "layerId": POINTS,
                "filter": {"op": "and", "expressions": [_area_row()]},
            },
        }
    ]
    out = dataset_filters_as_cql(nodes, USER, areas=areas)
    assert out[0]["data"]["filter"] == area_ref_node("area1")
    inputs = add_run_context(
        {"area_filters": {"area1": "from the step settings"}},
        {"id": "n"},
        user_id=USER,
        project_id="p",
        folder_id="f",
        workflow_id="w",
        areas=areas,
    )
    assert inputs["area_filters"] == areas.specs
    plain = add_run_context(
        {"area_filters": {"x": 1}},
        {"id": "n"},
        user_id=USER,
        project_id="p",
        folder_id="f",
        workflow_id="w",
    )
    assert plain["area_filters"] is None


def test_layer_refs_and_current_ids() -> None:
    filter_ = {"op": "and", "expressions": [_area_row()]}
    node = {
        "id": "d",
        "type": "dataset",
        "data": {
            "type": "dataset",
            "layerId": POINTS,
            "projectLayerId": 7,
            "filter": filter_,
        },
    }
    assert layer_refs(filter_)[0]["layerId"] == AREAS
    assert project_layer_ids([node]) == [7, 5]
    before = copy.deepcopy(node)
    out = with_current_layer_ids([node], {5: "new-area"})[0]
    assert out["data"]["filter"]["expressions"][0]["layers"][0]["layerId"] == "new-area"
    assert out["data"]["layerId"] == POINTS
    assert node == before
    # An entry the project no longer knows keeps the saved layer id.
    kept = with_current_layer_ids([node], {})[0]
    assert kept["data"]["filter"]["expressions"][0]["layers"][0]["layerId"] == AREAS


def _square(x: float, y: float, size: float = 1.0) -> str:
    return (
        f"ST_GeomFromText('POLYGON(({x} {y},{x + size} {y},{x + size} {y + size},"
        f"{x} {y + size},{x} {y}))')"
    )


class _Runner(BaseToolRunner):
    """The base class on in-memory DuckDB; layers are the tables of TABLES."""

    exports: list[str]

    def _get_duckdb_connection(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        con.execute("INSTALL spatial; LOAD spatial;")
        return con

    def get_layer_owner_id_sync(self, layer_id: str) -> str | None:
        return USER

    def resolve_layer_table_path(self, layer_id: str) -> str:
        return TABLES[layer_id]

    def _ensure_area_layer_readable(self, layer_id: str, user_id: str) -> None:
        pass

    def process(self, params: Any, temp_dir: Path) -> Any:  # not exercised
        raise NotImplementedError


def _runner(polygons: str, points: str) -> _Runner:
    runner = _Runner()
    runner.duckdb_con.execute(
        f"CREATE TABLE layer_areas AS SELECT * FROM (VALUES {polygons}) "
        "t(id, name, geometry)"
    )
    runner.duckdb_con.execute(
        f"CREATE TABLE layer_points AS SELECT * FROM (VALUES {points}) "
        "t(id, kind, geometry)"
    )
    return runner


def _ids(runner: _Runner, path: str) -> list[int]:
    rows = runner.duckdb_con.execute(
        f"SELECT id FROM read_parquet('{path}') ORDER BY id"
    ).fetchall()
    return [r[0] for r in rows]


def _small() -> _Runner:
    areas = f"(1, 'Mitte', {_square(0, 0)}), (2, 'Nord', {_square(10, 10)})"
    points = (
        "(1, 'a', ST_Point(0.5, 0.5)), (2, 'b', ST_Point(10.5, 10.5)), "
        "(3, 'a', ST_Point(50, 50))"
    )
    return _runner(areas, points)


def _export(runner: _Runner, *specs: dict[str, Any], rest: Any = None) -> str:
    """Export the points with each spec as an area reference of the run."""
    runner._area_specs = {f"k{n}": spec for n, spec in enumerate(specs)}
    cql: Any = {"op": "and", "args": [area_ref_node(k) for k in runner._area_specs]}
    if rest:
        cql["args"].append(rest)
    return runner.export_layer_to_parquet(POINTS, USER, cql)


def _node(*layers: dict[str, Any], geometry: dict | None = None) -> dict[str, Any]:
    return area_spec(geometry, list(layers))


def test_features_of_the_layer_are_kept() -> None:
    runner = _small()
    path = _export(runner, _node({"layer_id": AREAS, "filter": None}))
    assert _ids(runner, path) == [1, 2]


def test_the_layers_condition_limits_the_area() -> None:
    runner = _small()
    cond = {"op": "=", "args": [{"property": "name"}, "Mitte"]}
    path = _export(runner, _node({"layer_id": AREAS, "filter": cond}))
    assert _ids(runner, path) == [1]


def test_the_rest_of_the_filter_still_applies() -> None:
    runner = _small()
    rest = {"op": "=", "args": [{"property": "kind"}, "b"]}
    path = _export(runner, _node({"layer_id": AREAS, "filter": None}), rest=rest)
    assert _ids(runner, path) == [2]


def test_every_area_must_be_touched() -> None:
    runner = _small()
    mitte = {"op": "=", "args": [{"property": "name"}, "Mitte"]}
    path = _export(
        runner,
        _node({"layer_id": AREAS, "filter": None}),
        _node({"layer_id": AREAS, "filter": mitte}),
    )
    assert _ids(runner, path) == [1]


def test_a_region_geometry_joins_the_layers() -> None:
    runner = _small()
    far = {
        "type": "Polygon",
        "coordinates": [[[49, 49], [51, 49], [51, 51], [49, 51], [49, 49]]],
    }
    cond = {"op": "=", "args": [{"property": "name"}, "Mitte"]}
    path = _export(runner, _node({"layer_id": AREAS, "filter": cond}, geometry=far))
    assert _ids(runner, path) == [1, 3]
    only_region = _export(runner, _node(geometry=far))
    assert _ids(runner, only_region) == [3]


def test_a_point_touching_two_areas_is_kept_once_and_keeps_the_order() -> None:
    areas = f"(1, 'a', {_square(0, 0, 2)}), (2, 'b', {_square(1, 1, 2)})"
    points = "(5, 'k', ST_Point(1.5, 1.5)), (4, 'k', ST_Point(0.2, 0.2)), (9, 'k', ST_Point(40, 40))"
    runner = _runner(areas, points)
    path = _export(runner, _node({"layer_id": AREAS, "filter": None}))
    rows = runner.duckdb_con.execute(f"SELECT * FROM read_parquet('{path}')").fetchall()
    assert [r[0] for r in rows] == [5, 4]
    columns = runner.duckdb_con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{path}')"
    ).fetchall()
    assert [c[0] for c in columns] == ["id", "kind", "geometry"]


def test_an_area_without_features_keeps_nothing() -> None:
    runner = _small()
    cond = {"op": "=", "args": [{"property": "name"}, "Nowhere"]}
    path = _export(runner, _node({"layer_id": AREAS, "filter": cond}))
    assert _ids(runner, path) == []


def test_a_layer_without_geometry_is_not_an_area() -> None:
    runner = _small()
    runner.duckdb_con.execute("CREATE TABLE layer_flat AS SELECT 1 AS id")
    TABLES["33333333-3333-3333-3333-333333333333"] = "layer_flat"
    with pytest.raises(ValueError, match="without geometry"):
        _export(
            runner,
            _node({"layer_id": "33333333-3333-3333-3333-333333333333", "filter": None}),
        )


def test_a_geometry_column_with_a_quote_in_its_name_works() -> None:
    runner = _runner(f"(1, 'a', {_square(0, 0)})", "(1, 'k', ST_Point(0.5, 0.5))")
    runner.duckdb_con.execute(
        'ALTER TABLE layer_points RENAME COLUMN geometry TO "ge""om"'
    )
    path = _export(runner, _node({"layer_id": AREAS, "filter": None}))
    assert _ids(runner, path) == [1]


def test_a_reference_the_run_does_not_know_is_refused() -> None:
    runner = _small()
    runner._area_specs = {}
    with pytest.raises(ValueError, match="not known"):
        runner.export_layer_to_parquet(POINTS, USER, area_ref_node("area1"))


def test_a_node_written_by_hand_is_refused_by_the_export() -> None:
    runner = _small()
    runner._area_specs = {"area1": _node({"layer_id": AREAS, "filter": None})}
    with pytest.raises(ValueError):
        runner.export_layer_to_parquet(POINTS, USER, FORGED)


class _Db:
    def __init__(self, allowed: set[str]) -> None:
        self.allowed = allowed
        self.asked: list[tuple[str, str, str, str]] = []

    async def user_can(self, kind: str, resource: str, user: str, action: str) -> bool:
        self.asked.append((kind, resource, user, action))
        return resource in self.allowed


def test_an_area_layer_the_user_may_not_read_is_refused_at_run_time() -> None:
    runner = _small()
    del _Runner._ensure_area_layer_readable
    try:
        runner.db_service = _Db(set())  # type: ignore[assignment]
        with pytest.raises(ValueError, match="not available to you"):
            _export(runner, _node({"layer_id": AREAS, "filter": None}))
        db = _Db({AREAS})
        runner.db_service = db  # type: ignore[assignment]
        path = _export(runner, _node({"layer_id": AREAS, "filter": None}))
        assert _ids(runner, path) == [1, 2]
        assert db.asked == [("layer", AREAS, USER, "read")]
        # Not a dataset id, or no database to ask: refused too.
        with pytest.raises(ValueError, match="dataset"):
            _export(runner, _node({"layer_id": "../x", "filter": None}))
        runner.db_service = None
        with pytest.raises(ValueError, match="cannot be checked"):
            runner._ensure_area_layer_readable(AREAS, USER)
    finally:
        _Runner._ensure_area_layer_readable = lambda self, layer_id, user_id: None  # type: ignore[method-assign,assignment]


def test_an_area_layer_is_exported_once_and_the_files_are_deleted() -> None:
    runner = _small()
    exported: list[str] = []
    original = runner.export_layer_to_parquet

    def counting(layer_id: str, user_id: str, cql: Any = None) -> str:
        path = original(layer_id, user_id, cql)
        if layer_id == AREAS:
            exported.append(path)
        return path

    runner.export_layer_to_parquet = counting  # type: ignore[method-assign]
    spec = _node({"layer_id": AREAS, "filter": None})
    first = _export(runner, spec)
    second = _export(runner, spec)
    assert len(exported) == 1
    assert Path(exported[0]).exists()
    # The unfiltered points are an intermediate and gone; the result stays.
    assert Path(first).exists() and Path(second).exists()
    runner._drop_area_exports()
    assert not Path(exported[0]).exists()
    assert not runner._area_exports


def test_the_run_wrapper_takes_the_specs_from_the_job() -> None:
    seen: dict[str, Any] = {}

    class _Params:
        area_filters = {"area1": {"geometry": None, "layers": []}}

    class _Tool(_Runner):
        def run(self, params: Any) -> dict[str, Any]:  # type: ignore[override]
            seen.update(self._area_specs)
            return {}

    _Tool().run(_Params())
    assert "area1" in seen


def _big_runner() -> _Runner:
    n = 3000
    side = 60
    areas = ", ".join(
        f"({i}, 'p{i}', {_square((i % side) * 2.0, (i // side) * 2.0)})"
        for i in range(n)
    )
    points = (
        "SELECT i AS id, 'k' AS kind, ST_Point((i % 120) + 0.5, (i // 120) + 0.5) AS geometry "
        "FROM range(20000) t(i)"
    )
    runner = _Runner()
    runner.duckdb_con.execute(
        f"CREATE TABLE layer_areas AS SELECT * FROM (VALUES {areas}) t(id, name, geometry)"
    )
    runner.duckdb_con.execute(f"CREATE TABLE layer_points AS {points}")
    return runner


def test_a_large_area_runs_as_a_spatial_join() -> None:
    runner = _big_runner()
    started = time.monotonic()
    path = _export(runner, _node({"layer_id": AREAS, "filter": None}))
    # A nested loop over every pair takes minutes here; the join, well under.
    assert time.monotonic() - started < 30
    inside = runner.duckdb_con.execute(
        "SELECT count(*) FROM layer_points p WHERE EXISTS "
        "(SELECT 1 FROM layer_areas a WHERE ST_Intersects(p.geometry, a.geometry))"
    ).fetchone()
    assert inside is not None
    assert len(_ids(runner, path)) == inside[0] > 0


def test_the_query_plans_as_a_spatial_join() -> None:
    runner = _big_runner()
    plans: list[str] = []
    original = runner._execute_with_retry

    def spy(label: str, sql: str, params: Any = None) -> Any:
        if label == "keep rows in area":
            # The select inside COPY (...) TO, planned before the files go.
            select = sql[len("COPY (") : sql.index(" TO '")].rstrip()[:-1]
            plans.append(
                "\n".join(
                    str(r[1])
                    for r in runner.duckdb_con.execute("EXPLAIN " + select).fetchall()
                )
            )
        return original(label, sql, params)

    runner._execute_with_retry = spy  # type: ignore[method-assign]
    _export(runner, _node({"layer_id": AREAS, "filter": None}))
    assert plans and "SPATIAL_JOIN" in plans[0]
    assert "BLOCKWISE_NL_JOIN" not in plans[0]


def test_an_if_step_over_an_area_filtered_dataset_says_why_it_cannot_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goatlib.tools import if_node

    monkeypatch.setattr(
        if_node, "layer_field_types", lambda layer, user: {"a": "string"}
    )
    with pytest.raises(ValueError, match="area of other layers"):
        if_node.execute_if_node(
            {"id": "if", "data": {"mode": "custom", "customExpression": ""}},
            POINTS,
            USER,
            {},
            upstream_filter=area_ref_node("area1"),
        )


def test_starting_points_filtered_by_an_area_go_through_the_exporter() -> None:
    from goatlib.tools.catchment_area import CatchmentAreaToolRunner as Runner

    class _Starting(Runner, _Runner):  # type: ignore[misc]
        pass

    runner = _Starting()
    runner.duckdb_con.execute(
        f"CREATE TABLE layer_areas AS SELECT * FROM (VALUES (1, 'a', {_square(0, 0)})) t(id, name, geometry)"
    )
    runner.duckdb_con.execute(
        "CREATE TABLE layer_points AS SELECT * FROM (VALUES (1, 'k', ST_Point(0.5, 0.5)), "
        "(2, 'k', ST_Point(30, 30))) t(id, kind, geometry)"
    )
    runner._area_specs = {"area1": _node({"layer_id": AREAS, "filter": None})}
    lat, lon = runner._extract_coordinates_from_layer(
        POINTS, USER, cql_filter=area_ref_node("area1")
    )
    assert (lat, lon) == ([0.5], [0.5])


def test_a_text_filter_is_left_alone_unless_it_holds_a_node() -> None:
    assert split_area_nodes('{"op": "=", "args": []}') == (
        '{"op": "=", "args": []}',
        [],
    )
    with pytest.raises(ValueError):
        split_area_nodes(json.dumps(FORGED))


def test_a_node_in_the_json_text_of_a_spatial_row_is_found() -> None:
    row = {"id": "x", "type": "spatial", "value": json.dumps(FORGED["args"][1])}
    assert contains_area_node({"expressions": [row]})
    assert not contains_area_node({"expressions": [{"value": "AreaLayers"}]})


def test_a_step_with_an_area_layer_not_chosen_stops_the_run() -> None:
    from goatlib.tools.workflow_runner import AreaFilterError

    ref = {"name": "Districts", "unresolved": True}
    nodes = [
        {
            "id": "d",
            "data": {
                "type": "dataset",
                "label": "Schools",
                "layerId": POINTS,
                "filter": {
                    "op": "and",
                    "expressions": [_area_row(layers=[ref])],
                },
            },
        }
    ]
    with pytest.raises(AreaFilterError, match="Schools: An area layer is not chosen"):
        dataset_filters_as_cql(nodes, USER, areas=AreaSpecs())


def test_a_temp_step_file_without_a_filter_is_not_deleted() -> None:
    runner = _small()
    step = runner.export_layer_to_parquet(POINTS, USER)  # stands in as the step file
    runner._export_temp_layer_to_parquet = lambda *a, **k: step  # type: ignore[method-assign]
    runner._area_specs = {"k": _node({"layer_id": AREAS, "filter": None})}
    result = runner.export_layer_to_parquet("wf:node:file", USER, area_ref_node("k"))
    assert Path(step).exists()
    assert Path(result).exists() and result != step


def test_the_intermediate_file_goes_when_the_area_cannot_be_applied() -> None:
    runner = _small()
    runner.duckdb_con.execute("CREATE TABLE layer_flat AS SELECT 1 AS id")
    flat = "33333333-3333-3333-3333-333333333333"
    TABLES[flat] = "layer_flat"
    made: list[str] = []
    original = runner.export_layer_to_parquet

    def spy(layer_id: str, user_id: str, cql: Any = None) -> str:
        path = original(layer_id, user_id, cql)
        if layer_id == POINTS:
            made.append(path)
        return path

    runner.export_layer_to_parquet = spy  # type: ignore[method-assign]
    runner._area_specs = {"k": _node({"layer_id": flat, "filter": None})}
    rest = {"op": "=", "args": [{"property": "kind"}, "a"]}
    cql = {"op": "and", "args": [area_ref_node("k"), rest]}
    with pytest.raises(ValueError, match="without geometry"):
        spy(POINTS, USER, cql)
    assert made and not Path(made[-1]).exists()
