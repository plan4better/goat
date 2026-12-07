"""The order a layer's rows are written in: along a Hilbert curve over the
rows' own extent.

A spatial query skips a row group whose bounding box misses its window, so
rows that are neighbours on the map should be neighbours in the file. DuckDB's
ST_Hilbert does that only with a box: without one it maps the coordinates'
raw float bits onto the curve, and every row group of a German layer spanned
the whole country. The box here is the extent of the rows being written, read
from `relation` in a scalar subquery (one more pass over the source, cheaper
than a window over all rows).

A writer holds the row group it fills in memory, where it cannot spill, so a
row group of large geometries (a city's shape lines, some the length of a
country) can outgrow a bounded connection. Rows per group are therefore sized
from the rows (`rows_within_bytes`), and a lake table written in Hilbert order
takes that size as its own (`create_hilbert_table`). Both serve the bundle
pathway only (its importers, the cut, its layers' ingest), whose few long
lines outgrow the default; other layers keep it. Standard library only.
"""

from typing import Any

from goatlib.io.config import PARQUET_ROW_GROUP_BYTES, PARQUET_ROW_GROUP_SIZE


def hilbert_key(geometry: str, relation: str) -> str:
    """An ORDER BY key for the rows of `relation` (a table, a parquet read or a
    parenthesized query with an alias) by `geometry`, a quoted column name or
    expression. Rows without a location (NULL or an empty geometry, which
    ST_Hilbert with a box refuses) get no key and sort last."""
    extent = f"(SELECT ST_Extent(ST_Extent_Agg({geometry})) FROM {relation})"
    return (
        f"CASE WHEN ST_IsEmpty({geometry}) THEN NULL "
        f"ELSE ST_Hilbert({geometry}, {extent}) END"
    )


def rows_within_bytes(
    con: Any, relation: str, geometry: str, rows: int = PARQUET_ROW_GROUP_SIZE
) -> int:
    """`rows`, or fewer: as many as fill PARQUET_ROW_GROUP_BYTES at the
    average size of `geometry` (a quoted column name) in `relation`. One more
    pass over the relation. DuckDB fills row groups 2,048 rows at a time, so a
    smaller number still writes groups of that many."""
    (size,) = con.execute(
        f"SELECT avg(octet_length(ST_AsWKB({geometry}))) FROM {relation}"
    ).fetchone()
    if not size:
        return rows
    return max(1, min(rows, int(PARQUET_ROW_GROUP_BYTES // size)))


def create_hilbert_table(
    con: Any, table: str, columns: str, relation: str, geometry: str
) -> None:
    """`CREATE TABLE table AS SELECT columns FROM relation` in Hilbert order by
    `geometry` (a quoted column name), its row groups within
    PARQUET_ROW_GROUP_BYTES (`rows_within_bytes`).

    Geometries small enough for the default row group are written in one
    statement. Larger ones, in a DuckLake catalog, get the table's own row
    group size before their rows are written: an empty table, the size as its
    option, then the rows. A row count rather than DuckLake's byte cap, which
    refuses every later write that keeps insertion order. Not inside a
    transaction: DuckLake sets no option on a table created in one. `table` is
    `catalog.schema.name`, unquoted, as layer tables are named."""
    order = hilbert_key(geometry, relation)
    rows = rows_within_bytes(con, relation, geometry)
    catalog, schema, name = table.split(".")
    found = con.execute(
        "SELECT type FROM duckdb_databases() WHERE database_name = ?", [catalog]
    ).fetchone()
    if rows >= PARQUET_ROW_GROUP_SIZE or not found or found[0] != "ducklake":
        con.execute(
            f"CREATE TABLE {table} AS SELECT {columns} FROM {relation} ORDER BY {order}"
        )
        return
    # OR REPLACE: a retry after a lost connection finds the empty table there.
    con.execute(
        f"CREATE OR REPLACE TABLE {table} AS SELECT {columns} FROM {relation} LIMIT 0"
    )
    try:
        con.execute(
            f"CALL {catalog}.set_option('parquet_row_group_size', ?, "
            "schema => ?, table_name => ?)",
            [str(rows), schema, name],
        )
        con.execute(
            f"INSERT INTO {table} SELECT {columns} FROM {relation} ORDER BY {order}"
        )
    except Exception:
        # Three commits, not one: a failed write takes its empty table with it,
        # as a failed CREATE TABLE AS leaves none.
        try:
            con.execute(f"DROP TABLE IF EXISTS {table}")
        except Exception:
            pass
        raise
