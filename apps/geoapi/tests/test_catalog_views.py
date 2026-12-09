"""A materialized catalog layer is read through a view that every new DuckDB
connection replays. One layer whose file is gone must not keep the others'
views off the connection."""

from pathlib import Path

import duckdb
import pytest

from geoapi import dependencies as deps
from geoapi.config import settings


def _write_layer(directory: Path, table_name: str) -> Path:
    path = directory / f"{table_name}.parquet"
    duckdb.connect().execute(
        f"COPY (SELECT 1 AS id UNION ALL SELECT 2) TO '{path}' (FORMAT parquet)"
    )
    return path


def test_a_missing_file_does_not_keep_later_views_off_a_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "CATALOG_LAYERS_DIR", str(tmp_path))
    gone = tmp_path / "t_gone.parquet"
    present = _write_layer(tmp_path, "t_present")
    # The gone layer comes first, as one registered earlier would.
    monkeypatch.setattr(deps, "_catalog_views", {"t_gone": gone, "t_present": present})

    con = duckdb.connect()
    deps._replay_catalog_views(con)

    assert con.execute(
        'SELECT count(*) FROM catalog_layers."t_present"'
    ).fetchone() == (2,)
    assert "t_gone" not in deps._catalog_views
    assert "t_present" in deps._catalog_views


def test_a_view_that_fails_while_its_file_exists_stays_registered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "CATALOG_LAYERS_DIR", str(tmp_path))
    broken = tmp_path / "t_broken.parquet"
    broken.write_bytes(b"not a parquet file")
    present = _write_layer(tmp_path, "t_present")
    monkeypatch.setattr(
        deps, "_catalog_views", {"t_broken": broken, "t_present": present}
    )

    con = duckdb.connect()
    deps._replay_catalog_views(con)

    # A file that exists may be readable again on the next connection.
    assert "t_broken" in deps._catalog_views
    assert con.execute(
        'SELECT count(*) FROM catalog_layers."t_present"'
    ).fetchone() == (2,)
