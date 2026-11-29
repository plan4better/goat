"""Aggregate Points and Aggregate Polygons on a layer whose geometries are all
empty or missing.

Such a layer holds rows but no shape: it gives the result a layer without rows
gives, every area counted 0 and no value for the mean and the like. The spatial
join must not see it, since DuckDB's spatial join crashes the process when the
smaller of its two inputs holds no shape. A run that crashes here ends the
whole test session (exit code 139) rather than failing one test.
"""

from pathlib import Path

import duckdb
import pytest
from goatlib.analysis.core.base import AnalysisTool
from goatlib.analysis.geoanalysis.aggregate_points import AggregatePointsTool
from goatlib.analysis.geoanalysis.aggregate_polygon import AggregatePolygonTool
from goatlib.analysis.schemas.aggregate import (
    AggregatePointsParams,
    AggregatePolygonParams,
    AggregationAreaType,
)
from goatlib.analysis.schemas.base import FieldStatistic
from goatlib.io.config import parquet_copy_options

STATISTICS = [
    {"operation": "count"},
    {"operation": "sum", "field": "value"},
    {"operation": "mean", "field": "value"},
    {"operation": "max", "field": "value"},
]
#: More areas than shapeless rows, so the shapeless layer is the smaller input
#: of the spatial join.
AREAS = 20


def _write(con: duckdb.DuckDBPyConnection, query: str, path: Path) -> str:
    con.execute(f"COPY ({query}) TO '{path}' {parquet_copy_options()}")
    return str(path)


def _layers(tmp_path: Path) -> dict[str, str]:
    """Areas (squares in a row) and the shapeless and full layers to aggregate
    onto them or to aggregate them onto."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        rows = "(VALUES (1.0, 'a'), (2.0, 'b'), (3.0, 'a')) t(value, category)"
        return {
            "areas": _write(
                con,
                f"SELECT i AS id, ST_MakeEnvelope(i, 0, i + 1, 1) AS geom "
                f"FROM range({AREAS}) r(i)",
                tmp_path / "areas.parquet",
            ),
            "empty polygons": _write(
                con,
                f"SELECT *, ST_GeomFromText('POLYGON EMPTY') AS geom FROM {rows}",
                tmp_path / "empty_polygons.parquet",
            ),
            "empty and missing polygons": _write(
                con,
                f"SELECT *, CASE WHEN value = 2 THEN NULL "
                f"ELSE ST_GeomFromText('MULTIPOLYGON EMPTY') END AS geom FROM {rows}",
                tmp_path / "empty_and_missing_polygons.parquet",
            ),
            "no polygons": _write(
                con,
                f"SELECT *, ST_GeomFromText('POLYGON EMPTY') AS geom FROM {rows} "
                "WHERE false",
                tmp_path / "no_polygons.parquet",
            ),
            "empty points": _write(
                con,
                f"SELECT *, ST_GeomFromText('POINT EMPTY') AS geom FROM {rows}",
                tmp_path / "empty_points.parquet",
            ),
            "no points": _write(
                con,
                f"SELECT *, ST_GeomFromText('POINT EMPTY') AS geom FROM {rows} "
                "WHERE false",
                tmp_path / "no_points.parquet",
            ),
            "empty areas": _write(
                con,
                "SELECT i AS id, ST_GeomFromText('POLYGON EMPTY') AS geom "
                "FROM range(3) r(i)",
                tmp_path / "empty_areas.parquet",
            ),
            "points": _write(
                con,
                f"SELECT i::DOUBLE AS value, 'a' AS category, "
                f"ST_Point(i + 0.5, 0.5) AS geom FROM range({AREAS}) r(i)",
                tmp_path / "points.parquet",
            ),
            "polygons": _write(
                con,
                f"SELECT i::DOUBLE AS value, 'a' AS category, "
                f"ST_MakeEnvelope(i + 0.2, 0.2, i + 0.8, 0.8) AS geom "
                f"FROM range({AREAS}) r(i)",
                tmp_path / "polygons.parquet",
            ),
        }
    finally:
        con.close()


def _rows(path: str) -> list[tuple]:
    """The result's attribute rows in a stable order, read with SQL so a
    missing value reads None."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        return con.execute(
            f"SELECT * EXCLUDE (geometry) FROM read_parquet('{path}') ORDER BY ALL"
        ).fetchall()
    finally:
        con.close()


def _run(
    tool_class: type[AnalysisTool],
    params_class: type,
    out: Path,
    **params: object,
) -> list[tuple]:
    tool = tool_class()
    try:
        tool.run(
            params_class(
                column_statistics=[FieldStatistic(**s) for s in STATISTICS],
                output_path=str(out),
                **params,
            )
        )
    finally:
        tool.cleanup()
    return _rows(str(out))


POLYGON_RUNS = {
    "unweighted": {},
    "weighted": {"weighted_by_intersecting_area": True},
    "grouped": {"group_by_field": ["category"]},
    "weighted and grouped": {
        "weighted_by_intersecting_area": True,
        "group_by_field": ["category"],
    },
}


@pytest.mark.parametrize("source", ["empty polygons", "empty and missing polygons"])
@pytest.mark.parametrize("run", list(POLYGON_RUNS))
def test_polygons_without_a_shape_count_0_in_every_area(
    tmp_path: Path, source: str, run: str
) -> None:
    layers = _layers(tmp_path)

    def aggregate(source_layer: str, name: str) -> list[tuple]:
        return _run(
            AggregatePolygonTool,
            AggregatePolygonParams,
            tmp_path / f"{name}.parquet",
            source_path=layers[source_layer],
            area_type=AggregationAreaType.polygon,
            area_layer_path=layers["areas"],
            **POLYGON_RUNS[run],
        )

    result = aggregate(source, "shapeless")
    assert result == aggregate("no polygons", "no_rows")
    assert len(result) == AREAS
    # id, count, sum, mean, max: the first columns of every run.
    assert {row[1:5] for row in result} == {(0, 0, None, None)}


@pytest.mark.parametrize("group_by", [None, ["category"]])
def test_points_without_a_shape_count_0_in_every_area(
    tmp_path: Path, group_by: list[str] | None
) -> None:
    layers = _layers(tmp_path)

    def aggregate(source_layer: str, name: str) -> list[tuple]:
        return _run(
            AggregatePointsTool,
            AggregatePointsParams,
            tmp_path / f"{name}.parquet",
            source_path=layers[source_layer],
            area_type=AggregationAreaType.polygon,
            area_layer_path=layers["areas"],
            group_by_field=group_by,
        )

    result = aggregate("empty points", "shapeless")
    assert result == aggregate("no points", "no_rows")
    assert len(result) == AREAS
    assert {row[1:5] for row in result} == {(0, 0, None, None)}


@pytest.mark.parametrize(
    ("tool_class", "params_class", "source"),
    [
        (AggregatePolygonTool, AggregatePolygonParams, "polygons"),
        (AggregatePointsTool, AggregatePointsParams, "points"),
    ],
)
def test_areas_without_a_shape_hold_nothing(
    tmp_path: Path, tool_class: type[AnalysisTool], params_class: type, source: str
) -> None:
    """Each shapeless area stays in the result, holding no feature."""
    layers = _layers(tmp_path)
    result = _run(
        tool_class,
        params_class,
        tmp_path / "out.parquet",
        source_path=layers[source],
        area_type=AggregationAreaType.polygon,
        area_layer_path=layers["empty areas"],
    )
    assert [row[:5] for row in result] == [(i, 0, 0, None, None) for i in range(3)]


@pytest.mark.parametrize(
    ("tool_class", "params_class", "shapeless", "no_rows"),
    [
        (AggregatePolygonTool, AggregatePolygonParams, "empty polygons", "no polygons"),
        (
            AggregatePolygonTool,
            AggregatePolygonParams,
            "empty and missing polygons",
            "no polygons",
        ),
        (AggregatePointsTool, AggregatePointsParams, "empty points", "no points"),
    ],
)
@pytest.mark.parametrize("group_by", [None, ["category"]])
def test_features_without_a_shape_make_no_hexagon(
    tmp_path: Path,
    tool_class: type[AnalysisTool],
    params_class: type,
    shapeless: str,
    no_rows: str,
    group_by: list[str] | None,
) -> None:
    """A feature without a shape has no centre and so no H3 cell: the
    result holds no hexagon for it, as for a layer without rows."""
    layers = _layers(tmp_path)

    def aggregate(source_layer: str, name: str) -> list[tuple]:
        return _run(
            tool_class,
            params_class,
            tmp_path / f"{name}.parquet",
            source_path=layers[source_layer],
            area_type=AggregationAreaType.h3_grid,
            h3_resolution=6,
            group_by_field=group_by,
        )

    assert aggregate(shapeless, "shapeless") == aggregate(no_rows, "no_rows") == []
