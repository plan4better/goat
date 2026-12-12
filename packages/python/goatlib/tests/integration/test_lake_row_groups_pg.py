"""A bundle's layer of large geometries goes into a Postgres-backed DuckLake in
row groups sized from its rows, and stays writable.

A writer holds the row group it fills in memory, so large geometries (a city's
shape lines) get fewer rows per group (`goatlib.io.spatial_order`): the table
takes that size as its own option before its rows are written. A row count,
not DuckLake's byte cap, which refuses every later INSERT and UPDATE that keeps
insertion order.

Run explicitly with:
    uv run pytest tests/integration/test_lake_row_groups_pg.py -m integration -v
"""

from pathlib import Path
from typing import Any, Iterator

import duckdb
import pytest
from goatlib.io import spatial_order
from goatlib.io.spatial_order import create_hilbert_table, hilbert_key
from goatlib.io.sql import sql_literal
from goatlib.storage import BaseDuckLakeManager
from goatlib.tools.layer_import import LayerImportRunner
from goatlib.utils.layer import layer_table_path

pytestmark = pytest.mark.integration

LAYER_ID = "00000000-0000-4000-8000-0000000000c1"


@pytest.fixture
def lake(
    lake_env: tuple[Any, BaseDuckLakeManager],
) -> Iterator[duckdb.DuckDBPyConnection]:
    _, writer = lake_env
    with writer.connection() as con:
        con.execute("INSTALL spatial; LOAD spatial;")
        yield con


def _long_lines(path: Path, lines: int = 5000, points: int = 200) -> Path:
    """`lines` lines of `points` points each, spread along a few kilometres."""
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(
        f"""COPY (SELECT i AS id, ST_MakeLine(list(
                ST_Point(11.5 + i * 1e-5 + k * 1e-6, 48.1 + k * 1e-6) ORDER BY k)) AS geometry
            FROM range({lines}) a(i), range({points}) b(k) GROUP BY i)
        TO {sql_literal(path)}"""
    )
    return path


def test_large_geometries_get_small_row_groups_and_stay_writable(
    tmp_path: Path, lake: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A cap small enough that these lines (about 3 kB each) need fewer rows per
    # group than the default.
    monkeypatch.setattr(spatial_order, "PARQUET_ROW_GROUP_BYTES", 100_000)
    con = lake
    runner = LayerImportRunner()
    runner._duckdb_con = con
    info = runner._ingest_to_ducklake(
        user_id="00000000-0000-4000-8000-000000000001",
        layer_id=LAYER_ID,
        parquet_path=_long_lines(tmp_path / "lines.parquet"),
        sized_row_groups=True,
    )
    table = info["table_name"]
    assert table == layer_table_path(LAYER_ID)
    _, schema, name = table.split(".")

    # The table took its own row group size, and its files hold several groups.
    files = [
        row[0]
        for row in con.execute(
            "SELECT data_file FROM ducklake_list_files('lake', ?, schema => ?)",
            [name, schema],
        ).fetchall()
    ]
    groups = sum(
        con.execute(
            f"SELECT count(DISTINCT row_group_id) FROM parquet_metadata({sql_literal(f)})"
        ).fetchone()[0]
        for f in files
    )
    assert groups > 1

    # In Hilbert order, the order the rows were written in.
    key = hilbert_key('"geometry"', table)
    ordered = con.execute(
        f"""SELECT bool_and(k >= previous OR previous IS NULL) FROM (
                SELECT k, lag(k) OVER (ORDER BY rowid) AS previous
                FROM (SELECT rowid, {key} AS k FROM {table}))"""
    ).fetchone()[0]
    assert ordered

    # Still writable as every table is, insertion order kept.
    con.execute(f"INSERT INTO {table} SELECT 99999, ST_Point(11.6, 48.2)")
    con.execute(f"UPDATE {table} SET geometry = ST_Point(11.7, 48.3) WHERE id = 99999")
    assert con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 5001


def test_small_geometries_are_written_in_one_statement(
    tmp_path: Path, lake: duckdb.DuckDBPyConnection
) -> None:
    # Points fit the default row group: no option of their own.
    path = tmp_path / "points.parquet"
    with duckdb.connect() as c:
        c.execute("INSTALL spatial; LOAD spatial;")
        c.execute(
            f"COPY (SELECT i AS id, ST_Point(11.5 + i * 1e-4, 48.1) AS geometry "
            f"FROM range(100) t(i)) TO {sql_literal(path)}"
        )
    runner = LayerImportRunner()
    runner._duckdb_con = lake
    info = runner._ingest_to_ducklake(
        user_id="00000000-0000-4000-8000-000000000001",
        layer_id="00000000-0000-4000-8000-0000000000c2",
        parquet_path=path,
        sized_row_groups=True,
    )
    _, schema, name = info["table_name"].split(".")
    options = lake.execute(
        "SELECT count(*) FROM ducklake_options('lake') "
        "WHERE scope = 'TABLE' AND scope_entry LIKE ?",
        [f"%{name}"],
    ).fetchone()[0]
    assert options == 0


def test_a_failed_write_leaves_no_table(
    tmp_path: Path, lake: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Written in three steps: a row that fails the insert takes the empty
    # table with it. The group size is given: sizing the rows would read the
    # failing column before the insert does.
    monkeypatch.setattr(spatial_order, "rows_within_bytes", lambda con, rows: 2048)
    lake.execute("CREATE SCHEMA IF NOT EXISTS lake.row_groups_test")
    table = "lake.row_groups_test.t_failed"
    source = f"read_parquet({sql_literal(_long_lines(tmp_path / 'lines.parquet'))})"
    with pytest.raises(duckdb.Error):
        create_hilbert_table(
            lake,
            table,
            "id, CASE WHEN id = 4999 THEN error('boom') END AS fails, geometry",
            source,
            '"geometry"',
        )
    found = lake.execute(
        "SELECT count(*) FROM duckdb_tables() "
        "WHERE database_name = 'lake' AND schema_name = 'row_groups_test' "
        "AND table_name = 't_failed'"
    ).fetchone()[0]
    assert found == 0
