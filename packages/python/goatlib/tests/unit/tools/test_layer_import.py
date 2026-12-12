"""Unit tests for LayerImport tool.

Tests the layer import functionality including:
- Parameter validation
- S3 import path
- WFS import path
- Output name handling
"""

import json
import logging
import os
import socket
import sys
import uuid
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg
import duckdb
import httpcore
import httpx
import pytest
from goatlib import grants
from goatlib.connections import source as source_module
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient
from goatlib.connections.model import ServiceRefused
from goatlib.connections.resources import WfsResource
from goatlib.connections.schedule import Schedule, next_refresh_at
from goatlib.connections.source import ConnectionSource, WfsCopy, source_from_address
from goatlib.grants import DbLogin, GrantBundle, SignIn
from goatlib.models.io import ConversionReport, ConvertedDataset, DatasetMetadata
from goatlib.tools.base import ToolSettings
from goatlib.tools.db import ToolDatabaseService
from goatlib.tools.layer_import import (
    LayerImportParams,
    LayerImportRunner,
    _ConnectionLink,
)
from pydantic import ValidationError


class TestLayerImportParams:
    """Test parameter validation."""

    BASE_PARAMS = {
        "user_id": "00000000-0000-0000-0000-000000000001",
        "folder_id": "00000000-0000-0000-0000-000000000002",
    }

    def test_valid_s3_import(self):
        """Valid params for S3 file import."""
        params = LayerImportParams(
            **self.BASE_PARAMS,
            s3_key="uploads/test.gpkg",
        )
        assert params.s3_key == "uploads/test.gpkg"
        assert params.wfs_url is None

    def test_valid_wfs_import(self):
        """Valid params for WFS import."""
        params = LayerImportParams(
            **self.BASE_PARAMS,
            wfs_url="https://wfs.example.com/wfs",
            wfs_layer_name="buildings",
        )
        assert params.wfs_url == "https://wfs.example.com/wfs"
        assert params.wfs_layer_name == "buildings"

    def test_with_metadata_fields(self):
        """Valid params with metadata fields."""
        params = LayerImportParams(
            **self.BASE_PARAMS,
            s3_key="uploads/test.gpkg",
            name="My Layer",
            description="Test layer description",
            tags=["test", "import"],
        )
        assert params.name == "My Layer"
        assert params.description == "Test layer description"
        assert params.tags == ["test", "import"]

    def test_with_wfs_options(self):
        """Valid params with WFS options."""
        params = LayerImportParams(
            **self.BASE_PARAMS,
            wfs_url="https://wfs.example.com/wfs",
            wfs_layer_name="buildings",
            data_type="mvt",
            other_properties={"min_zoom": 0, "max_zoom": 18},
        )
        assert params.data_type == "mvt"
        assert params.other_properties == {"min_zoom": 0, "max_zoom": 18}

    def test_user_id_required(self):
        """user_id is required."""
        with pytest.raises(ValueError):
            LayerImportParams(
                folder_id="00000000-0000-0000-0000-000000000002",
                s3_key="uploads/test.gpkg",
            )

    def test_schedule_of_a_copy(self):
        """A copy can be imported with the schedule it keeps (Import as new
        layer keeps the old layer's), checked as strictly as a person's."""
        params = LayerImportParams(
            **self.BASE_PARAMS,
            connection_id="6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69",
            schedule={"freq": "weekly", "weekday": 3, "tz": "Europe/Berlin"},
        )
        assert params.schedule == {
            "freq": "weekly",
            "time": None,
            "weekday": 3,
            "monthday": None,
            "tz": "Europe/Berlin",
        }

    @pytest.mark.parametrize(
        "schedule",
        [
            {"freq": "weekly"},
            {"freq": "daily", "time": "07:00"},
            {"freq": "daily", "tz": "Mars/Phobos"},
            {"freq": "yearly"},
        ],
    )
    def test_broken_schedule_refused(self, schedule):
        with pytest.raises(ValidationError):
            LayerImportParams(
                **self.BASE_PARAMS,
                connection_id="6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69",
                schedule=schedule,
            )

    def test_schedule_only_for_a_copy(self):
        """Only a copy from a saved connection can be kept updated."""
        with pytest.raises(ValidationError):
            LayerImportParams(
                **self.BASE_PARAMS,
                s3_key="uploads/test.gpkg",
                schedule={"freq": "daily"},
            )

    def test_folder_id_optional_with_s3(self):
        """folder_id is optional (can be derived from project_id)."""
        # This should NOT raise - folder_id is optional
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            s3_key="uploads/test.gpkg",
        )
        assert params.folder_id is None


class TestLayerImportRunner:
    """Test the runner logic with mocks."""

    @pytest.fixture
    def mock_settings(self):
        """Create mock settings."""
        settings = MagicMock()
        settings.customer_schema = "customer"
        settings.s3_bucket_name = "test-bucket"
        settings.s3_endpoint_url = "http://localhost:9000"
        settings.s3_provider = "minio"
        settings.s3_region_name = "us-east-1"
        settings.s3_access_key_id = "minioadmin"
        settings.s3_secret_access_key = "minioadmin"
        settings.postgres_server = "localhost"
        settings.postgres_port = 5432
        settings.postgres_user = "test"
        settings.postgres_password = "test"
        settings.postgres_db = "test"
        settings.ducklake_postgres_uri = "postgresql://localhost/test"
        settings.ducklake_catalog_schema = "ducklake"
        settings.ducklake_data_dir = "/tmp/ducklake"
        settings.get_s3_client = MagicMock()
        return settings

    @pytest.fixture
    def runner(self, mock_settings):
        """Create runner with mocked settings."""
        runner = LayerImportRunner()
        runner.settings = mock_settings
        runner._duckdb_con = MagicMock()
        return runner

    def test_get_feature_layer_type_is_standard(self, runner):
        """Feature layer type should be 'standard' for imports."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            s3_key="uploads/test.gpkg",
        )

        result = runner.get_feature_layer_type(params)

        assert result == "standard"

    def test_default_output_name(self, runner):
        """Default output name should be set."""
        assert runner.default_output_name == "Imported Layer"


class TestLayerImportS3:
    """Test S3 import path."""

    @pytest.fixture
    def runner(self):
        """Create runner with mocked S3 client."""
        runner = LayerImportRunner()
        runner.settings = MagicMock()
        runner.settings.s3_bucket_name = "test-bucket"
        runner.settings.s3_endpoint_url = "http://localhost:9000"
        runner.settings.s3_provider = "minio"
        runner.settings.s3_region_name = "us-east-1"
        runner.settings.max_upload_dataset_file_size = 5 * 1024 * 1024 * 1024
        runner._s3_client = MagicMock()
        runner._s3_client.head_object.return_value = {"ContentLength": 1}
        runner._converter = MagicMock()
        return runner

    def test_import_from_s3_downloads_file(self, runner, tmp_path):
        """Test S3 file download."""
        output_path = tmp_path / "output.parquet"
        temp_dir = tmp_path / "temp"
        temp_dir.mkdir()

        def mock_download(**kwargs):
            Path(kwargs["Filename"]).touch()

        runner._s3_client.download_file.side_effect = mock_download

        # Mock converter with all required fields
        mock_metadata = DatasetMetadata(
            path="uploads/test.gpkg",
            source_type="vector",
            format="gpkg",
            crs="EPSG:4326",
            feature_count=100,
            geometry_type="Point",
        )
        runner._converter.to_parquet.return_value = mock_metadata

        result = runner._import_from_s3(
            s3_key="uploads/test.gpkg",
            temp_dir=temp_dir,
            output_path=output_path,
        )

        # Verify download was called
        runner._s3_client.download_file.assert_called_once()
        call_args = runner._s3_client.download_file.call_args
        assert call_args.kwargs["Bucket"] == "test-bucket"
        assert call_args.kwargs["Key"] == "uploads/test.gpkg"

        # Verify converter was called
        runner._converter.to_parquet.assert_called_once()

        assert result.feature_count == 100

    def test_import_from_s3_converts_to_wgs84(self, runner, tmp_path):
        """Test S3 import converts to EPSG:4326."""
        output_path = tmp_path / "output.parquet"
        temp_dir = tmp_path / "temp"
        temp_dir.mkdir()

        def mock_download(**kwargs):
            Path(kwargs["Filename"]).touch()

        runner._s3_client.download_file.side_effect = mock_download

        mock_metadata = DatasetMetadata(
            path="uploads/test.gpkg",
            source_type="vector",
            format="gpkg",
            crs="EPSG:4326",
            feature_count=50,
        )
        runner._converter.to_parquet.return_value = mock_metadata

        runner._import_from_s3(
            s3_key="uploads/test.gpkg",
            temp_dir=temp_dir,
            output_path=output_path,
        )

        # Verify target CRS is WGS84
        call_kwargs = runner._converter.to_parquet.call_args[1]
        assert call_kwargs["target_crs"] == "EPSG:4326"

    def test_import_from_s3_refuses_unknown_suffix(self, runner, tmp_path):
        """A format no reader takes is refused before the upload is fetched."""
        runner.download_uploaded_object = MagicMock()

        with pytest.raises(ValueError, match=r"^Unsupported file format: \.xml$"):
            runner._import_from_s3(
                s3_key="users/u/imports/uploads/data.xml",
                temp_dir=tmp_path,
                output_path=tmp_path / "output.parquet",
            )

        runner.download_uploaded_object.assert_not_called()
        runner._converter.to_parquet.assert_not_called()

    def test_convert_upload_refuses_unknown_suffix(self, runner, tmp_path):
        """The same for the upload path every new import takes."""
        runner.download_uploaded_object = MagicMock()
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            s3_key="users/u/imports/uploads/data.xml",
        )

        with (
            patch("goatlib.tools.layer_import.convert_all") as convert_all,
            pytest.raises(ValueError, match=r"^Unsupported file format: \.xml$"),
        ):
            runner._convert_upload(params, tmp_path)

        runner.download_uploaded_object.assert_not_called()
        convert_all.assert_not_called()


class TestLayerImportWFS:
    """Test WFS import path."""

    @pytest.fixture
    def runner(self):
        """Create runner with mocked components."""
        runner = LayerImportRunner()
        runner.settings = MagicMock()
        return runner

    def test_import_from_wfs_runs_the_copy_pipeline(self, runner, tmp_path):
        """An address an old client sends runs the copy pipeline without a
        sign-in, for the layer it names."""
        runner.settings.connection_private_hosts = ""
        output_path = tmp_path / "output.parquet"
        temp_dir = tmp_path / "temp"
        temp_dir.mkdir()
        copied = temp_dir / "copy" / "buildings.parquet"
        copied.parent.mkdir()
        copied.write_bytes(b"PAR1")
        metadata = DatasetMetadata(
            path=str(copied),
            source_type="vector",
            format="parquet",
            crs="EPSG:4326",
            feature_count=200,
        )

        with patch("goatlib.connections.source.run_wfs_copy") as run_wfs_copy:
            run_wfs_copy.return_value = WfsCopy(
                parquet=copied,
                metadata=metadata,
                route="json",
                resource=WfsResource(type_name="buildings"),
            )
            result = runner._import_from_wfs(
                wfs_url="https://wfs.example.com/wfs",
                layer_name="buildings",
                temp_dir=temp_dir,
                output_path=output_path,
            )

        source, type_name, work_dir = run_wfs_copy.call_args.args
        assert source == source_from_address(
            "https://wfs.example.com/wfs", runner.settings
        )
        assert source.auth.kind == "none"
        assert (type_name, work_dir) == ("buildings", temp_dir)
        assert output_path.read_bytes() == b"PAR1"
        assert result.feature_count == 200

    def test_import_from_wfs_raises_on_empty_copy(self, runner, tmp_path):
        """A feature type without features fails the import."""
        runner.settings.connection_private_hosts = ""
        output_path = tmp_path / "output.parquet"
        temp_dir = tmp_path / "temp"
        temp_dir.mkdir()

        with patch("goatlib.connections.source.run_wfs_copy") as run_wfs_copy:
            run_wfs_copy.side_effect = ValueError(
                "The service returned no features for buildings"
            )
            with pytest.raises(ValueError, match="no features for buildings"):
                runner._import_from_wfs(
                    wfs_url="https://wfs.example.com/wfs",
                    layer_name="buildings",
                    temp_dir=temp_dir,
                    output_path=output_path,
                )

        assert not output_path.exists()


class TestLayerImportProcess:
    """Test the process method."""

    @pytest.fixture
    def runner(self):
        """Create runner with mocked components."""
        runner = LayerImportRunner()
        runner.settings = MagicMock()
        runner._import_from_s3 = MagicMock()
        runner._import_from_wfs = MagicMock()
        return runner

    def test_process_requires_source(self, runner, tmp_path):
        """Test process raises if no source provided."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            # No s3_key or wfs_url
        )

        with pytest.raises(
            ValueError,
            match="^One of s3_key, wfs_url or connection_id must be provided$",
        ):
            runner.process(params, tmp_path)

    def test_process_uses_s3_for_s3_key(self, runner, tmp_path):
        """Test process uses S3 path when s3_key provided."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            s3_key="uploads/test.gpkg",
        )

        mock_metadata = DatasetMetadata(
            path="uploads/test.gpkg",
            source_type="vector",
            format="gpkg",
            crs="EPSG:4326",
        )
        runner._import_from_s3.return_value = mock_metadata

        result_path, metadata = runner.process(params, tmp_path)

        runner._import_from_s3.assert_called_once()
        runner._import_from_wfs.assert_not_called()
        # Format is updated to original extension
        assert metadata.format == "gpkg"

    def test_process_uses_wfs_for_wfs_url(self, runner, tmp_path):
        """Test process uses WFS path when wfs_url provided."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            wfs_url="https://wfs.example.com/wfs",
            wfs_layer_name="buildings",
        )

        mock_metadata = DatasetMetadata(
            path="https://wfs.example.com/wfs",
            source_type="remote",
            format="original_format",
            crs="EPSG:4326",
        )
        runner._import_from_wfs.return_value = mock_metadata

        result_path, metadata = runner.process(params, tmp_path)

        runner._import_from_wfs.assert_called_once()
        runner._import_from_s3.assert_not_called()
        # Format is overridden to "wfs"
        assert metadata.format == "wfs"

    def test_process_extracts_format_from_s3_key(self, runner, tmp_path):
        """Test process extracts original format from S3 key."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            s3_key="uploads/my-data.shp.zip",
        )

        mock_metadata = DatasetMetadata(
            path="uploads/my-data.shp.zip",
            source_type="vector",
            format="parquet",  # Initial format from converter
            crs="EPSG:4326",
        )
        runner._import_from_s3.return_value = mock_metadata

        result_path, metadata = runner.process(params, tmp_path)

        # Format should be updated to original extension
        assert metadata.format == "zip"

    def test_process_gets_wfs_layer_from_other_properties(self, runner, tmp_path):
        """Test WFS layer name from other_properties.layers."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            wfs_url="https://wfs.example.com/wfs",
            other_properties={"layers": ["buildings", "roads"]},
        )

        mock_metadata = DatasetMetadata(
            path="https://wfs.example.com/wfs",
            source_type="remote",
            format="wfs",
            crs="EPSG:4326",
        )
        runner._import_from_wfs.return_value = mock_metadata

        runner.process(params, tmp_path)

        # Should use first layer from other_properties.layers
        call_kwargs = runner._import_from_wfs.call_args[1]
        assert call_kwargs["layer_name"] == "buildings"


class TestLayerImportOutputName:
    """Test output name handling in run method."""

    @pytest.fixture
    def runner(self):
        """Create runner with mocked components."""
        runner = LayerImportRunner()
        runner.settings = MagicMock()
        runner.settings.customer_schema = "customer"
        return runner

    def test_output_name_from_s3_key(self, runner):
        """Test output name extracted from S3 key filename."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            s3_key="uploads/my-layer-data.gpkg",
        )

        # `run` hands an upload to the multi-dataset path; the name derivation under test
        # happens before that.
        with patch.object(LayerImportRunner, "_run_multi", return_value={}):
            runner.run(params)

        assert params.output_name == "my-layer-data"

    def test_output_name_from_name_field(self, runner):
        """Test output name from explicit name field."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            s3_key="uploads/test.gpkg",
            name="My Custom Name",
        )

        with patch.object(LayerImportRunner, "_run_multi", return_value={}):
            runner.run(params)

        assert params.output_name == "My Custom Name"

    def test_output_name_from_wfs_layer_name(self, runner):
        """Test output name from WFS layer name."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            wfs_url="https://wfs.example.com/wfs",
            wfs_layer_name="buildings",
        )

        with patch.object(LayerImportRunner.__bases__[0], "run", return_value={}):
            runner.run(params)

        assert params.output_name == "buildings"

    def test_output_name_wfs_fallback(self, runner):
        """Test WFS output name fallback to 'WFS Import'."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            wfs_url="https://wfs.example.com/wfs",
        )

        with patch.object(LayerImportRunner.__bases__[0], "run", return_value={}):
            runner.run(params)

        assert params.output_name == "WFS Import"

    def test_explicit_output_name_not_overridden(self, runner):
        """Test explicit output_name is not overridden."""
        params = LayerImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            folder_id="00000000-0000-0000-0000-000000000002",
            s3_key="uploads/test.gpkg",
            output_name="Explicit Name",
        )

        with patch.object(LayerImportRunner, "_run_multi", return_value={}):
            runner.run(params)

        # Should keep explicit name
        assert params.output_name == "Explicit Name"


# WFS copies end to end: the copy pipeline against a mock service, the
# runner's storage steps (DuckLake, tiles, style values) stubbed, its records
# written to a recording service or, for the link to a connection, to a
# scratch schema in the `goat_unittest` database (created inside the test's
# transaction and gone with its rollback; skipped when Postgres is not
# reachable with the POSTGRES_* environment).

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"
ADDRESS = "https://geo.example.org/geobasis/wfs_alkis"
CAPABILITIES = (FIXTURES / "wfs-2.0.0.xml").read_bytes()
USER_ID = "00000000-0000-0000-0000-000000000001"
FOLDER_ID = "00000000-0000-0000-0000-000000000002"
API_KEY = "k-9f8e7d6c5b4a"
STYLE = {"version": 1, "kind": "vector", "symbol": {"marker": {"color": "#112233"}}}
DATABASE = "goat_unittest"
SCRATCH = f"goatlib_wfs_import_{os.getpid()}"
# What a layer import hands create_layer; a WFS copy hands it nothing more.
LAYER_FIELDS = {
    "layer_id",
    "user_id",
    "folder_id",
    "name",
    "layer_type",
    "feature_layer_type",
    "geometry_type",
    "extent_wkt",
    "feature_count",
    "size",
    "style",
    "tool_type",
    "job_id",
    "data_snapshot",
    "description",
}


def query(request: httpx.Request) -> dict[str, str]:
    return {name.upper(): value for name, value in request.url.params.multi_items()}


class Upstream:
    """The WFS of `wfs-2.0.0.xml` on a MockTransport: its capabilities, and
    GetFeature as JSON pages of `total` points; every request recorded."""

    def __init__(self, total: int = 3) -> None:
        self.total = total
        self.requests: list[httpx.Request] = []

    def requested(self, request_name: str) -> list[dict[str, str]]:
        return [q for q in map(query, self.requests) if q["REQUEST"] == request_name]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        q = query(request)
        if q["REQUEST"] == "GetCapabilities":
            return httpx.Response(
                200, headers={"Content-Type": "text/xml"}, content=CAPABILITIES
            )
        assert q["REQUEST"] == "GetFeature"
        start = int(q.get("STARTINDEX", "0"))
        count = int(q.get("COUNT") or self.total)
        features = [
            {
                "type": "Feature",
                "id": f"Flurstueck.{i}",
                "geometry": {
                    "type": "Point",
                    "coordinates": [7.0 + i * 1e-4, 51.0 + i * 1e-4],
                },
                "properties": {"nr": i},
            }
            for i in range(start, min(start + count, self.total))
        ]
        body = {
            "type": "FeatureCollection",
            "features": features,
            "numberMatched": self.total,
        }
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=json.dumps(body).encode(),
        )


def on_mock_transport(monkeypatch, upstream: Upstream) -> None:
    monkeypatch.setattr(
        source_module,
        "_upstream_client",
        lambda private_hosts: UpstreamClient(
            private_hosts=private_hosts, _transport=httpx.MockTransport(upstream)
        ),
    )


class NeverConnects(httpcore.AsyncNetworkBackend):
    """Sockets that must not be opened: records every attempt."""

    def __init__(self) -> None:
        self.connects: list[tuple[str, int]] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.connects.append((host, port))
        raise AssertionError("connected to a refused address")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[object] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise AssertionError("no unix sockets")

    async def sleep(self, seconds: float) -> None:
        return None


class RecordingDb:
    """The runner's database service, recording the layers it writes."""

    def __init__(self) -> None:
        self.layers: list[dict[str, Any]] = []

    async def create_layer(self, **fields: Any) -> dict[str, Any] | None:
        self.layers.append(fields)
        return fields.get("style")


def tool_settings(**update: Any) -> ToolSettings:
    values: dict[str, Any] = {
        "postgres_server": "localhost",
        "postgres_port": 5432,
        "postgres_user": "user",
        "postgres_password": "password",
        "postgres_db": "goat",
        "ducklake_postgres_uri": "postgresql://localhost/goat",
        "ducklake_catalog_schema": "ducklake",
        "ducklake_data_dir": "/tmp/ducklake",
        **update,
    }
    return ToolSettings(**values)


def wfs_runner(settings: ToolSettings, db_service: Any) -> LayerImportRunner:
    """A runner whose DuckLake, tiles and style values are stubbed; the
    feature count it ingests is read from the copy's parquet."""
    runner = LayerImportRunner()
    runner.settings = settings
    runner.db_service = db_service
    runner.ingested = []  # type: ignore[attr-defined]

    def ingest(
        *, user_id: str, layer_id: str, parquet_path: Path, in_order: bool = False
    ) -> dict[str, Any]:
        with duckdb.connect() as con:
            row = con.execute(
                "SELECT count(*) FROM read_parquet(?)", [str(parquet_path)]
            ).fetchone()
        count = int(row[0])  # type: ignore[index]
        runner.ingested.append(count)  # type: ignore[attr-defined]
        return {
            "table_name": (
                f"lake.user_{uuid.UUID(user_id).hex}.t_{uuid.UUID(layer_id).hex}"
            ),
            "geometry_type": "POINT",
            "geometry_column": "geometry",
            "feature_count": count,
            "extent_wkt": "POLYGON((7 51, 7.1 51, 7.1 51.1, 7 51.1, 7 51))",
            "size": 1024,
        }

    runner._ingest_to_ducklake = ingest  # type: ignore[method-assign]
    runner._generate_pmtiles = lambda **kwargs: None  # type: ignore[method-assign]
    runner._get_ducklake_snapshot_id = lambda *args, **kwargs: 7  # type: ignore[method-assign]
    runner.computed_style = lambda document, **kwargs: STYLE  # type: ignore[method-assign]
    return runner


def test_wfs_url_import_uses_the_copy_pipeline(
    monkeypatch, caplog, runner_event_loop
) -> None:
    """No system GDAL: the old `wfs_url` import reads the service with our
    client and copies its JSON pages, and writes the layer it always wrote."""
    monkeypatch.setitem(sys.modules, "osgeo", None)
    upstream = Upstream(total=3)
    on_mock_transport(monkeypatch, upstream)
    db = RecordingDb()
    runner = wfs_runner(tool_settings(), db)

    with caplog.at_level(logging.INFO):
        result = runner.run(
            LayerImportParams(
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                wfs_url=ADDRESS,
                wfs_layer_name="ave:Flurstueck",
            )
        )

    assert (result["type"], result["feature_count"]) == ("feature", 3)
    assert runner.ingested == [3]  # type: ignore[attr-defined]
    assert any(
        "wfs.copy route=json features=3 type=ave:Flurstueck" in record.getMessage()
        for record in caplog.records
    )
    [layer] = db.layers
    assert set(layer) == LAYER_FIELDS
    assert (layer["name"], layer["feature_layer_type"]) == (
        "ave:Flurstueck",
        "standard",
    )
    assert upstream.requested("GetFeature")
    assert all("Authorization" not in r.headers for r in upstream.requests)


def test_wfs_url_import_without_layer_name_takes_first_type(
    monkeypatch, tmp_path, runner_event_loop
) -> None:
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)
    runner = wfs_runner(tool_settings(), RecordingDb())

    output, metadata = runner.process(
        LayerImportParams(user_id=USER_ID, folder_id=FOLDER_ID, wfs_url=ADDRESS),
        tmp_path,
    )

    assert {q["TYPENAMES"] for q in upstream.requested("GetFeature")} == {
        "ave:Flurstueck"
    }
    assert output.exists()
    assert metadata.format == "wfs"


def test_wfs_url_import_refuses_internal_address(
    monkeypatch, runner_event_loop
) -> None:
    """The guard refuses the address before any socket opens, and the job
    fails with that refusal."""

    def metadata_service(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", metadata_service)
    backend = NeverConnects()
    monkeypatch.setattr(
        source_module,
        "_upstream_client",
        lambda private_hosts: UpstreamClient(
            private_hosts=private_hosts, network_backend=backend
        ),
    )
    runner = wfs_runner(tool_settings(), RecordingDb())

    with pytest.raises(ServiceRefused) as refused:
        runner.run(
            LayerImportParams(
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                wfs_url="http://metadata.example.org/wfs?SERVICE=WFS",
            )
        )

    assert refused.value.reason == "refused_address"
    assert backend.connects == []


def test_import_logs_route(monkeypatch, tmp_path, caplog, runner_event_loop) -> None:
    """A connection's import logs which copy route ran; no line of ours names
    an address, and no line names the sign-in."""
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)
    auth = UpstreamAuth(
        "api_key", "geo.example.org", key=API_KEY, key_in="query", key_name="apikey"
    )
    source = ConnectionSource(
        address=ADDRESS, auth=auth, private_hosts=frozenset(), secrets=auth.secrets()
    )
    runner = wfs_runner(tool_settings(), MagicMock())
    params = LayerImportParams(
        user_id=USER_ID,
        folder_id=FOLDER_ID,
        connection_id=str(uuid.uuid4()),
        type_name="ave:Flurstueck",
    )

    with (
        patch(
            "goatlib.connections.source.load_connection_source",
            new=AsyncMock(return_value=source),
        ),
        caplog.at_level(logging.DEBUG),
    ):
        runner.process(params, tmp_path)

    messages = [record.getMessage() for record in caplog.records]
    assert any("route=json" in message for message in messages)
    ours = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("goatlib")
    ]
    assert ours and not [message for message in ours if "://" in message]
    assert not [message for message in messages if API_KEY in message]
    # The key went to the service with every request.
    assert {query(r).get("APIKEY") for r in upstream.requests} == {API_KEY}


def test_process_routes_a_connection_to_its_import(tmp_path) -> None:
    runner = LayerImportRunner()
    runner.settings = MagicMock()
    runner._import_from_connection = MagicMock(  # type: ignore[method-assign]
        return_value=DatasetMetadata(path="x", source_type="vector", format="parquet")
    )
    runner._import_from_wfs = MagicMock()  # type: ignore[method-assign]
    connection_id = str(uuid.uuid4())

    _, metadata = runner.process(
        LayerImportParams(
            user_id=USER_ID, connection_id=connection_id, type_name="ave:Flurstueck"
        ),
        tmp_path,
    )

    runner._import_from_connection.assert_called_once_with(
        connection_id=connection_id,
        type_name="ave:Flurstueck",
        temp_dir=tmp_path,
        output_path=tmp_path / "output.parquet",
        offer=None,
    )
    runner._import_from_wfs.assert_not_called()
    assert metadata.format == "wfs"


def production_services(monkeypatch) -> tuple[list[dict[str, Any]], list[object]]:
    """The runner's database service as production builds it: a new pool and
    `ToolDatabaseService` on every `_init_db_service`, closed (and the service
    dropped) by the real `_close_db_service`. Returns the fields every
    `create_layer` got and the services built."""
    created: list[dict[str, Any]] = []
    services: list[object] = []

    async def create_layer(self, **fields: Any) -> dict[str, Any] | None:
        created.append(fields)
        return fields.get("style")

    async def init(self) -> None:
        if self.db_service is not None:
            return
        self._db_pool = AsyncMock()
        self.db_service = ToolDatabaseService(self._db_pool, schema="customer")
        services.append(self.db_service)

    monkeypatch.setattr(ToolDatabaseService, "create_layer", create_layer)
    monkeypatch.setattr(LayerImportRunner, "_init_db_service", init)
    return created, services


def test_the_link_reaches_create_layer_on_the_production_path(
    monkeypatch, tmp_path, runner_event_loop
) -> None:
    """`BaseToolRunner.run` closes the database service before the records
    step, which then runs on a new one: a copy from a connection still hands
    `create_layer` its link. An upload import on the same runner afterwards,
    with the earlier run's link still recorded, hands it none."""
    created, services = production_services(monkeypatch)
    on_mock_transport(monkeypatch, Upstream())
    source = ConnectionSource(
        address=ADDRESS,
        auth=UpstreamAuth("none", "geo.example.org"),
        private_hosts=frozenset(),
        secrets=[],
    )
    runner = wfs_runner(tool_settings(), None)
    connection_id = "6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69"

    with patch(
        "goatlib.connections.source.load_connection_source",
        new=AsyncMock(return_value=source),
    ):
        runner.run(
            LayerImportParams(
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                connection_id=connection_id,
                type_name="ave:Flurstueck",
            )
        )

    # One service for the copy, a new one for the records step.
    assert len(services) == 2
    assert runner.db_service is None
    [copy] = created
    assert set(copy) == LAYER_FIELDS | {"connection_id", "resource", "source_version"}
    assert copy["connection_id"] == connection_id
    # The fingerprint of the copied rows (three features), as a refresh computes it.
    assert copy["source_version"].startswith("3:")
    assert copy["resource"] == {
        "type_name": "ave:Flurstueck",
        "srs": "urn:ogc:def:crs:EPSG::25832",
    }

    created.clear()
    assert runner._connection_link is not None
    upload = tmp_path / "counts.parquet"
    with duckdb.connect() as con:
        con.execute(f"COPY (SELECT 1 AS id) TO '{upload}' (FORMAT parquet)")
    report = ConversionReport(
        outputs=[
            ConvertedDataset(
                source=str(upload),
                name="counts",
                path=str(upload),
                metadata=DatasetMetadata(path=str(upload), source_type="vector"),
            )
        ]
    )
    monkeypatch.setattr(runner, "_convert_upload", lambda params, temp_dir: report)

    runner.run(
        LayerImportParams(
            user_id=USER_ID,
            folder_id=FOLDER_ID,
            s3_key=f"users/{USER_ID}/imports/uploads/counts.parquet",
        )
    )

    [layer] = created
    assert set(layer) == LAYER_FIELDS


def test_a_connection_import_is_named_after_its_feature_type() -> None:
    runner = LayerImportRunner()
    runner.settings = MagicMock()
    params = LayerImportParams(
        user_id=USER_ID,
        folder_id=FOLDER_ID,
        connection_id=str(uuid.uuid4()),
        type_name="ave:Flurstueck",
    )

    with patch.object(LayerImportRunner.__bases__[0], "run", return_value={}) as run:
        runner.run(params)

    run.assert_called_once()
    assert params.output_name == "ave:Flurstueck"


def test_the_schedule_reaches_create_layer() -> None:
    """A copy imported with a schedule hands `create_layer` that schedule; one
    imported without hands it none."""
    runner = LayerImportRunner()
    runner._connection_link = _ConnectionLink(
        connection_id="6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69",
        resource={"type_name": "ave:Flurstueck"},
        source_version="3:7:abc",
    )
    base = {
        "user_id": USER_ID,
        "folder_id": FOLDER_ID,
        "connection_id": "6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69",
    }
    plain = runner.layer_link_fields(LayerImportParams(**base))
    assert "schedule" not in plain
    kept = runner.layer_link_fields(
        LayerImportParams(**base, schedule={"freq": "daily", "time": "06:00"})
    )
    assert kept == {
        **plain,
        "schedule": {
            "freq": "daily",
            "time": "06:00",
            "weekday": None,
            "monthday": None,
            "tz": None,
        },
    }


_DDL = f"""
CREATE SCHEMA {SCRATCH};
CREATE TABLE {SCRATCH}.folder (id uuid PRIMARY KEY, space_id uuid NOT NULL);
CREATE TABLE {SCRATCH}.layer (
    id uuid PRIMARY KEY,
    user_id uuid,
    folder_id uuid REFERENCES {SCRATCH}.folder (id),
    space_id uuid,
    name text NOT NULL,
    description text,
    type text NOT NULL,
    data_type text,
    feature_layer_type text,
    feature_layer_geometry_type text,
    extent geometry,
    size bigint,
    other_properties jsonb,
    url text,
    thumbnail_url text,
    tool_type text,
    job_id uuid,
    data_snapshot bigint,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);
CREATE TABLE {SCRATCH}.layer_style (
    id serial PRIMARY KEY,
    layer_id uuid REFERENCES {SCRATCH}.layer (id),
    layer_project_id integer,
    name text NOT NULL,
    document jsonb NOT NULL
);
CREATE UNIQUE INDEX ON {SCRATCH}.layer_style (layer_id) WHERE layer_id IS NOT NULL;
CREATE TABLE {SCRATCH}.connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    parent_id uuid REFERENCES {SCRATCH}.connection (id) ON DELETE CASCADE,
    name text,
    kind text NOT NULL,
    url text NOT NULL,
    config jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    delivery text NOT NULL DEFAULT 'browser',
    status text NOT NULL DEFAULT 'unknown',
    auth_kind text NOT NULL DEFAULT 'none',
    secret_encrypted text,
    user_id uuid,
    space_id uuid,
    folder_id uuid,
    deleted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ON {SCRATCH}.connection (parent_id, kind) WHERE parent_id IS NOT NULL;
CREATE TABLE {SCRATCH}.connection_layer (
    layer_id uuid PRIMARY KEY REFERENCES {SCRATCH}.layer (id) ON DELETE CASCADE,
    connection_id uuid REFERENCES {SCRATCH}.connection (id) ON DELETE SET NULL,
    resource jsonb NOT NULL,
    legend_urls text[],
    styles jsonb,
    state text NOT NULL DEFAULT 'ok',
    updated_at timestamptz NOT NULL DEFAULT now(),
    last_success_at timestamptz,
    source_version text,
    schedule_freq text NOT NULL DEFAULT 'off',
    schedule_time time,
    schedule_weekday smallint,
    schedule_monthday smallint,
    schedule_tz text,
    next_refresh_at timestamptz
);
"""
CHILD_SQL = (
    Path(__file__).resolve().parents[6]
    / "apps"
    / "core"
    / "src"
    / "core"
    / "db"
    / "sql"
    / "functions"
    / "connections"
    / "connection_child.sql"
)
# The layer columns compared between the two imports (`extent` as text).
_LAYER_COLUMNS = (
    "user_id, folder_id, space_id, name, type, data_type, feature_layer_type, "
    "feature_layer_geometry_type, ST_AsText(extent) AS extent, size, "
    "other_properties, url, thumbnail_url, tool_type, job_id, data_snapshot"
)


@pytest.fixture
def scratch_db(runner_event_loop) -> Iterator[tuple[asyncpg.Connection, Any]]:
    loop = runner_event_loop
    try:
        conn = loop.run_until_complete(
            asyncpg.connect(
                host=os.getenv("POSTGRES_SERVER", "localhost"),
                port=int(os.getenv("POSTGRES_PORT", "5432")),
                user=os.getenv("POSTGRES_USER", "postgres"),
                password=os.getenv("POSTGRES_PASSWORD", "postgres"),
                database=DATABASE,
                timeout=5,
            )
        )
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"Postgres not reachable: {exc}")
    transaction = conn.transaction()
    loop.run_until_complete(transaction.start())
    try:
        loop.run_until_complete(conn.execute(_DDL))
        # Core's function, installed as migration 0028 installs it.
        loop.run_until_complete(
            conn.execute(CHILD_SQL.read_text().replace("customer.", f"{SCRATCH}."))
        )
        loop.run_until_complete(
            conn.execute(
                f"INSERT INTO {SCRATCH}.folder (id, space_id) VALUES ($1, $2)",
                uuid.UUID(FOLDER_ID),
                uuid.uuid4(),
            )
        )
        yield conn, loop
    finally:
        loop.run_until_complete(transaction.rollback())
        loop.run_until_complete(conn.close())


@pytest.mark.integration
def test_a_linked_copy_always_gets_its_last_good_read(scratch_db) -> None:
    """The import is a copy's last good read: `last_success_at` is the
    database's clock, equal to the layer's `updated_at`, also when no
    fingerprint was taken. Turning Keep updated on then asks nothing."""
    conn, loop = scratch_db
    connection_id = add_wfs_connection(conn, loop)
    service = ToolDatabaseService(conn, schema=SCRATCH)
    for fingerprint in ("3:7:abc", None):
        layer_id = str(uuid.uuid4())
        loop.run_until_complete(
            service.create_layer(
                layer_id=layer_id,
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                name="Parcels",
                feature_layer_type="standard",
                geometry_type="polygon",
                connection_id=str(connection_id),
                resource={"type_name": "ave:Flurstueck"},
                source_version=fingerprint,
            )
        )
        stamps = loop.run_until_complete(
            conn.fetchrow(
                f"SELECT cl.source_version, cl.last_success_at, l.updated_at "
                f"FROM {SCRATCH}.connection_layer cl "
                f"JOIN {SCRATCH}.layer l ON l.id = cl.layer_id WHERE l.id = $1",
                uuid.UUID(layer_id),
            )
        )
        assert stamps["source_version"] == fingerprint
        assert stamps["last_success_at"] is not None
        assert stamps["last_success_at"] == stamps["updated_at"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("schedule", "zone"),
    [
        ({"freq": "daily", "time": "06:00", "tz": "Europe/Berlin"}, None),
        ({"freq": "weekly", "weekday": 2}, "America/New_York"),
        ({"freq": "off"}, None),
    ],
)
def test_a_copy_keeps_the_schedule_it_was_imported_with(
    scratch_db, monkeypatch, schedule, zone
) -> None:
    """The schedule goes to the copy's `connection_layer` row with its first
    slot after the import, by the database clock, in the schedule's zone or
    else the worker's `TZ`, as the refresh job computes it. Off has no slot."""
    conn, loop = scratch_db
    if zone is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", zone)
    connection_id = add_wfs_connection(conn, loop)
    layer_id = str(uuid.uuid4())
    loop.run_until_complete(
        ToolDatabaseService(conn, schema=SCRATCH).create_layer(
            layer_id=layer_id,
            user_id=USER_ID,
            folder_id=FOLDER_ID,
            name="Parcels",
            feature_layer_type="standard",
            geometry_type="polygon",
            connection_id=str(connection_id),
            resource={"type_name": "ave:Flurstueck"},
            schedule=schedule,
        )
    )
    row = loop.run_until_complete(
        conn.fetchrow(
            f"SELECT cl.*, l.updated_at FROM {SCRATCH}.connection_layer cl "
            f"JOIN {SCRATCH}.layer l ON l.id = cl.layer_id WHERE l.id = $1",
            uuid.UUID(layer_id),
        )
    )
    stored = Schedule.model_validate(schedule)
    assert row["schedule_freq"] == stored.freq
    assert (
        row["schedule_time"].strftime("%H:%M") if row["schedule_time"] else None
    ) == stored.time
    assert row["schedule_weekday"] == stored.weekday
    assert row["schedule_monthday"] == stored.monthday
    assert row["schedule_tz"] == stored.tz
    assert row["next_refresh_at"] == next_refresh_at(
        stored, uuid.UUID(layer_id), after=row["updated_at"], default_tz=zone
    )
    if stored.freq == "off":
        assert row["next_refresh_at"] is None
    else:
        assert row["next_refresh_at"] > row["updated_at"]


def test_create_layer_refuses_a_broken_schedule(runner_event_loop) -> None:
    """`create_layer` checks the schedule before anything is written."""
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value={"space_id": uuid.uuid4()})
    pool.acquire = MagicMock(side_effect=AssertionError("nothing is written"))
    db = ToolDatabaseService(pool, schema="customer")
    with pytest.raises(ValueError):
        runner_event_loop.run_until_complete(
            db.create_layer(
                layer_id=str(uuid.uuid4()),
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                name="Parcels",
                geometry_type="POINT",
                connection_id="6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69",
                resource={"type_name": "ave:Flurstueck"},
                schedule={"freq": "weekly"},
            )
        )
    pool.acquire.assert_not_called()


def add_wfs_connection(conn: asyncpg.Connection, loop: Any) -> uuid.UUID:
    connection_id = uuid.uuid4()
    loop.run_until_complete(
        conn.execute(
            f"INSERT INTO {SCRATCH}.connection "
            "(id, kind, url, config, auth_kind, secret_encrypted) "
            "VALUES ($1, 'wfs', $2, $3::jsonb, 'api_key', 'never-read')",
            connection_id,
            ADDRESS,
            json.dumps({"api_key_in": "query", "api_key_name": "apikey"}),
        )
    )
    return connection_id


def grant_for(monkeypatch: pytest.MonkeyPatch, connection_id: uuid.UUID) -> None:
    """The job holds the grant processes issued for the connection: its
    sign-in comes from there, nothing is decrypted in the job."""
    monkeypatch.setattr(
        grants,
        "_entered",
        GrantBundle(
            connection_id=str(connection_id),
            signin=SignIn(
                auth_kind="api_key",
                key=API_KEY,
                hosts=("geo.example.org",),
                https_only=True,
            ),
            db=DbLogin(
                user="goat_job_x",
                password="pw",
                valid_until=datetime(2026, 12, 1, tzinfo=UTC),
            ),
            storage=None,
        ),
    )


@pytest.mark.integration
def test_import_with_connection_writes_connection_layer(
    scratch_db, monkeypatch
) -> None:
    """A copy from a connection writes the layer row a `wfs_url` import of
    the same service writes, no service keys in it and no `data_type`; its
    link to the connection is its `connection_layer` row."""
    conn, loop = scratch_db
    settings = tool_settings(customer_schema=SCRATCH)
    connection_id = add_wfs_connection(conn, loop)
    grant_for(monkeypatch, connection_id)

    plain_upstream = Upstream()
    on_mock_transport(monkeypatch, plain_upstream)
    by_address = wfs_runner(settings, ToolDatabaseService(conn, schema=SCRATCH)).run(
        LayerImportParams(
            user_id=USER_ID,
            folder_id=FOLDER_ID,
            wfs_url=ADDRESS,
            wfs_layer_name="ave:Flurstueck",
        )
    )
    signed_upstream = Upstream()
    on_mock_transport(monkeypatch, signed_upstream)
    by_connection = wfs_runner(settings, ToolDatabaseService(conn, schema=SCRATCH)).run(
        LayerImportParams(
            user_id=USER_ID,
            folder_id=FOLDER_ID,
            connection_id=str(connection_id),
            type_name="ave:Flurstueck",
        )
    )

    def layer(layer_id: str) -> dict[str, Any]:
        row = loop.run_until_complete(
            conn.fetchrow(
                f"SELECT {_LAYER_COLUMNS} FROM {SCRATCH}.layer WHERE id = $1",
                uuid.UUID(layer_id),
            )
        )
        return dict(row)

    copy, plain = layer(by_connection["layer_id"]), layer(by_address["layer_id"])
    assert copy["data_type"] is None
    assert copy["other_properties"] is None
    assert copy == plain
    links = loop.run_until_complete(
        conn.fetch(
            f"SELECT layer_id, connection_id, resource, state "
            f"FROM {SCRATCH}.connection_layer"
        )
    )
    assert [
        (str(r["layer_id"]), r["connection_id"], json.loads(r["resource"]), r["state"])
        for r in links
    ] == [
        (
            by_connection["layer_id"],
            connection_id,
            {"type_name": "ave:Flurstueck", "srs": "urn:ogc:def:crs:EPSG::25832"},
            "ok",
        )
    ]
    # The copy's fingerprint, with the layer's own clock as its last good
    # read: the first refresh can find the source unchanged.
    stamps = loop.run_until_complete(
        conn.fetchrow(
            f"SELECT cl.source_version, cl.last_success_at, l.updated_at "
            f"FROM {SCRATCH}.connection_layer cl "
            f"JOIN {SCRATCH}.layer l ON l.id = cl.layer_id"
        )
    )
    assert stamps["source_version"].startswith("3:")
    assert stamps["last_success_at"] == stamps["updated_at"]
    # Only the connection's import signed its requests.
    assert {query(r).get("APIKEY") for r in signed_upstream.requests} == {API_KEY}
    assert {query(r).get("APIKEY") for r in plain_upstream.requests} == {None}


@pytest.mark.integration
def test_a_link_that_cannot_be_written_writes_no_layer(scratch_db) -> None:
    """The layer, its default style and its link are one transaction."""
    conn, loop = scratch_db
    db = ToolDatabaseService(conn, schema=SCRATCH)
    layer_id = str(uuid.uuid4())

    with pytest.raises(asyncpg.ForeignKeyViolationError):
        loop.run_until_complete(
            db.create_layer(
                layer_id=layer_id,
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                name="Parcels",
                feature_layer_type="standard",
                geometry_type="POINT",
                connection_id=str(uuid.uuid4()),
                resource={"type_name": "ave:Flurstueck"},
            )
        )

    for table in ("layer", "layer_style", "connection_layer"):
        count = loop.run_until_complete(
            conn.fetchval(f"SELECT count(*) FROM {SCRATCH}.{table}")
        )
        assert count == 0, table


@pytest.mark.parametrize(
    ("connection_id", "resource"),
    [
        ("6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69", None),
        (None, {"type_name": "ave:Flurstueck"}),
        ("6b0d3a52-9a51-4f2b-8f0f-3c1d2e4b5a69", {"layers": ["ave:Flurstueck"]}),
    ],
    ids=["no resource", "no connection", "no WFS resource"],
)
def test_a_link_needs_a_connection_and_a_valid_resource(
    connection_id, resource, runner_event_loop
) -> None:
    """Refused before anything is written."""
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value={"space_id": uuid.uuid4()})
    pool.acquire = MagicMock(side_effect=AssertionError("nothing is written"))
    db = ToolDatabaseService(pool, schema="customer")

    with pytest.raises(ValueError):
        runner_event_loop.run_until_complete(
            db.create_layer(
                layer_id=str(uuid.uuid4()),
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                name="Parcels",
                geometry_type="POINT",
                connection_id=connection_id,
                resource=resource,
            )
        )
    pool.acquire.assert_not_called()


def add_ogc_entry(conn: asyncpg.Connection, loop: Any) -> uuid.UUID:
    """An OGC services entry signed in with an API key, whose WFS offer is
    `ADDRESS`; it has no services yet."""
    entry_id = uuid.uuid4()
    offers = [
        {"kind": "wms", "url": "https://geo.example.org/geobasis/wms", "count": 1},
        {"kind": "wfs", "url": ADDRESS, "count": 1, "protocol": "wfs"},
    ]
    loop.run_until_complete(
        conn.execute(
            f"INSERT INTO {SCRATCH}.connection "
            "(id, name, kind, url, config, delivery, auth_kind, secret_encrypted) "
            "VALUES ($1, 'Geoportal', 'ogc', $2, $3::jsonb, 'server', 'api_key', "
            "'never-read')",
            entry_id,
            "https://geo.example.org/geobasis/ows",
            json.dumps(
                {"api_key_in": "query", "api_key_name": "apikey", "offers": offers}
            ),
        )
    )
    return entry_id


@pytest.mark.integration
def test_layer_import_creates_wfs_child(scratch_db, monkeypatch) -> None:
    """A copy from the WFS offer of an OGC services entry: the job makes the
    entry's WFS service with core's `connection_child` (at the offer's
    address, delivery and owner from the entry) before it writes the layer,
    reads it with the entry's sign-in, and links the layer to the service.
    A second copy reuses the service."""
    conn, loop = scratch_db
    settings = tool_settings(customer_schema=SCRATCH)
    entry_id = add_ogc_entry(conn, loop)
    grant_for(monkeypatch, entry_id)
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)

    results = [
        wfs_runner(settings, ToolDatabaseService(conn, schema=SCRATCH)).run(
            LayerImportParams(
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                connection_id=str(entry_id),
                offer="wfs",
                type_name="ave:Flurstueck",
            )
        )
        for _ in range(2)
    ]

    children = loop.run_until_complete(
        conn.fetch(
            f"SELECT id, kind, url, config, delivery, name FROM {SCRATCH}.connection "
            "WHERE parent_id = $1",
            entry_id,
        )
    )
    assert [
        (c["kind"], c["url"], json.loads(c["config"]), c["delivery"], c["name"])
        for c in children
    ] == [("wfs", ADDRESS, {"protocol": "wfs"}, "server", "Geoportal")]
    links = loop.run_until_complete(
        conn.fetch(
            f"SELECT layer_id, connection_id FROM {SCRATCH}.connection_layer "
            "ORDER BY layer_id"
        )
    )
    assert sorted(str(r["layer_id"]) for r in links) == sorted(
        r["layer_id"] for r in results
    )
    assert {r["connection_id"] for r in links} == {children[0]["id"]}
    # The entry's sign-in signed every request.
    assert {query(r).get("APIKEY") for r in upstream.requests} == {API_KEY}


def test_offer_needs_a_connection() -> None:
    with pytest.raises(ValidationError):
        LayerImportParams(user_id=USER_ID, folder_id=FOLDER_ID, offer="wfs")
    with pytest.raises(ValidationError):
        LayerImportParams(
            user_id=USER_ID,
            folder_id=FOLDER_ID,
            connection_id=str(uuid.uuid4()),
            offer="wms",
        )


@pytest.mark.integration
def test_an_entry_without_the_offer_copies_nothing(
    scratch_db, monkeypatch, tmp_path
) -> None:
    """An entry whose offers hold no WFS: the job fails before any request
    or service row."""
    conn, loop = scratch_db
    entry_id = add_ogc_entry(conn, loop)
    loop.run_until_complete(
        conn.execute(
            f"UPDATE {SCRATCH}.connection SET config = jsonb_set(config, "
            "'{offers}', '[]'::jsonb) WHERE id = $1",
            entry_id,
        )
    )
    grant_for(monkeypatch, entry_id)
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)
    runner = wfs_runner(
        tool_settings(customer_schema=SCRATCH),
        ToolDatabaseService(conn, schema=SCRATCH),
    )
    with pytest.raises(ValueError, match="does not offer"):
        runner.process(
            LayerImportParams(
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                connection_id=str(entry_id),
                offer="wfs",
            ),
            tmp_path,
        )
    assert upstream.requests == []
    count = loop.run_until_complete(
        conn.fetchval(
            f"SELECT count(*) FROM {SCRATCH}.connection WHERE parent_id = $1",
            entry_id,
        )
    )
    assert count == 0


@pytest.mark.integration
def test_a_trashed_entry_copies_nothing(scratch_db, monkeypatch, tmp_path) -> None:
    """An entry in the trash is gone for the job: no request, no service."""
    conn, loop = scratch_db
    entry_id = add_ogc_entry(conn, loop)
    loop.run_until_complete(
        conn.execute(
            f"UPDATE {SCRATCH}.connection SET deleted_at = now() WHERE id = $1",
            entry_id,
        )
    )
    grant_for(monkeypatch, entry_id)
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)
    runner = wfs_runner(
        tool_settings(customer_schema=SCRATCH),
        ToolDatabaseService(conn, schema=SCRATCH),
    )
    with pytest.raises(ValueError, match="^Connection not found$"):
        runner.process(
            LayerImportParams(
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                connection_id=str(entry_id),
                offer="wfs",
            ),
            tmp_path,
        )
    assert upstream.requests == []
    count = loop.run_until_complete(
        conn.fetchval(
            f"SELECT count(*) FROM {SCRATCH}.connection WHERE parent_id = $1",
            entry_id,
        )
    )
    assert count == 0


@pytest.mark.integration
def test_an_offer_needs_an_entry(scratch_db, monkeypatch, tmp_path) -> None:
    """`offer` with a standalone WFS: refused for what it is, no service."""
    conn, loop = scratch_db
    connection_id = add_wfs_connection(conn, loop)
    grant_for(monkeypatch, connection_id)
    upstream = Upstream()
    on_mock_transport(monkeypatch, upstream)
    runner = wfs_runner(
        tool_settings(customer_schema=SCRATCH),
        ToolDatabaseService(conn, schema=SCRATCH),
    )
    with pytest.raises(ValueError, match="^Only an OGC services entry"):
        runner.process(
            LayerImportParams(
                user_id=USER_ID,
                folder_id=FOLDER_ID,
                connection_id=str(connection_id),
                offer="wfs",
            ),
            tmp_path,
        )
    assert upstream.requests == []
