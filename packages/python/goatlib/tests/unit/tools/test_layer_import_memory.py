"""An upload is written to the lake within the job's DuckLake memory.

The runner's DuckLake connection has a quarter of a tools worker's memory
(`goatlib.utils.container_memory`). Sorting the rows along the Hilbert curve
holds the whole layer in that memory, and a writer holds a whole row group, so
a sort and groups of 75,000 rows outgrow it for a layer of many attributes:
"Out of Memory Error: failed to pin block". The converter has written an
upload's rows in Hilbert order already, so its ingest writes them in the
file's order, in row groups sized from the rows (`goatlib.io.spatial_order`).
The tests run the converter and the ingest of a real upload, on a file-backed
DuckLake, with the memory scaled down with the layer.
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from goatlib.io.ingest import convert_all
from goatlib.io.spatial_order import hilbert_key
from goatlib.io.sql import sql_literal
from goatlib.models.io import ConvertedDataset
from goatlib.tools.layer_import import LayerImportParams, LayerImportRunner

USER = "11111111-1111-1111-1111-111111111111"
FOLDER = "22222222-2222-2222-2222-222222222222"

# Spread over Germany, in no spatial order.
POINT = (
    "ST_Point(5.8 + (i * 7919 % 10007) / 10007.0 * 9.3, "
    "47.2 + (i * 104729 % 10009) / 10009.0 * 7.9)"
)

# Identifiers, categories, measures and codes, as a building register's
# export has them.
ATTRIBUTES = (
    "'BATIMENT' || lpad((i * 7 + {c})::VARCHAR, 16, '0')",
    "(['Résidentiel', 'Indifférencié', 'Annexe'])[1 + (i + {c}) % 3]",
    "((i * 37 + {c}) % 10000) / 100.0",
    "((i * {c} + 11) % 1000)::INTEGER",
)


def _upload(tmp_path: Path, rows: int, attributes: int) -> ConvertedDataset:
    """A point layer of `rows` rows and `attributes` attributes, converted
    as an upload is (`convert_all`)."""
    source = tmp_path / "upload.parquet"
    columns = ", ".join(
        f"{ATTRIBUTES[c % len(ATTRIBUTES)].format(c=c)} AS a{c}"
        for c in range(attributes)
    )
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial;")
        con.execute(
            f"COPY (SELECT i AS id, {columns}, {POINT} AS geometry "
            f"FROM range({rows}) r(i)) TO {sql_literal(source)} (FORMAT PARQUET)"
        )
    report = convert_all(str(source), tmp_path / "converted", target_crs="EPSG:4326")
    assert not report.failures
    return report.outputs[0]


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
    con.execute(f"SET temp_directory = {sql_literal(tmp_path / 'spill')}")
    yield con
    con.close()


def _import(
    con: duckdb.DuckDBPyConnection,
    dataset: ConvertedDataset,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """The upload's ingest (`_import_one`), its tiles and records left out."""
    runner = LayerImportRunner()
    runner._duckdb_con = con

    async def records(**kwargs: Any) -> dict[str, Any]:
        return {"folder_id": FOLDER}

    monkeypatch.setattr(runner, "_generate_pmtiles", lambda **kwargs: None)
    monkeypatch.setattr(runner, "_create_db_records", records)
    loop = asyncio.new_event_loop()
    try:
        return runner._import_one(
            params=LayerImportParams(
                user_id=USER, s3_key="users/u/imports/uploads/upload.parquet"
            ),
            parquet=Path(dataset.path),
            metadata=dataset.metadata,
            name="upload",
            loop=loop,
        )
    finally:
        loop.close()


def _in_hilbert_order(con: duckdb.DuckDBPyConnection, table: str) -> bool:
    key = hilbert_key('"geometry"', table)
    return con.execute(
        f"""SELECT bool_and(k >= previous OR previous IS NULL) FROM (
                SELECT k, lag(k) OVER (ORDER BY rowid) AS previous
                FROM (SELECT rowid, {key} AS k FROM {table}))"""
    ).fetchone()[0]


def test_a_layer_of_many_attributes_fits_the_lake_memory(
    tmp_path: Path, lake: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sort of these rows and groups of 75,000 of them need more than this
    cap; a write in the file's order, in groups sized from the rows, does
    not, however many rows the layer has. On a tools worker's two threads."""
    dataset = _upload(tmp_path, rows=200_000, attributes=40)
    lake.execute("SET threads = 2; SET memory_limit = '192MiB'")

    output = _import(lake, dataset, monkeypatch)

    table = output["table_name"]
    assert output["feature_count"] == 200_000
    assert lake.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 200_000
    assert _in_hilbert_order(lake, table)


def test_the_rows_keep_the_files_order_on_many_threads(
    tmp_path: Path, lake: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rowids, which are the feature ids, follow the converter's order
    over several row groups: a DuckLake insert on several threads does not
    keep it, so the write runs on one, and the connection gets its threads
    back afterwards."""
    dataset = _upload(tmp_path, rows=400_000, attributes=4)
    lake.execute("SET threads = 8")

    output = _import(lake, dataset, monkeypatch)

    table = output["table_name"]
    path = sql_literal(dataset.path)
    groups = lake.execute(
        f"SELECT count(DISTINCT row_group_id) FROM parquet_metadata({path})"
    ).fetchone()[0]
    assert groups > 1
    moved = lake.execute(
        f"""SELECT count(*) FROM read_parquet({path}, file_row_number = true) f
            JOIN (SELECT rowid, id FROM {table}) t USING (id)
            WHERE f.file_row_number <> t.rowid"""
    ).fetchone()[0]
    assert moved == 0
    assert _in_hilbert_order(lake, table)
    assert lake.execute("SELECT current_setting('threads')").fetchone()[0] == 8
