"""The type Aggregate Points and Aggregate Polygons predict for a statistic is
the type the run writes, onto polygons and onto H3 cells, weighted or not. A
minimum or maximum keeps its field's type (a text, a date, a whole number);
the API and a workflow can ask for one of a field of any type. The plain sum
of a decimal field stays a decimal."""

from pathlib import Path

import duckdb
import pytest
from goatlib.analysis.core.base import AnalysisTool
from goatlib.analysis.geoanalysis.aggregate_points import AggregatePointsTool
from goatlib.analysis.geoanalysis.aggregate_polygon import AggregatePolygonTool
from goatlib.analysis.schemas.aggregate import (
    AggregatePointsParams,
    AggregatePolygonParams,
)
from goatlib.analysis.schemas.base import FieldStatistic
from goatlib.io.config import parquet_copy_options
from goatlib.tools.aggregate_points import AggregatePointsToolRunner
from goatlib.tools.aggregate_polygon import AggregatePolygonToolRunner

SOURCE_TYPES = {
    "amount": "INTEGER",
    "label": "VARCHAR",
    "day": "DATE",
    "share": "DECIMAL(10,2)",
}
STATISTICS = [
    {"operation": operation, "field": field, "result_name": f"{operation}_of_{field}"}
    for field in SOURCE_TYPES
    for operation in ("min", "max")
]
STATISTICS += [{"operation": "count"}] + [
    {"operation": operation, "field": field, "result_name": f"{operation}_of_{field}"}
    for field in ("amount", "share")
    for operation in ("sum", "mean", "standard_deviation")
]


def _inputs(tmp_path: Path, shape: str) -> tuple[str, str]:
    """One area holding two source features of each kind."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        areas = str(tmp_path / "areas.parquet")
        sources = str(tmp_path / "sources.parquet")
        con.execute(
            "COPY (SELECT 1 AS id, ST_MakeEnvelope(0, 0, 1, 1) AS geom) "
            f"TO '{areas}' {parquet_copy_options()}"
        )
        con.execute(f"""
            COPY (
                SELECT amount, label, day, share::DECIMAL(10, 2) AS share,
                    {shape} AS geom
                FROM (VALUES
                    (3, 'b', DATE '2026-01-02', 1.25, 0.2),
                    (5, 'a', DATE '2026-03-04', 2.5, 0.6)
                ) t(amount, label, day, share, x)
            ) TO '{sources}' {parquet_copy_options()}
        """)
        return areas, sources
    finally:
        con.close()


POINTS = (AggregatePointsTool, AggregatePointsParams, AggregatePointsToolRunner)
POLYGONS = (AggregatePolygonTool, AggregatePolygonParams, AggregatePolygonToolRunner)
SHAPES = {
    AggregatePointsTool: "ST_Point(x, x)",
    AggregatePolygonTool: "ST_MakeEnvelope(x, x, x + 0.1, x + 0.1)",
}
#: Every way to run each tool: onto polygons or H3 cells, grouped or not, and
#: Aggregate Polygons weighted onto polygons.
MODES = {
    "points onto polygons": (*POINTS, {"area_type": "polygon"}),
    "points onto polygons, grouped": (
        *POINTS,
        {"area_type": "polygon", "group_by_field": ["label"]},
    ),
    "points onto cells": (*POINTS, {"area_type": "h3_grid", "h3_resolution": 6}),
    "polygons onto polygons": (*POLYGONS, {"area_type": "polygon"}),
    "polygons onto polygons, weighted": (
        *POLYGONS,
        {"area_type": "polygon", "weighted_by_intersecting_area": True},
    ),
    "polygons onto polygons, weighted and grouped": (
        *POLYGONS,
        {
            "area_type": "polygon",
            "weighted_by_intersecting_area": True,
            "group_by_field": ["label"],
        },
    ),
    "polygons onto cells": (*POLYGONS, {"area_type": "h3_grid", "h3_resolution": 6}),
}


@pytest.mark.parametrize("mode", list(MODES))
def test_a_statistic_is_predicted_in_the_type_the_run_writes(
    tmp_path: Path, mode: str
) -> None:
    tool_class, params_class, runner, settings = MODES[mode]
    areas, sources = _inputs(tmp_path, SHAPES[tool_class])
    output_path = str(tmp_path / "out.parquet")
    on_polygons = settings["area_type"] == "polygon"
    tool: AnalysisTool = tool_class()
    try:
        tool.run(
            params_class(
                source_path=sources,
                area_layer_path=areas if on_polygons else None,
                column_statistics=[FieldStatistic(**s) for s in STATISTICS],
                output_path=output_path,
                **settings,
            )
        )
    finally:
        tool.cleanup()
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial;")
        written = {
            name: dtype
            for name, dtype, *_ in con.execute(
                f"DESCRIBE SELECT * FROM '{output_path}'"
            ).fetchall()
        }
    finally:
        con.close()
    predicted = runner.predict_output_schema(
        {
            "source_layer_id": SOURCE_TYPES,
            "area_layer_id": {"id": "INTEGER", "geometry": "GEOMETRY"},
        },
        {**settings, "column_statistics": STATISTICS},
    )

    statistics = [s.get("result_name", "count") for s in STATISTICS]
    assert {name: predicted[name] for name in statistics} == {
        name: written[name] for name in statistics
    }
    assert predicted["min_of_label"] == "VARCHAR"
    assert predicted["max_of_day"] == "DATE"
    assert predicted["min_of_amount"] == "INTEGER"
    assert predicted["mean_of_amount"] == "DOUBLE"
    weighted = settings.get("weighted_by_intersecting_area", False)
    assert predicted["sum_of_share"] == ("DOUBLE" if weighted else "DECIMAL(38,2)")


def test_a_field_of_no_known_type_is_predicted_as_a_number() -> None:
    """Without the source layer's schema, a minimum or maximum is predicted
    as a DOUBLE."""
    predicted = AggregatePointsToolRunner.predict_output_schema(
        {}, {"area_type": "polygon", "column_statistics": STATISTICS}
    )
    assert predicted["min_of_label"] == "DOUBLE"
