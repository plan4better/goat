"""Tests for Parquet/GeoParquet optimization utilities.

These tests verify that the optimized Parquet writer:
1. Uses Parquet V2 format for better compression
2. Adds bbox struct columns for row group pruning (geo data)
3. Sorts data by Hilbert curve for spatial locality (geo data)
4. Produces files that DuckDB can efficiently query with bbox filters
"""

from pathlib import Path
from typing import Generator

import duckdb
import pytest
from goatlib.io.geoparquet import (
    verify_geoparquet_optimization,
    write_optimized_geoparquet,
)
from goatlib.io.spatial_order import hilbert_key


@pytest.fixture
def duckdb_con() -> Generator[duckdb.DuckDBPyConnection, None, None]:
    """Create a DuckDB connection with spatial extension."""
    con = duckdb.connect(":memory:")
    con.execute("INSTALL spatial; LOAD spatial;")
    yield con
    con.close()


@pytest.fixture
def sample_points_table(duckdb_con: duckdb.DuckDBPyConnection) -> str:
    """Create a table with random point geometries for testing."""
    duckdb_con.execute("""
        CREATE TABLE test_points AS
        SELECT
            i AS id,
            'Feature ' || i AS name,
            ST_Point(-180 + (i % 360), -90 + ((i * 7) % 180)) AS geometry
        FROM range(1000) t(i)
    """)
    return "test_points"


@pytest.fixture
def sample_polygons_table(duckdb_con: duckdb.DuckDBPyConnection) -> str:
    """Create a table with polygon geometries for testing."""
    duckdb_con.execute("""
        CREATE TABLE test_polygons AS
        SELECT
            i AS id,
            'Polygon ' || i AS name,
            ST_Buffer(ST_Point(-180 + (i % 360), -85 + ((i * 7) % 170)), 0.5) AS geometry
        FROM range(500) t(i)
    """)
    return "test_polygons"


# =====================================================================
#  BBOX COLUMN TESTS
# =====================================================================


def test_creates_file_with_bbox_column(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Optimized GeoParquet should have a bbox struct column."""
    output_path = tmp_path / "points.parquet"

    write_optimized_geoparquet(
        duckdb_con, sample_points_table, output_path, geometry_column="geometry"
    )

    assert output_path.exists()

    # Verify bbox column exists
    schema = duckdb_con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{output_path}')"
    ).fetchall()
    column_names = [row[0] for row in schema]
    assert "bbox" in column_names, "bbox column should be present"

    # Verify bbox has correct structure
    bbox_row = duckdb_con.execute(
        f"SELECT bbox FROM read_parquet('{output_path}') LIMIT 1"
    ).fetchone()
    assert bbox_row is not None
    bbox = bbox_row[0]
    assert "xmin" in bbox
    assert "ymin" in bbox
    assert "xmax" in bbox
    assert "ymax" in bbox


def test_preserves_all_original_columns(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Original columns should be preserved in output."""
    output_path = tmp_path / "points.parquet"

    write_optimized_geoparquet(duckdb_con, sample_points_table, output_path)

    schema = duckdb_con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{output_path}')"
    ).fetchall()
    column_names = [row[0] for row in schema]

    assert "id" in column_names
    assert "name" in column_names
    assert "geometry" in column_names


def test_row_count_matches(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Output should have same row count as input."""
    output_path = tmp_path / "points.parquet"

    row_count = write_optimized_geoparquet(duckdb_con, sample_points_table, output_path)

    assert row_count == 1000

    actual_count = duckdb_con.execute(
        f"SELECT COUNT(*) FROM read_parquet('{output_path}')"
    ).fetchone()[0]
    assert actual_count == 1000


def test_can_disable_bbox(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Should be able to disable bbox column."""
    output_path = tmp_path / "no_bbox.parquet"

    write_optimized_geoparquet(
        duckdb_con, sample_points_table, output_path, add_bbox=False
    )

    schema = duckdb_con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{output_path}')"
    ).fetchall()
    column_names = [row[0] for row in schema]
    assert "bbox" not in column_names


def test_can_disable_hilbert_sort(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Should be able to disable Hilbert sorting."""
    output_path = tmp_path / "no_sort.parquet"

    write_optimized_geoparquet(
        duckdb_con, sample_points_table, output_path, hilbert_sort=False
    )

    assert output_path.exists()
    count = duckdb_con.execute(
        f"SELECT COUNT(*) FROM read_parquet('{output_path}')"
    ).fetchone()[0]
    assert count == 1000


def test_handles_non_geometry_table(
    duckdb_con: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """Should handle tables without geometry column."""
    duckdb_con.execute("""
        CREATE TABLE non_spatial AS
        SELECT i AS id, 'Value ' || i AS value
        FROM range(100) t(i)
    """)

    output_path = tmp_path / "non_spatial.parquet"
    write_optimized_geoparquet(duckdb_con, "non_spatial", output_path)

    assert output_path.exists()

    schema = duckdb_con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{output_path}')"
    ).fetchall()
    column_names = [row[0] for row in schema]
    assert "bbox" not in column_names


def test_polygons_with_bbox(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_polygons_table: str,
    tmp_path: Path,
) -> None:
    """Should correctly compute bbox for polygon geometries."""
    output_path = tmp_path / "polygons.parquet"

    write_optimized_geoparquet(duckdb_con, sample_polygons_table, output_path)

    sample = duckdb_con.execute(
        f"""
        SELECT bbox.xmin, bbox.xmax, bbox.ymin, bbox.ymax
        FROM read_parquet('{output_path}') LIMIT 10
        """
    ).fetchall()

    for row in sample:
        xmin, xmax, ymin, ymax = row
        assert xmin < xmax, "Polygon bbox should have xmin < xmax"
        assert ymin < ymax, "Polygon bbox should have ymin < ymax"


# =====================================================================
#  VERIFICATION TESTS
# =====================================================================


def test_verify_detects_bbox_column(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Should detect presence of bbox column."""
    output_path = tmp_path / "with_bbox.parquet"
    write_optimized_geoparquet(duckdb_con, sample_points_table, output_path)

    result = verify_geoparquet_optimization(duckdb_con, output_path)
    assert result["has_bbox"] is True


def test_verify_detects_missing_bbox(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Should detect when bbox column is missing."""
    output_path = tmp_path / "no_bbox.parquet"
    write_optimized_geoparquet(
        duckdb_con, sample_points_table, output_path, add_bbox=False
    )

    result = verify_geoparquet_optimization(duckdb_con, output_path)
    assert result["has_bbox"] is False


# =====================================================================
#  QUERY CORRECTNESS TESTS
# =====================================================================


def test_bbox_filter_returns_correct_results(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Bbox filtering should return correct features."""
    output_path = tmp_path / "points.parquet"
    write_optimized_geoparquet(duckdb_con, sample_points_table, output_path)

    # Query with bbox filter using literal values (enables row group pruning)
    result = duckdb_con.execute(
        f"""
        SELECT COUNT(*) FROM read_parquet('{output_path}')
        WHERE bbox.xmin <= 10
          AND bbox.xmax >= 0
          AND bbox.ymin <= 10
          AND bbox.ymax >= 0
        """
    ).fetchone()[0]

    # Verify result matches ST_Intersects query
    expected = duckdb_con.execute(
        f"""
        SELECT COUNT(*) FROM read_parquet('{output_path}')
        WHERE ST_Intersects(geometry, ST_MakeEnvelope(0, 0, 10, 10))
        """
    ).fetchone()[0]

    assert result == expected


def test_uses_parquet_v2_encoding(
    duckdb_con: duckdb.DuckDBPyConnection,
    sample_points_table: str,
    tmp_path: Path,
) -> None:
    """Test that output uses Parquet V2 encoding for better compression."""
    import pyarrow.parquet as pq

    output_path = tmp_path / "points.parquet"
    write_optimized_geoparquet(duckdb_con, sample_points_table, output_path)

    # Check that V2 encodings are used (DELTA_BINARY_PACKED for integers)
    pf = pq.ParquetFile(output_path)
    rg = pf.metadata.row_group(0)

    # Find the 'id' column (integer) and check its encoding
    id_col_idx = None
    for i in range(pf.metadata.num_columns):
        if pf.schema_arrow.field(i).name == "id":
            id_col_idx = i
            break

    assert id_col_idx is not None, "Could not find 'id' column"

    # V2 uses DELTA_BINARY_PACKED for integers instead of PLAIN
    col = rg.column(id_col_idx)
    encodings = col.encodings
    assert "DELTA_BINARY_PACKED" in encodings, f"Expected V2 encoding, got: {encodings}"


def test_row_groups_are_spatially_compact(
    duckdb_con: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """Each row group holds points from a small part of the map, so a spatial
    query skips the others (ST_Hilbert without a box did not do that)."""
    from fixtures.spatial_spread import SCATTERED_POINTS, block_spread

    duckdb_con.execute(f"CREATE TABLE scattered AS {SCATTERED_POINTS}")
    output_path = tmp_path / "scattered.parquet"

    write_optimized_geoparquet(duckdb_con, "scattered", output_path, row_group_size=500)

    spread = block_spread(
        duckdb_con,
        f"SELECT file_row_number AS pos, geometry "
        f"FROM read_parquet('{output_path}', file_row_number=true)",
        block=500,
    )
    assert spread < 0.1


def test_large_geometries_fill_row_groups_by_bytes(
    duckdb_con: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """Long lines, as a city's shape lines are: the writer holds a row group in
    memory, so it caps them by bytes (PARQUET_ROW_GROUP_BYTES), not only by
    rows, and keeps them in Hilbert order. DuckDB fills row groups 2,048 rows
    at a time, so it takes more rows than that to split."""
    out = tmp_path / "lines.parquet"
    # 5,000 lines of 1,500 points (about 24 kB each): a 2,048-row batch is
    # about 49 MB, over the cap.
    write_optimized_geoparquet(
        duckdb_con,
        """SELECT i AS id, ST_MakeLine(list(ST_Point(i * 0.001 + k * 1e-7, k * 1e-7)
                                         ORDER BY k)) AS geometry
           FROM range(5000) a(i), range(1500) b(k) GROUP BY i""",
        out,
    )
    groups = duckdb_con.execute(
        f"SELECT count(DISTINCT row_group_id) FROM parquet_metadata('{out}')"
    ).fetchone()[0]
    assert groups > 1
    # Still in Hilbert order: the key never falls from one row to the next,
    # in the file's order (the key's extent subquery is a join, which keeps
    # no order of its own).
    relation = f"read_parquet('{out}', file_row_number = true)"
    keys = duckdb_con.execute(
        f"SELECT {hilbert_key('geometry', relation)} FROM {relation} "
        "ORDER BY file_row_number"
    ).fetchall()
    assert all(a[0] <= b[0] for a, b in zip(keys, keys[1:]))
