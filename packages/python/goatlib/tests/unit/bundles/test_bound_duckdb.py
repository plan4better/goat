"""``bound_duckdb`` on a connection that is bounded more than once.

An import used to bound the lake connection before every member layer, keeping
one connection over several of them. DuckDB refuses to set the spill directory
once the connection has spilled, even to the directory it spills into, so a
bundle failed at the first layer after one that spilled. The lake connection
is now bounded once by the runner; `bound_duckdb` still allows a second call.
"""

from pathlib import Path

import duckdb
import pytest
from goatlib.bundles.importers import base
from goatlib.bundles.importers.base import bound_duckdb


def _spill(con: duckdb.DuckDBPyConnection) -> None:
    """A sort larger than the memory the tests leave the connection."""
    con.execute(
        "SELECT count(*) FROM (SELECT range AS i, hash(range) AS h "
        "FROM range(3000000) ORDER BY h)"
    ).fetchall()


@pytest.fixture
def con(monkeypatch: pytest.MonkeyPatch) -> duckdb.DuckDBPyConnection:
    monkeypatch.setattr(base, "DUCKDB_MEMORY_LIMIT", "50MB")
    return duckdb.connect(config={"threads": 1})


def _setting(con: duckdb.DuckDBPyConnection, name: str) -> str:
    return con.execute(f"SELECT current_setting('{name}')").fetchone()[0]


def test_a_fresh_connection_is_bounded_and_spills_into_the_directory(
    con: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    assert bound_duckdb(con, str(tmp_path)) is con

    assert _setting(con, "temp_directory") == str(tmp_path)
    assert _setting(con, "memory_limit") == "47.6 MiB"


def test_a_connection_that_spilled_is_bounded_again(
    con: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    bound_duckdb(con, str(tmp_path))
    _spill(con)
    # What the import ran into: the directory cannot be set any more.
    with pytest.raises(duckdb.NotImplementedException):
        con.execute(f"SET temp_directory='{tmp_path}'")

    assert bound_duckdb(con, str(tmp_path)) is con

    assert _setting(con, "temp_directory") == str(tmp_path)
    _spill(con)
