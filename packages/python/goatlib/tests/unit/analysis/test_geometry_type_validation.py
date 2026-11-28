"""The geometry check of an input layer reads every geometry type the layer
holds: each one must be accepted. Empty and missing geometries hold no type."""

from collections.abc import Iterator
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
from goatlib.analysis.schemas.base import (
    ALL_GEOMETRY_TYPES,
    POLYGON_TYPES,
    FieldStatistic,
    GeometryType,
)
from goatlib.io.config import parquet_copy_options

POINT_TYPES = [GeometryType.point, GeometryType.multipoint]


@pytest.fixture
def tool() -> Iterator[AnalysisTool]:
    tool = AnalysisTool()
    try:
        yield tool
    finally:
        tool.cleanup()


def _layer(tool: AnalysisTool, *wkts: str | None) -> str:
    """A table `layer` with one geometry per WKT, in this order (None for a
    missing geometry)."""
    values = ", ".join(
        "(NULL::GEOMETRY)" if wkt is None else f"(ST_GeomFromText('{wkt}'))"
        for wkt in wkts
    )
    tool.con.execute(
        f"CREATE OR REPLACE TABLE layer AS SELECT * FROM (VALUES {values}) t(geom)"
    )
    return "layer"


SQUARE = "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))"
TWO_SQUARES = "MULTIPOLYGON(((0 0, 1 0, 1 1, 0 1, 0 0)), ((2 0, 3 0, 3 1, 2 1, 2 0)))"


@pytest.mark.parametrize(
    "wkts",
    [
        (SQUARE, "POINT(5 5)"),
        ("POINT(5 5)", SQUARE),
        (SQUARE, SQUARE, SQUARE, "POINT(5 5)"),
    ],
)
def test_a_layer_of_polygons_and_points_is_refused_for_polygons(
    tool: AnalysisTool, wkts: tuple[str, ...]
) -> None:
    """Whichever geometry the layer holds first: a point among polygons is
    found."""
    with pytest.raises(ValueError) as raised:
        tool.validate_geometry_types(_layer(tool, *wkts), "geom", POLYGON_TYPES, "area")
    message = str(raised.value)
    assert message == (
        "Invalid geometry types found in area. Found: POINT. "
        "Accepted: POLYGON, MULTIPOLYGON"
    )


def test_every_type_not_accepted_is_named_once(tool: AnalysisTool) -> None:
    layer = _layer(
        tool, "POINT(5 5)", SQUARE, "LINESTRING(0 0, 1 1)", "POINT(6 6)", SQUARE
    )
    with pytest.raises(ValueError, match=r"Found: LINESTRING, POINT\. "):
        tool.validate_geometry_types(layer, "geom", POLYGON_TYPES, "source")


def test_single_and_multi_polygons_together_pass(tool: AnalysisTool) -> None:
    layer = _layer(tool, SQUARE, TWO_SQUARES, SQUARE)
    tool.validate_geometry_types(layer, "geom", POLYGON_TYPES, "area")


def test_empty_and_missing_geometries_hold_no_type(tool: AnalysisTool) -> None:
    """An empty point or polygon among points, or a missing geometry, is no
    geometry type of the layer."""
    layer = _layer(tool, "POINT(1 1)", "POLYGON EMPTY", None, "POINT EMPTY")
    tool.validate_geometry_types(layer, "geom", POINT_TYPES, "source")


def test_a_layer_of_only_empty_geometries_passes(tool: AnalysisTool) -> None:
    """It holds no geometry type that could be refused; the tool then finds
    nothing in it."""
    layer = _layer(tool, "POLYGON EMPTY", "POINT EMPTY", None)
    tool.validate_geometry_types(layer, "geom", POINT_TYPES, "source")


#: A polygon with a spike, as ST_MakeValid leaves it.
SPIKED = (
    "GEOMETRYCOLLECTION(POLYGON((0 0, 2 0, 2 2, 0 2, 0 0)), LINESTRING(0 0, -1 -1))"
)
#: The polygon of `SPIKED` without its spike.
SQUARE2 = "POLYGON((0 0, 2 0, 2 2, 0 2, 0 0))"
LINES = "GEOMETRYCOLLECTION(LINESTRING(0 0, 1 1), POINT(3 3))"


@pytest.mark.parametrize(
    "accepted", [POLYGON_TYPES, ALL_GEOMETRY_TYPES], ids=["polygons", "all"]
)
def test_a_collection_with_polygon_parts_counts_as_a_polygon(
    tool: AnalysisTool, accepted: list[GeometryType]
) -> None:
    """Its polygon parts are its highest dimension: it passes wherever
    polygons do, also nested and beside an empty polygon part."""
    layer = _layer(
        tool,
        SQUARE,
        SPIKED,
        "GEOMETRYCOLLECTION(GEOMETRYCOLLECTION(POLYGON((0 0, 1 0, 1 1, 0 0))), POINT(1 1))",
        "GEOMETRYCOLLECTION EMPTY",
    )
    tool.validate_geometry_types(layer, "geom", accepted, "area")


def test_a_collection_of_lines_is_refused_where_only_polygons_are_accepted(
    tool: AnalysisTool,
) -> None:
    """Lines are its highest dimension, beside an empty polygon part too. The
    message names the collection and the kind it counts as."""
    layer = _layer(
        tool,
        SQUARE,
        LINES,
        "GEOMETRYCOLLECTION(POLYGON EMPTY, LINESTRING(0 0, 1 1))",
    )
    with pytest.raises(ValueError) as raised:
        tool.validate_geometry_types(layer, "geom", POLYGON_TYPES, "area")
    assert str(raised.value) == (
        "Invalid geometry types found in area. "
        "Found: GEOMETRYCOLLECTION (MULTILINESTRING). "
        "Accepted: POLYGON, MULTIPOLYGON"
    )


def test_a_collection_of_points_counts_as_points(tool: AnalysisTool) -> None:
    layer = _layer(tool, "POINT(1 1)", "GEOMETRYCOLLECTION(POINT(1 1), POINT(2 2))")
    tool.validate_geometry_types(layer, "geom", POINT_TYPES, "source")


def _aggregate(
    tmp_path: Path, name: str, *, areas: str, points: bool, source: str
) -> list[tuple]:
    """Count and sum of the source per area, read back in area order."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")

        def write(file: str, query: str) -> str:
            path = str(tmp_path / f"{name}_{file}.parquet")
            con.execute(f"COPY ({query}) TO '{path}' {parquet_copy_options()}")
            return path

        area_path = write(
            "areas",
            f"SELECT 1 AS id, ST_GeomFromText('{areas}') AS geom "
            "UNION ALL SELECT 2, ST_MakeEnvelope(3, 0, 5, 2)",
        )
        source_path = write("source", source)
        out = str(tmp_path / f"{name}_out.parquet")
        tool, params = (
            (AggregatePointsTool(), AggregatePointsParams)
            if points
            else (AggregatePolygonTool(), AggregatePolygonParams)
        )
        try:
            tool.run(
                params(
                    source_path=source_path,
                    area_type="polygon",
                    area_layer_path=area_path,
                    column_statistics=[
                        FieldStatistic(operation="count"),
                        FieldStatistic(operation="sum", field="value"),
                    ],
                    output_path=out,
                )
            )
        finally:
            tool.cleanup()
        return con.execute(
            f"SELECT id, count, value_sum FROM '{out}' ORDER BY id"
            if points
            else f"SELECT id, count, sum_value FROM '{out}' ORDER BY id"
        ).fetchall()
    finally:
        con.close()


@pytest.mark.parametrize("points", [True, False], ids=["points", "polygons"])
def test_an_area_with_a_spike_aggregates_as_its_polygon(
    tmp_path: Path, points: bool
) -> None:
    """Areas as a catchment leaves them: a polygon with a spike is a
    collection, and the aggregation counts in it as in the plain polygon."""
    source = (
        "SELECT 1.0 AS value, ST_Point(1, 1) AS geom "
        "UNION ALL SELECT 2.0, ST_Point(4, 1) UNION ALL SELECT 3.0, ST_Point(1.5, 1.5)"
        if points
        else "SELECT 10.0 AS value, ST_MakeEnvelope(0.5, 0.5, 1.5, 1.5) AS geom "
        "UNION ALL SELECT 20.0, ST_MakeEnvelope(3.5, 0.5, 4.5, 1.5)"
    )
    spiked = _aggregate(tmp_path, "spiked", areas=SPIKED, points=points, source=source)
    plain = _aggregate(tmp_path, "plain", areas=SQUARE2, points=points, source=source)
    assert spiked == plain
    assert spiked[0][1] == (2 if points else 1)
