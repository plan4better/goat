"""A heatmap's reference area whose geometries are all empty or missing covers
no grid cell: it is refused as an empty reference area, whatever the mix."""

from pathlib import Path

import duckdb
import pytest
from goatlib.analysis.accessibility.heatmap_v2 import HeatmapV2Tool
from goatlib.analysis.schemas.catchment_area_v2 import RoutingMode
from goatlib.analysis.schemas.heatmap_v2 import HeatmapV2Params
from goatlib.io.config import parquet_copy_options

AREAS = {
    "empty": "ST_GeomFromText('POLYGON EMPTY')",
    "missing": "NULL::GEOMETRY",
    "empty and missing": (
        "CASE WHEN i = 1 THEN NULL ELSE ST_GeomFromText('MULTIPOLYGON EMPTY') END"
    ),
}


@pytest.mark.parametrize("area", list(AREAS))
def test_a_reference_area_without_a_shape_is_empty(tmp_path: Path, area: str) -> None:
    path = tmp_path / "area.parquet"
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(
        f"COPY (SELECT i AS id, {AREAS[area]} AS geometry FROM range(3) r(i)) "
        f"TO '{path}' {parquet_copy_options()}"
    )
    con.close()
    params = HeatmapV2Params.model_construct(
        routing_mode=RoutingMode.walking, reference_area_path=str(path)
    )
    tool = HeatmapV2Tool()
    try:
        with pytest.raises(ValueError, match="reference area is empty or invalid"):
            tool._reference_area_cells(params)
    finally:
        tool.cleanup()
