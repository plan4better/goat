"""A bundle downloads in its source format; a GTFS bundle as a GTFS feed.

The member layers are the only copy of the data, so the download is written
from them by the type's exporter. What matters is that the zip is a feed
another tool can read (files at the root, GTFS text inside), that it is the
caller's to read, and that a type without an exporter is refused plainly.
"""

import csv
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from goatlib.bundles.importers.pt_network.gtfs import GtfsImporter
from goatlib.tools import bundle_export as module
from goatlib.tools.authz import authorize_bundle_export
from goatlib.tools.bundle_export import export_file_name

USER = "11111111-1111-1111-1111-111111111111"
OWNER = "44444444-4444-4444-4444-444444444444"
BUNDLE = "22222222-2222-2222-2222-222222222222"

FEED = {
    "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\nA,Agency,https://a.example,Europe/Berlin\n",
    "stops.txt": (
        "stop_id,stop_name,stop_lat,stop_lon\n"
        'S1,"Town, Street",48.1,11.5\nS2,Second,48.2,11.6\n'
    ),
    "routes.txt": "route_id,agency_id,route_short_name,route_type\nR1,A,1,3\n",
    "trips.txt": "route_id,service_id,trip_id,shape_id\nR1,WK,T1,SH1\n",
    "stop_times.txt": (
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "T1,08:00:00,08:00:00,S1,1\nT1,25:05:00,25:05:00,S2,2\n"
    ),
    "calendar_dates.txt": "service_id,date,exception_type\nWK,20260105,1\n",
    "shapes.txt": (
        "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"
        "SH1,48.1,11.5,1\nSH1,48.2,11.6,2\n"
    ),
    # Not a file the spec names; kept all the same.
    "route_directions.txt": "route_id,direction_id,direction_name\nR1,0,Northbound\n",
}


def _rows(text: str) -> list[dict[str, str]]:
    rows = [
        {k: (v or "") for k, v in row.items()}
        for row in csv.DictReader(text.splitlines())
    ]
    return sorted(rows, key=lambda row: sorted(row.items()))


class _S3:
    """Keeps what was uploaded and what a link was signed for."""

    def __init__(self) -> None:
        self.uploads: dict[str, bytes] = {}
        self.signed: dict = {}

    def upload_fileobj(self, fileobj, bucket, key, ExtraArgs=None):  # noqa: N803
        self.uploads[key] = fileobj.read()

    def generate_presigned_url(self, operation, Params, ExpiresIn):  # noqa: N803
        self.signed = {"operation": operation, **Params, "ExpiresIn": ExpiresIn}
        return f"https://s3.example/{Params['Key']}?signed"


class _Runner(module.BundleExportRunner):
    """The runner with its storage swapped for what a test can look into."""

    s3 = None
    s3_client = property(lambda self: self.s3)
    s3_public_client = property(lambda self: self.s3)

    def get_layer_table_path(self, layer_id: str) -> str:
        return f'"{layer_id}"'


def _runner(con=None) -> _Runner:
    runner = _Runner.__new__(_Runner)
    runner.settings = SimpleNamespace(customer_schema="customer", s3_bucket_name="goat")
    runner._duckdb_con = con
    runner.s3 = _S3()

    async def _pool():
        return object()

    runner.get_postgres_pool = _pool
    runner.cleanup = lambda: None
    return runner


def _db(*, bundle_type="pt_network_gtfs", members=(), name="Feed", allowed=True):
    class _Db:
        def __init__(self, pool, schema=None) -> None:
            pass

        async def user_can(self, resource_type, resource_id, user_id, action):
            return allowed and (resource_type, action) == ("bundle", "read")

        async def get_bundle(self, bundle_id):
            if not allowed:
                raise AssertionError("the bundle was read before authorization")
            return {"bundle_type": bundle_type, "user_id": OWNER}

        async def list_bundle_layers(self, bundle_id):
            return list(members)

        async def get_bundle_name(self, bundle_id):
            return name

    return _Db


def _imported(tmp_path: Path) -> tuple[duckdb.DuckDBPyConnection, list[dict]]:
    """A feed imported the way an upload is, its layers as tables."""
    archive = tmp_path / "upload.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for name, text in FEED.items():
            zf.writestr(name, text)
    workdir = tmp_path / "import"
    workdir.mkdir()
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    members = []
    for number, layer in enumerate(
        GtfsImporter().extract_layers(str(archive), str(workdir))
    ):
        layer_id = f"layer_{number}"
        con.execute(
            f"CREATE TABLE \"{layer_id}\" AS SELECT * FROM read_parquet('{layer.file_path}')"
        )
        members.append({"role": layer.role, "layer_id": layer_id})
    return con, members


# --- who may download ---------------------------------------------------------


async def test_a_download_reads_the_bundle() -> None:
    asked = []

    class _Authz:
        async def user_can(self, *args):
            asked.append(args)
            return True

    await authorize_bundle_export(_Authz(), user_id=USER, bundle_id=BUNDLE)
    assert asked == [("bundle", BUNDLE, USER, "read")]


async def test_the_tool_asks_before_it_reads_the_bundle(monkeypatch) -> None:
    monkeypatch.setattr(module, "ToolDatabaseService", _db(allowed=False))
    with pytest.raises(ValueError, match="cannot be downloaded"):
        await _runner()._run(
            module.BundleExportParams(user_id=USER, source_bundle_id=BUNDLE)
        )


async def test_a_type_without_an_exporter_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(module, "ToolDatabaseService", _db(bundle_type="xplan"))
    runner = _runner()
    with pytest.raises(ValueError, match="no format to write it in"):
        await runner._run(
            module.BundleExportParams(user_id=USER, source_bundle_id=BUNDLE)
        )
    assert runner.s3.uploads == {}


async def test_a_bundle_without_layers_has_nothing_to_download(monkeypatch) -> None:
    monkeypatch.setattr(module, "ToolDatabaseService", _db(members=()))
    with pytest.raises(ValueError, match="nothing to\\s+download"):
        await _runner()._run(
            module.BundleExportParams(user_id=USER, source_bundle_id=BUNDLE)
        )


# --- what is downloaded -------------------------------------------------------


async def test_the_download_is_the_feed_that_was_imported(
    monkeypatch, tmp_path: Path
) -> None:
    con, members = _imported(tmp_path)
    monkeypatch.setattr(
        module, "ToolDatabaseService", _db(members=members, name="Stadtwerke München")
    )
    runner = _runner(con)

    result = await runner._run(
        module.BundleExportParams(user_id=USER, source_bundle_id=BUNDLE)
    )

    # Under the caller's exports, not the owner's: the caller asked for it.
    [(key, body)] = runner.s3.uploads.items()
    assert key.startswith(f"users/{USER}/exports/Stadtwerke_Munchen_gtfs_")
    assert result["s3_key"] == key
    assert result["file_size_bytes"] == len(body)
    assert result["file_name"] == "Stadtwerke_München_gtfs.zip"
    assert result["download_url"].endswith("?signed")
    assert (
        'filename="Stadtwerke_Munchen_gtfs.zip"'
        in (runner.s3.signed["ResponseContentDisposition"])
    )
    assert (
        "filename*=UTF-8''Stadtwerke_M%C3%BCnchen_gtfs.zip"
        in (runner.s3.signed["ResponseContentDisposition"])
    )

    # Every file of the feed at the root of the zip, and nothing GOAT added:
    # no shape lines, no geometry next to a stop's coordinates.
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert sorted(zf.namelist()) == sorted(FEED)
        assert sorted(result["files"]) == sorted(FEED)
        for name, text in FEED.items():
            assert _rows(zf.read(name).decode()) == _rows(text), name

    # And it is a feed the importer takes back.
    back = tmp_path / "back.zip"
    back.write_bytes(body)
    again = tmp_path / "again"
    again.mkdir()
    roles = {
        layer.role for layer in GtfsImporter().extract_layers(str(back), str(again))
    }
    assert {m["role"] for m in members} == roles


def test_the_file_is_named_after_the_bundle_and_its_format() -> None:
    assert export_file_name("MVV 2026", "gtfs") == "MVV_2026_gtfs.zip"
    # Nothing of the name reaches the S3 key or the file system as structure.
    assert export_file_name("../../etc/passwd", "gtfs") == "etc_passwd_gtfs.zip"
    assert export_file_name('a"b\r\nc', "gtfs") == "a_b_c_gtfs.zip"
    assert export_file_name("", "gtfs") == "bundle_gtfs.zip"
    assert export_file_name(None, "gtfs") == "bundle_gtfs.zip"


def test_every_type_with_an_exporter_has_one_registered_once() -> None:
    """The registry is what the tool asks; the GTFS type must be in it, and
    a type nothing writes must answer None rather than raise."""
    from goatlib.bundles.exporters import get_exporter

    assert get_exporter("pt_network_gtfs").format == "gtfs"
    assert get_exporter("xplan") is None
    assert get_exporter("not_a_type") is None
