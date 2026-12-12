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
row group of large rows (a city's shape lines, some the length of a country,
or a layer of hundreds of attributes) can outgrow a bounded connection. Rows
per group are therefore sized from the whole rows (`rows_within_bytes`), and a
lake table written in Hilbert order takes that size as its own
(`create_hilbert_table`). Both serve the bundle pathway (its importers, the
cut, its layers' ingest) and the ingest of an upload with geometry; other
layers keep the default.

The sort holds every row it orders in memory at once, more than a bounded
connection has for a layer of large rows. An upload's rows are sorted once,
when the converter writes them (`goatlib.io.parquet.write_optimized_parquet`),
and its ingest writes them in that order without a second sort
(`create_hilbert_table`'s `in_order`). Standard library only.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

from goatlib.io.config import PARQUET_ROW_GROUP_BYTES, PARQUET_ROW_GROUP_SIZE
from goatlib.io.sql import sql_identifier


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


# What a DuckDB vector holds for any value, NULL included, before its content:
# a string's or a blob's slot, more than a number's.
VALUE_SLOT_BYTES = 16

# Types whose values differ in size: text, binary, geometries, lists, maps.
_VARIABLE_WIDTH = re.compile(r"VARCHAR|BLOB|GEOMETRY|JSON|\bBIT\b|\[|\bMAP\(|\bUNION\(")


def _value_size(column: str, kind: str) -> str:
    """The size in bytes of a value of `column` (a quoted name) of DuckDB type
    `kind`, as SQL: its slot (VALUE_SLOT_BYTES) and its content, a geometry as
    WKB, a blob as it is, any other value of a variable width as text, none
    for NULL. A number, a date or a struct of them counts its slot only, read
    from no row. Short and empty values still fill a row group by their
    slots."""
    upper = kind.upper()
    if upper.startswith("GEOMETRY"):
        size = f"octet_length(ST_AsWKB({column}))"
    elif upper == "BLOB":
        size = f"octet_length({column})"
    elif _VARIABLE_WIDTH.search(upper):
        size = f"strlen(CAST({column} AS VARCHAR))"
    else:
        return str(VALUE_SLOT_BYTES)
    return f"{VALUE_SLOT_BYTES} + coalesce({size}, 0)"


def rows_within_bytes(
    con: Any, relation: str, rows: int = PARQUET_ROW_GROUP_SIZE
) -> int:
    """`rows`, or fewer: as many as fill PARQUET_ROW_GROUP_BYTES at the
    average size of a row of `relation`, every column of it (`_value_size`).
    One more pass over the relation. DuckDB fills row groups 2,048 rows at a
    time, so a smaller number still writes groups of that many."""
    columns = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
    row = " + ".join(
        _value_size(sql_identifier(name), kind) for name, kind, *_ in columns
    )
    (size,) = con.execute(f"SELECT avg({row}) FROM {relation}").fetchone()
    if not size:
        return rows
    return max(1, min(rows, int(PARQUET_ROW_GROUP_BYTES // size)))


@contextmanager
def _one_thread(con: Any) -> Iterator[None]:
    """`con` on one thread for the statements inside, then on as many as
    before."""
    (threads,) = con.execute("SELECT current_setting('threads')").fetchone()
    con.execute("SET threads = 1")
    try:
        yield
    finally:
        con.execute(f"SET threads = {int(threads)}")


def create_hilbert_table(
    con: Any,
    table: str,
    columns: str,
    relation: str,
    geometry: str,
    in_order: bool = False,
) -> None:
    """`CREATE TABLE table AS SELECT columns FROM relation` in Hilbert order by
    `geometry` (a quoted column name), its row groups within
    PARQUET_ROW_GROUP_BYTES (`rows_within_bytes`).

    With `in_order`, the rows of `relation` are in that order already (a file
    `write_optimized_parquet` wrote) and are written as they come, without
    the sort, which holds every row in memory at once. On one thread: a
    DuckLake insert on several threads does not keep its rows' order.

    Rows small enough for the default row group are written in one
    statement. Larger ones, in a DuckLake catalog, get the table's own row
    group size before their rows are written: an empty table, the size as its
    option, then the rows. A row count rather than DuckLake's byte cap, which
    refuses every later write that keeps insertion order. Not inside a
    transaction: DuckLake sets no option on a table created in one. `table` is
    `catalog.schema.name`, unquoted, as layer tables are named."""
    order = "" if in_order else f" ORDER BY {hilbert_key(geometry, relation)}"
    rows = rows_within_bytes(con, f"(SELECT {columns} FROM {relation})")
    catalog, schema, name = table.split(".")
    found = con.execute(
        "SELECT type FROM duckdb_databases() WHERE database_name = ?", [catalog]
    ).fetchone()
    writing = _one_thread(con) if in_order else nullcontext()
    if rows >= PARQUET_ROW_GROUP_SIZE or not found or found[0] != "ducklake":
        with writing:
            con.execute(
                f"CREATE TABLE {table} AS SELECT {columns} FROM {relation}{order}"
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
        with writing:
            con.execute(f"INSERT INTO {table} SELECT {columns} FROM {relation}{order}")
    except Exception:
        # Three commits, not one: a failed write takes its empty table with it,
        # as a failed CREATE TABLE AS leaves none.
        try:
            con.execute(f"DROP TABLE IF EXISTS {table}")
        except Exception:
            pass
        raise
