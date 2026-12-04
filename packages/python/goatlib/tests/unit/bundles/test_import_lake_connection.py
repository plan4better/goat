"""A bundle import leaves the runner's DuckLake connection where it spills.

The import used to bound that connection into its temporary workdir. The
connection outlives the workdir (the artifact build reads the member layers
back on it), so a feed large enough to spill during the ingest failed in the
build with "Cannot open file .../duckdb_temp_storage_...tmp: No such file or
directory". The connection keeps the runner's memory cap and DuckDB's spill
location, in the job's folder.
"""

from pathlib import Path

import duckdb
import pytest
from goatlib.bundles.importers.base import ExtractedLayer
from goatlib.bundles.runner import BundleImportRunner

BUNDLE = "22222222-2222-2222-2222-222222222222"
USER = "11111111-1111-1111-1111-111111111111"
FOLDER = "33333333-3333-3333-3333-333333333333"


class _Db:
    async def get_bundle_name(self, bundle_id):
        return "Feed"

    async def create_layer(self, **kwargs):
        pass

    async def set_layer_field_config(self, layer_id, field_config):
        pass

    async def add_layer_to_bundle(self, **kwargs):
        pass


def _settings(con: duckdb.DuckDBPyConnection) -> tuple:
    return con.execute(
        "SELECT current_setting('temp_directory'), current_setting('memory_limit')"
    ).fetchone()


async def test_the_ingest_leaves_the_lake_connection_as_the_runner_made_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agency = tmp_path / "agency.parquet"
    duckdb.execute(
        f"COPY (SELECT 'A' AS agency_id, 'Agency' AS agency_name) TO '{agency}'"
    )
    runner = BundleImportRunner.__new__(BundleImportRunner)
    lake = duckdb.connect()
    lake.execute("SET memory_limit='1GiB'")  # the runner's cap
    runner._duckdb_con = lake
    before = _settings(lake)
    # The ingest's own writing is the runner's, not under test here.
    monkeypatch.setattr(
        runner,
        "_ingest_to_ducklake",
        lambda **kwargs: {"table_name": "agency", "feature_count": 1},
        raising=False,
    )

    imported = await runner._ingest_layers(
        _Db(),
        source_path="",
        bundle_type="pt_network_gtfs",
        user_id=USER,
        folder_id=FOLDER,
        bundle_id=BUNDLE,
        layers=[
            ExtractedLayer(
                role="agency", name="Agency", layer_type="table", file_path=str(agency)
            )
        ],
    )

    assert [layer.role for layer in imported] == ["agency"]
    # Not pointed at the ingest's workdir, which is gone by now.
    assert _settings(lake) == before
