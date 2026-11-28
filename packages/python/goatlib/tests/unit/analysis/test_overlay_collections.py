"""Overlay tools on a polygon layer that holds geometry collections.

ST_MakeValid leaves a polygon with a spike as a GEOMETRYCOLLECTION of the
polygon and a line, as in catchment results. Such a row counts as a polygon
(`validate_geometry_types`), and a tool overlays its polygon part: it keeps
its area wherever it lies in the layer, and no collection is written.
"""

from pathlib import Path

import duckdb
import pytest
from goatlib.analysis.core.base import AnalysisTool
from goatlib.analysis.geoprocessing.centroid import CentroidTool
from goatlib.analysis.geoprocessing.clip import ClipTool
from goatlib.analysis.geoprocessing.difference import DifferenceTool
from goatlib.analysis.geoprocessing.dissolve import DissolveTool
from goatlib.analysis.geoprocessing.intersection import IntersectionTool
from goatlib.analysis.geoprocessing.union import UnionTool
from goatlib.analysis.schemas.geoprocessing import (
    CentroidParams,
    ClipParams,
    DifferenceParams,
    DissolveParams,
    IntersectionParams,
    UnionParams,
)
from goatlib.io.config import parquet_copy_options

#: A square of area 4 with a spike.
SPIKED = (
    "GEOMETRYCOLLECTION(POLYGON((0 0, 2 0, 2 2, 0 2, 0 0)), LINESTRING(0 0, -1 -1))"
)
#: A rectangle of area 2.
PLAIN = "POLYGON((3 0, 5 0, 5 1, 3 1, 3 0))"
#: Far from both: an overlay that takes nothing away and adds area 1.
FAR = "POLYGON((10 0, 11 0, 11 1, 10 1, 10 0))"
#: Around both.
AROUND = "POLYGON((-5 -5, 20 -5, 20 5, -5 5, -5 -5))"


def _write(con: duckdb.DuckDBPyConnection, path: Path, *wkts: str) -> str:
    values = ", ".join(f"({i}, '{wkt}')" for i, wkt in enumerate(wkts, start=1))
    con.execute(f"""
        COPY (
            SELECT id, ST_GeomFromText(wkt) AS geometry
            FROM (VALUES {values}) t(id, wkt)
        ) TO '{path}' {parquet_copy_options()}
    """)
    return str(path)


def _layers(tmp_path: Path, spiked_first: bool) -> dict[str, str]:
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        rows = (SPIKED, PLAIN) if spiked_first else (PLAIN, SPIKED)
        return {
            "input": _write(con, tmp_path / "input.parquet", *rows),
            "far": _write(con, tmp_path / "far.parquet", FAR),
            "around": _write(con, tmp_path / "around.parquet", AROUND),
            "spiked overlay": _write(
                con,
                tmp_path / "spiked_overlay.parquet",
                *((SPIKED, FAR) if spiked_first else (FAR, SPIKED)),
            ),
            "square and rectangle": _write(
                con,
                tmp_path / "square_and_rectangle.parquet",
                "POLYGON((0 0, 2 0, 2 2, 0 2, 0 0))",
                PLAIN,
            ),
        }
    finally:
        con.close()


def _result(path: str) -> tuple[int, float, set[str]]:
    """Rows, total area and geometry types of a result."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        rows, area = con.execute(
            f"SELECT count(*), sum(ST_Area(geometry)) FROM read_parquet('{path}')"
        ).fetchone()
        types = {
            str(row[0])
            for row in con.execute(
                "SELECT DISTINCT CAST(ST_GeometryType(geometry) AS VARCHAR) "
                f"FROM read_parquet('{path}')"
            ).fetchall()
        }
        return rows, area, types
    finally:
        con.close()


def _run(tool: AnalysisTool, params: object) -> str:
    try:
        [(path, _)] = tool.run(params)
    finally:
        tool.cleanup()
    return str(path)


#: name -> (tool, params from the layers and the output path), the total area.
CASES = {
    "erase nothing": (
        lambda layers, out: (
            DifferenceTool(),
            DifferenceParams(
                input_path=layers["input"], overlay_path=layers["far"], output_path=out
            ),
        ),
        6.0,
    ),
    "erase a spiked overlay": (
        lambda layers, out: (
            DifferenceTool(),
            DifferenceParams(
                input_path=layers["square and rectangle"],
                overlay_path=layers["spiked overlay"],
                output_path=out,
            ),
        ),
        2.0,
    ),
    "union with a far polygon": (
        lambda layers, out: (
            UnionTool(),
            UnionParams(
                input_path=layers["input"], overlay_path=layers["far"], output_path=out
            ),
        ),
        7.0,
    ),
    "union with itself": (
        lambda layers, out: (
            UnionTool(),
            UnionParams(input_path=layers["input"], output_path=out),
        ),
        6.0,
    ),
    "dissolve": (
        lambda layers, out: (
            DissolveTool(),
            DissolveParams(input_path=layers["input"], output_path=out),
        ),
        6.0,
    ),
    "clip to the area around": (
        lambda layers, out: (
            ClipTool(),
            ClipParams(
                input_path=layers["input"],
                overlay_path=layers["around"],
                output_path=out,
            ),
        ),
        6.0,
    ),
    "intersect with the area around": (
        lambda layers, out: (
            IntersectionTool(),
            IntersectionParams(
                input_path=layers["input"],
                overlay_path=layers["around"],
                output_path=out,
            ),
        ),
        6.0,
    ),
}


@pytest.mark.parametrize("spiked_first", [True, False], ids=["first", "last"])
@pytest.mark.parametrize("name", list(CASES))
def test_a_spiked_polygon_keeps_its_area_and_no_collection_is_written(
    tmp_path: Path, name: str, spiked_first: bool
) -> None:
    make, area = CASES[name]
    tool, params = make(_layers(tmp_path, spiked_first), str(tmp_path / "out.parquet"))
    _, written_area, types = _result(_run(tool, params))
    assert written_area == pytest.approx(area)
    assert types <= {"POLYGON", "MULTIPOLYGON"}, types


@pytest.mark.parametrize("spiked_first", [True, False], ids=["first", "last"])
def test_the_centroid_of_a_spiked_polygon_is_the_centre_of_its_polygon(
    tmp_path: Path, spiked_first: bool
) -> None:
    layers = _layers(tmp_path, spiked_first)
    path = _run(
        CentroidTool(),
        CentroidParams(input_path=layers["input"], output_path=str(tmp_path / "o.pq")),
    )
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        centres = con.execute(
            f"SELECT id, ST_X(geometry), ST_Y(geometry) FROM read_parquet('{path}')"
        ).fetchall()
    finally:
        con.close()
    spiked_id = 1 if spiked_first else 2
    assert {c[0]: (round(c[1], 9), round(c[2], 9)) for c in centres}[spiked_id] == (
        1.0,
        1.0,
    )
