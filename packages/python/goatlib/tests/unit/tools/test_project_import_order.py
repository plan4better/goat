"""An imported layer keeps the archive's row order and gets its bounding boxes.

A project export writes each layer's rows in the lake's order, a Hilbert curve
over the layer (`goatlib.io.spatial_order`), so nearby rows share row groups
and a tile reads only its own. The import writes them back in that order, on
one thread: a DuckLake insert on several threads scrambles them, and every
tile of the imported layer then reads the whole table. geoapi picks a tile's
row groups by the rows' `bbox`, which the import computes from the geometry:
an archive may come without one.
"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import duckdb
import pytest
from goatlib.io.spatial_order import hilbert_key
from goatlib.io.sql import sql_literal
from goatlib.tools.project_import import ProjectImportRunner
from goatlib.utils.layer import layer_table_path

LAYER = "33333333-3333-3333-3333-333333333333"

# Spread over Germany, in no spatial order.
POINT = (
    "ST_Point(5.8 + (i * 7919 % 10007) / 10007.0 * 9.3, "
    "47.2 + (i * 104729 % 10009) / 10009.0 * 7.9)"
)


@pytest.fixture
def lake(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    """A DuckLake on files, as the runner's connection attaches one."""
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL ducklake; LOAD ducklake;")
    data = tmp_path / "lake"
    data.mkdir()
    con.execute(
        f"ATTACH {sql_literal('ducklake:' + str(tmp_path / 'meta.ducklake'))} "
        f"AS lake (DATA_PATH {sql_literal(data)})"
    )
    yield con
    con.close()


def _archived_layer(tmp_path: Path, rows: int) -> Path:
    """A layer's data.parquet as the export writes it: in Hilbert order, in
    several row groups."""
    path = tmp_path / "data.parquet"
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial;")
        points = f"(SELECT i AS id, {POINT} AS geometry FROM range({rows}) r(i)) p"
        con.execute(
            f"COPY (SELECT * FROM {points} ORDER BY {hilbert_key('geometry', points)}) "
            f"TO {sql_literal(path)} (FORMAT PARQUET, ROW_GROUP_SIZE 50000)"
        )
    return path


def test_an_imported_layer_keeps_the_archives_order(
    tmp_path: Path, lake: duckdb.DuckDBPyConnection
) -> None:
    """The rowids, which are the feature ids, follow the archive's rows on a
    connection of many threads, and the connection gets its threads back."""
    path = _archived_layer(tmp_path, rows=400_000)
    lake.execute("SET threads = 8")
    runner = ProjectImportRunner()
    runner.settings = MagicMock()
    runner._duckdb_con = lake

    runner._import_ducklake_layer(
        parquet_path=path, new_user_id="u", new_layer_id=LAYER
    )

    table = layer_table_path(LAYER)
    moved = lake.execute(
        f"""SELECT count(*) FROM read_parquet({sql_literal(path)},
                file_row_number = true) f
            JOIN (SELECT rowid, id FROM {table}) t USING (id)
            WHERE f.file_row_number <> t.rowid"""
    ).fetchone()[0]
    assert lake.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 400_000
    assert moved == 0
    assert lake.execute("SELECT current_setting('threads')").fetchone()[0] == 8
    wrong = lake.execute(
        f"""SELECT count(*) FROM {table} WHERE bbox.xmin IS DISTINCT FROM
                ST_XMin(geometry) OR bbox.ymax IS DISTINCT FROM ST_YMax(geometry)"""
    ).fetchone()[0]
    assert wrong == 0


def test_an_empty_layer_gets_its_bbox_column(
    tmp_path: Path, lake: duckdb.DuckDBPyConnection
) -> None:
    """An empty layer (one users draw into) comes as WKB without GeoParquet
    metadata. It gets its geometry back and the `bbox` column, which the rows
    drawn into it fill (goatlib.tools.append_rows)."""
    path = tmp_path / "empty.parquet"
    lake.execute(
        "COPY (SELECT 1 AS id, ST_Point(0, 0) AS geometry WHERE false) "
        f"TO {sql_literal(path)} (FORMAT PARQUET)"
    )
    runner = ProjectImportRunner()
    runner.settings = MagicMock()
    runner._duckdb_con = lake

    runner._import_ducklake_layer(
        parquet_path=path, new_user_id="u", new_layer_id=LAYER
    )

    types = dict(
        (row[0], row[1])
        for row in lake.execute(f"DESCRIBE {layer_table_path(LAYER)}").fetchall()
    )
    assert types["geometry"].startswith("GEOMETRY")
    assert types["bbox"].startswith("STRUCT(xmin")
