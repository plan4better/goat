"""Unit tests for ProjectExport tool.

Tests the project export functionality including:
- Parameter validation
- SHA-256 hash computation
- JSON writing
- Layer data export
- S3 asset fetching
- Full export run producing a valid ZIP
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from goatlib.tools.project_export import (
    ProjectExportParams,
    ProjectExportRunner,
    archive_files,
)
from goatlib.tools.project_schemas import FORMAT_VERSION


class TestProjectExportParams:
    """Test parameter validation."""

    def test_valid_params(self) -> None:
        """Basic param construction works with just project_id."""
        params = ProjectExportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            project_id="00000000-0000-0000-0000-000000000002",
        )
        assert params.user_id == "00000000-0000-0000-0000-000000000001"
        assert params.project_id == "00000000-0000-0000-0000-000000000002"

    def test_default_optional_fields(self) -> None:
        """Optional fields default correctly."""
        params = ProjectExportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            project_id="00000000-0000-0000-0000-000000000002",
        )
        assert params.source_instance is None


class TestProjectExportRunner:
    """Test runner methods."""

    @pytest.fixture()
    def runner(self) -> ProjectExportRunner:
        """Create runner with mocked settings."""
        runner = ProjectExportRunner()
        settings = MagicMock()
        settings.s3_bucket_name = "test-bucket"
        settings.customer_schema = "customer"
        settings.postgres_server = "localhost"
        settings.postgres_port = 5432
        settings.postgres_user = "test"
        settings.postgres_password = "test"
        settings.postgres_db = "test"
        runner.settings = settings
        runner._duckdb_con = MagicMock()
        runner._s3_client = MagicMock()
        return runner

    def test_compute_sha256(self, runner: ProjectExportRunner) -> None:
        """Verify hash computation on a real temp file."""
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as tmp:
            tmp.write(b"hello world")
            tmp_path = Path(tmp.name)

        try:
            result = runner._compute_sha256(tmp_path)
            expected = hashlib.sha256(b"hello world").hexdigest()
            assert result == f"sha256:{expected}"
        finally:
            tmp_path.unlink()

    def test_write_json(self, runner: ProjectExportRunner) -> None:
        """Verify JSON writing to temp dir."""
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "subdir" / "test.json"
            data = {"key": "value", "number": 42}
            runner._write_json(data, out_path)

            assert out_path.exists()
            with open(out_path) as f:
                loaded = json.load(f)
            assert loaded == data

    def test_export_layer_data_table_not_found(
        self, runner: ProjectExportRunner
    ) -> None:
        """When DuckLake table doesn't exist, returns 0."""
        runner._duckdb_con.execute.return_value.fetchone.return_value = (0,)

        with tempfile.TemporaryDirectory() as tmp:
            output_path = Path(tmp) / "data.parquet"
            row_count = runner._export_layer_data(
                layer_id="00000000-0000-0000-0000-000000000002",
                owner_id="00000000-0000-0000-0000-000000000001",
                output_path=output_path,
            )

        assert row_count == 0

    def test_fetch_s3_asset_success(self, runner: ProjectExportRunner) -> None:
        """Successful S3 download."""
        with tempfile.TemporaryDirectory() as tmp:
            output_path = Path(tmp) / "asset.png"
            result = runner._fetch_s3_asset("assets/test.png", output_path)

        assert result is True
        runner._s3_client.download_file.assert_called_once_with(
            Bucket="test-bucket",
            Key="assets/test.png",
            Filename=str(output_path),
        )

    def test_fetch_s3_asset_failure(self, runner: ProjectExportRunner) -> None:
        """S3 download fails gracefully (returns False)."""
        runner._s3_client.download_file.side_effect = Exception("Network error")

        with tempfile.TemporaryDirectory() as tmp:
            output_path = Path(tmp) / "asset.png"
            result = runner._fetch_s3_asset("assets/test.png", output_path)

        assert result is False

    def test_run_creates_valid_zip(self, runner: ProjectExportRunner) -> None:
        """Full run() produces a valid ZIP with expected structure."""
        layer_id = "00000000-0000-0000-0000-aaaaaaaaaaaa"
        user_id = "00000000-0000-0000-0000-000000000001"

        params = ProjectExportParams(
            user_id=user_id,
            project_id="00000000-0000-0000-0000-000000000099",
        )

        # Mock _gather_metadata to return test data (no real DB needed)
        mock_metadata = {
            "project_metadata": {"name": "Test Project", "description": "desc"},
            "layers": [
                {
                    "id": layer_id,
                    "name": "My Layer",
                    "type": "feature",
                    "user_id": user_id,
                }
            ],
            "layer_project_links": [
                {"layer_id": layer_id, "name": "My Layer", "order": 0},
            ],
            "layer_groups": [
                {"id": "g1", "name": "Group 1", "order": 0},
            ],
            "workflows": [],
            "reports": [],
            "assets": [],
            "asset_s3_keys": [],
            "thumbnail_s3_key": None,
        }

        # Mock DuckDB - table exists check
        mock_con = runner._duckdb_con
        mock_con.execute.return_value.fetchone.return_value = (1,)
        mock_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("name", "VARCHAR"),
            ("geometry", "GEOMETRY"),
        ]

        # Mock write_optimized_parquet to create a dummy parquet file
        with (
            patch("goatlib.io.parquet.write_optimized_parquet") as mock_wp,
            patch.object(
                runner,
                "_gather_metadata",
                new_callable=AsyncMock,
                return_value=mock_metadata,
            ),
        ):

            def side_effect(
                con: MagicMock,
                source: str,
                output_path: str,
                geometry_column: str,
            ) -> int:
                Path(output_path).touch()
                return 10

            mock_wp.side_effect = side_effect

            # Mock S3 upload (capture the uploaded bytes)
            uploaded_data: dict[str, bytes] = {}

            def mock_put_object(**kwargs: object) -> None:
                body = kwargs["Body"]
                uploaded_data["zip"] = body.read()  # type: ignore[union-attr]

            runner._s3_client.put_object.side_effect = mock_put_object

            # Mock presigned URL generation
            mock_public_client = MagicMock()
            mock_public_client.generate_presigned_url.return_value = (
                "https://s3.example.com/presigned"
            )
            runner.settings.get_s3_public_client.return_value = mock_public_client

            result = runner.run(params)

        # Verify S3 upload was called with correct content type
        call_kwargs = runner._s3_client.put_object.call_args
        assert call_kwargs is not None
        assert call_kwargs.kwargs.get("ContentType") == "application/zip"
        assert call_kwargs.kwargs.get("Bucket") == "test-bucket"
        s3_key = call_kwargs.kwargs.get("Key")
        assert s3_key is not None
        assert s3_key.startswith(f"exports/{user_id}/")
        assert s3_key.endswith(".zip")

        # Verify presigned URL was generated
        mock_public_client.generate_presigned_url.assert_called_once()

        # Verify output
        assert "s3_key" in result
        assert "presigned_url" in result
        assert result["presigned_url"] == "https://s3.example.com/presigned"

        # Verify ZIP contents
        assert "zip" in uploaded_data
        import io

        with zipfile.ZipFile(io.BytesIO(uploaded_data["zip"])) as zf:
            names = zf.namelist()
            assert "manifest.json" in names
            assert "project.json" in names
            assert "layers/index.json" in names
            assert "layer_groups.json" in names
            assert "layer_project_links.json" in names
            assert f"layers/{layer_id}/metadata.json" in names
            # Format 1.1: per-layer project_link.json is no longer written
            assert f"layers/{layer_id}/project_link.json" not in names

            # Check manifest
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["format_version"] == "1.3"
            assert manifest["project_name"] == "Test Project"
            assert manifest["layer_count"] == 1

    ICON_ID = "00000000-0000-0000-0000-0000000000a1"
    IMAGE_ID = "00000000-0000-0000-0000-0000000000b1"

    def _metadata(self) -> dict[str, Any]:
        def entry(asset_id: str, name: str, asset_type: str) -> dict[str, Any]:
            return {
                "id": asset_id,
                "s3_key": f"goat/prod/users/u/{asset_type}/{name}",
                "file_name": name,
                "mime_type": "image/png",
                "asset_type": asset_type,
                "archive_path": f"assets/{asset_id}{Path(name).suffix}",
            }

        return {
            "project_metadata": {"name": "P"},
            "layers": [],
            "layer_project_links": [],
            "layer_groups": [],
            "workflows": [],
            "reports": [],
            "assets": [
                entry(self.ICON_ID, "a.png", "icon"),
                entry(self.IMAGE_ID, "b.png", "image"),
            ],
            "asset_s3_keys": [],
            "thumbnail_s3_key": "thumbnails/projects/p.png",
        }

    def _run(
        self, runner: ProjectExportRunner, params: ProjectExportParams
    ) -> zipfile.ZipFile:
        """Run the export with `_metadata`; the uploaded ZIP."""
        import io

        runner._s3_client.download_file.side_effect = lambda **kw: Path(
            kw["Filename"]
        ).write_bytes(b"thumb")
        uploaded: dict[str, bytes] = {}
        runner._s3_client.put_object.side_effect = lambda **kw: uploaded.update(
            zip=kw["Body"].read()
        )
        public = runner.settings.get_s3_public_client.return_value
        public.generate_presigned_url.return_value = "https://s3.example.com/p"
        with patch.object(
            runner,
            "_gather_metadata",
            new_callable=AsyncMock,
            return_value=self._metadata(),
        ):
            runner.run(params)
        return zipfile.ZipFile(io.BytesIO(uploaded["zip"]))

    def test_run_fetches_uploads_through_core_as_the_user(
        self, runner: ProjectExportRunner, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Icons and images come through core's public file route, with no
        token: the export never acts as the user. The thumbnail is a data
        bucket object."""
        core = MagicMock()
        core.download_upload.side_effect = lambda asset_id, dest: dest.write_bytes(
            asset_id.encode()
        )
        params = ProjectExportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            project_id="00000000-0000-0000-0000-000000000099",
            core_url="http://core:8000",
        )
        with (
            patch(
                "goatlib.tools.project_export.CoreSession",
                return_value=core,
            ) as session,
            caplog.at_level("WARNING"),
        ):
            zf = self._run(runner, params)

        session.assert_called_once_with("http://core:8000", None)
        assert [c.args[0] for c in core.download_upload.call_args_list] == [
            self.ICON_ID,
            self.IMAGE_ID,
        ]
        assert zf.read(f"assets/{self.ICON_ID}.png") == self.ICON_ID.encode()
        assert zf.read(f"assets/{self.IMAGE_ID}.png") == self.IMAGE_ID.encode()
        assert zf.read("assets/thumbnail.png") == b"thumb"
        core.close.assert_called_once()

    def test_a_failed_download_leaves_that_file_out(
        self, runner: ProjectExportRunner, caplog: pytest.LogCaptureFixture
    ) -> None:
        core = MagicMock()
        core.download_upload.side_effect = RuntimeError("404")
        params = ProjectExportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            project_id="00000000-0000-0000-0000-000000000099",
            core_url="http://core:8000",
        )
        with (
            patch(
                "goatlib.tools.project_export.CoreSession",
                return_value=core,
            ),
            caplog.at_level("WARNING"),
        ):
            zf = self._run(runner, params)
        assert f"assets/{self.ICON_ID}.png" not in zf.namelist()
        assert any(self.ICON_ID in r.getMessage() for r in caplog.records)

    def test_without_cores_address_uploads_stay_out_with_a_warning(
        self, runner: ProjectExportRunner, caplog: pytest.LogCaptureFixture
    ) -> None:
        params = ProjectExportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            project_id="00000000-0000-0000-0000-000000000099",
        )
        with caplog.at_level("WARNING"):
            zf = self._run(runner, params)
        runner._s3_client.download_file.assert_called_once()
        assert f"assets/{self.ICON_ID}.png" not in zf.namelist()
        assert any(self.ICON_ID in r.getMessage() for r in caplog.records)
        # The index still names the uploads the project uses.
        index = json.loads(zf.read("assets/index.json"))
        assert [a["id"] for a in index["assets"]] == [self.ICON_ID, self.IMAGE_ID]

    async def test_gather_metadata_includes_field_config(
        self, runner: ProjectExportRunner
    ) -> None:
        """Layer metadata carries `field_config` (formula/computed columns).

        Regression: the layer SELECT omitted `field_config`, so formula
        columns, computed kinds (area/perimeter/length) and per-field
        display config were dropped from the archive.
        """
        layer_id = uuid.UUID("00000000-0000-0000-0000-aaaaaaaaaaaa")
        project_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
        user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")

        field_config = {
            "risk_score": {
                "kind": "formula",
                "formula": "(CASE WHEN broken THEN 1 ELSE 0 END) * 3000",
                "depends_on": ["broken"],
                "is_computed": True,
                "output_kind": "number",
                "display_config": {"decimals": 2},
            }
        }

        layer_row: dict[str, Any] = {
            "id": layer_id,
            "name": "My Layer",
            "description": None,
            "type": "feature",
            "url": None,
            "data_type": None,
            "feature_layer_type": "standard",
            "feature_layer_geometry_type": "point",
            "tool_type": None,
            "job_id": None,
            "style": None,
            "other_properties": None,
            "size": None,
            "thumbnail_url": None,
            "tags": None,
            "public_read": False,
            "user_id": user_id,
            "folder_id": uuid.UUID("00000000-0000-0000-0000-ffffffffffff"),
            "field_config": field_config,
            "is_catalog": False,
            "can_edit": None,
        }

        queries: list[str] = []

        async def fake_fetchrow(query: str, *args: object) -> dict[str, Any] | None:
            queries.append(query)
            if "FROM customer.project" in query:
                return {
                    "id": project_id,
                    "user_id": user_id,
                    "name": "Test Project",
                    "description": None,
                    "basemap": None,
                    "locale": None,
                    "scene": None,
                    "custom_basemaps": None,
                    "max_extent": None,
                    "builder_config": None,
                    "tags": None,
                    "thumbnail_url": None,
                }
            return None

        link_row: dict[str, Any] = {
            "id": 101,
            "layer_id": layer_id,
            "project_id": project_id,
            "layer_project_group_id": None,
            "order": 0,
            "name": "My Layer",
            "other_properties": None,
            "query": None,
            "charts": None,
            "styles": [],
            "visible": True,
            "position": "top",
            "time_value": None,
            "legend_expanded": True,
        }

        async def fake_fetch(query: str, *args: object) -> list[dict[str, Any]]:
            queries.append(query)
            if "FROM customer.layer_project lp\n" in query:
                return [link_row]
            if "FROM customer.layer l\n" in query:
                return [layer_row]
            return []

        conn = AsyncMock()
        conn.fetchrow = AsyncMock(side_effect=fake_fetchrow)
        conn.fetch = AsyncMock(side_effect=fake_fetch)
        conn.set_type_codec = AsyncMock()
        conn.close = AsyncMock()

        with patch("goatlib.tools.project_export.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=conn)
            metadata = await runner._gather_metadata(str(project_id), str(user_id))

        layer_select = next(q for q in queries if "FROM customer.layer l\n" in q)
        assert "field_config" in layer_select, (
            "layer SELECT must request field_config, got:\n" + layer_select
        )
        assert metadata["layers"][0]["field_config"] == field_config

    @pytest.mark.parametrize(
        ("thumbnail_url", "expected_key"),
        [
            ("thumbnails/projects/p_abc.png", "thumbnails/projects/p_abc.png"),
            ("/assets/img/goat_new_project_artwork.png", None),
            ("https://assets.example.org/img/goat_new_project_artwork.png", None),
            (None, None),
        ],
    )
    async def test_only_a_bucket_thumbnail_is_exported(
        self,
        runner: ProjectExportRunner,
        thumbnail_url: str | None,
        expected_key: str | None,
    ) -> None:
        """A URL or a root-relative artwork path is not an object in the bucket."""
        project_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
        user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")

        async def fake_fetchrow(query: str, *args: object) -> dict[str, Any] | None:
            if "FROM customer.project" in query:
                return {
                    "id": project_id,
                    "user_id": user_id,
                    "name": "Test Project",
                    "description": None,
                    "basemap": None,
                    "locale": None,
                    "scene": None,
                    "custom_basemaps": None,
                    "max_extent": None,
                    "builder_config": None,
                    "tags": None,
                    "thumbnail_url": thumbnail_url,
                }
            return None

        conn = AsyncMock()
        conn.fetchrow = AsyncMock(side_effect=fake_fetchrow)
        conn.fetch = AsyncMock(return_value=[])
        conn.set_type_codec = AsyncMock()
        conn.close = AsyncMock()

        with patch("goatlib.tools.project_export.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=conn)
            metadata = await runner._gather_metadata(str(project_id), str(user_id))

        assert metadata["thumbnail_s3_key"] == expected_key

    def test_run_preserves_multiple_links_for_same_layer(
        self, runner: ProjectExportRunner
    ) -> None:
        """A project with N layer_project links to the same dataset exports all N.

        Regression: previously the export deduplicated links by layer_id, so
        only one link survived. The archive must preserve every link.
        """
        layer_id = "00000000-0000-0000-0000-aaaaaaaaaaaa"
        user_id = "00000000-0000-0000-0000-000000000001"

        params = ProjectExportParams(
            user_id=user_id,
            project_id="00000000-0000-0000-0000-000000000099",
        )

        # Two layer_project rows pointing at the same layer with different
        # styling/query — the common "same dataset, two views" pattern.
        mock_metadata = {
            "project_metadata": {"name": "Dup Project"},
            "layers": [
                {
                    "id": layer_id,
                    "name": "Shared Dataset",
                    "type": "feature",
                    "user_id": user_id,
                }
            ],
            "layer_project_links": [
                {
                    "id": 101,
                    "layer_id": layer_id,
                    "name": "View A",
                    "order": 0,
                    "query": {"op": "=", "args": [{"property": "status"}, "active"]},
                },
                {
                    "id": 102,
                    "layer_id": layer_id,
                    "name": "View B",
                    "order": 1,
                    "query": {"op": "=", "args": [{"property": "status"}, "archived"]},
                },
            ],
            "layer_groups": [],
            "workflows": [],
            "reports": [],
            "assets": [],
            "asset_s3_keys": [],
            "thumbnail_s3_key": None,
        }

        mock_con = runner._duckdb_con
        mock_con.execute.return_value.fetchone.return_value = (1,)
        mock_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("name", "VARCHAR"),
            ("geometry", "GEOMETRY"),
        ]

        uploaded: dict[str, bytes] = {}

        def mock_put_object(**kwargs: object) -> None:
            uploaded["zip"] = kwargs["Body"].read()  # type: ignore[union-attr]

        runner._s3_client.put_object.side_effect = mock_put_object
        mock_public_client = MagicMock()
        mock_public_client.generate_presigned_url.return_value = "https://x"
        runner.settings.get_s3_public_client.return_value = mock_public_client

        with (
            patch("goatlib.io.parquet.write_optimized_parquet") as mock_wp,
            patch.object(
                runner,
                "_gather_metadata",
                new_callable=AsyncMock,
                return_value=mock_metadata,
            ),
        ):

            def parquet_side_effect(
                con: MagicMock,
                source: str,
                output_path: str,
                geometry_column: str,
            ) -> int:
                Path(output_path).touch()
                return 5

            mock_wp.side_effect = parquet_side_effect
            runner.run(params)

        import io

        with zipfile.ZipFile(io.BytesIO(uploaded["zip"])) as zf:
            names = zf.namelist()

            # The new archive layout puts links in a single root file.
            assert (
                "layer_project_links.json" in names
            ), f"Expected layer_project_links.json in archive, got: {sorted(names)}"

            links_payload = json.loads(zf.read("layer_project_links.json"))
            links = links_payload["links"]

            # Both links must be present — not collapsed to one.
            assert (
                len(links) == 2
            ), f"Expected 2 layer_project links, got {len(links)}: {links}"

            # Each link carries its layer_id and unique fields.
            assert all(lk["layer_id"] == layer_id for lk in links)
            names_in_archive = {lk["name"] for lk in links}
            assert names_in_archive == {"View A", "View B"}

            # The unique dataset still appears once in the layer index.
            layer_index = json.loads(zf.read("layers/index.json"))
            assert len(layer_index["layers"]) == 1
            assert layer_index["layers"][0]["id"] == layer_id


def _project_row(project_id: uuid.UUID, owner_id: uuid.UUID) -> dict[str, Any]:
    return {
        "id": project_id,
        "user_id": owner_id,
        "name": "Shared Project",
        "description": None,
        "basemap": None,
        "locale": "de",
        "scene": {"terrain": {"exaggeration": 2}},
        "custom_basemaps": None,
        "max_extent": None,
        "builder_config": None,
        "tags": None,
        "thumbnail_url": None,
    }


async def _gather_with_view_rows(
    runner: ProjectExportRunner,
    project_id: uuid.UUID,
    owner_id: uuid.UUID,
    exporter_id: uuid.UUID,
    view_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run `_gather_metadata` against a project with the given user_project rows."""

    async def fake_fetchrow(query: str, *args: object) -> dict[str, Any] | None:
        if "FROM customer.project" in query:
            return _project_row(project_id, owner_id)
        return None

    async def fake_fetch(query: str, *args: object) -> list[dict[str, Any]]:
        if "FROM customer.user_project" in query:
            wanted = set(args[1])  # type: ignore[arg-type]
            return [r for r in view_rows if r["user_id"] in wanted]
        return []

    conn = AsyncMock()
    conn.fetchrow = AsyncMock(side_effect=fake_fetchrow)
    conn.fetch = AsyncMock(side_effect=fake_fetch)
    conn.set_type_codec = AsyncMock()
    conn.close = AsyncMock()

    with patch("goatlib.tools.project_export.asyncpg") as mock_asyncpg:
        mock_asyncpg.connect = AsyncMock(return_value=conn)
        return await runner._gather_metadata(str(project_id), str(exporter_id))


class TestExportInitialViewState:
    """Which `user_project` row the archive's `initial_view_state` comes from.

    Regression: exporting a project the exporter did not own and had never
    opened wrote `initial_view_state: null`; the importer then inserted that
    into a NOT NULL column and the whole import rolled back.
    """

    project_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
    owner_id = uuid.UUID("00000000-0000-0000-0000-000000000011")
    exporter_id = uuid.UUID("00000000-0000-0000-0000-000000000022")
    owner_view = {"zoom": 12, "latitude": 52.5, "longitude": 13.4}
    exporter_view = {"zoom": 9, "latitude": 48.1, "longitude": 11.6}

    @pytest.fixture()
    def runner(self) -> ProjectExportRunner:
        runner = ProjectExportRunner()
        settings = MagicMock()
        settings.customer_schema = "customer"
        runner.settings = settings
        return runner

    @pytest.mark.asyncio
    async def test_exporter_own_row_wins(self, runner: ProjectExportRunner) -> None:
        metadata = await _gather_with_view_rows(
            runner,
            self.project_id,
            self.owner_id,
            self.exporter_id,
            [
                {"user_id": self.owner_id, "initial_view_state": self.owner_view},
                {"user_id": self.exporter_id, "initial_view_state": self.exporter_view},
            ],
        )
        assert metadata["project_metadata"]["initial_view_state"] == self.exporter_view

    @pytest.mark.asyncio
    async def test_falls_back_to_owner_row(self, runner: ProjectExportRunner) -> None:
        metadata = await _gather_with_view_rows(
            runner,
            self.project_id,
            self.owner_id,
            self.exporter_id,
            [{"user_id": self.owner_id, "initial_view_state": self.owner_view}],
        )
        assert metadata["project_metadata"]["initial_view_state"] == self.owner_view

    @pytest.mark.asyncio
    async def test_no_row_at_all_omits_the_key(
        self, runner: ProjectExportRunner
    ) -> None:
        """No row anywhere: leave the key out so the importer applies its default."""
        metadata = await _gather_with_view_rows(
            runner, self.project_id, self.owner_id, self.exporter_id, []
        )
        assert "initial_view_state" not in metadata["project_metadata"]


@pytest.mark.asyncio
async def test_project_json_carries_scene_and_locale() -> None:
    """The archive keeps the project's 3D scene and its label locale."""
    runner = ProjectExportRunner()
    settings = MagicMock()
    settings.customer_schema = "customer"
    runner.settings = settings
    project_id = uuid.UUID("00000000-0000-0000-0000-000000000098")
    owner_id = uuid.UUID("00000000-0000-0000-0000-000000000012")
    metadata = await _gather_with_view_rows(runner, project_id, owner_id, owner_id, [])
    assert metadata["project_metadata"]["scene"] == {"terrain": {"exaggeration": 2}}
    assert metadata["project_metadata"]["locale"] == "de"


def test_the_archive_lists_the_icons_and_images_a_project_names(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Uploads the styles name by id or by key go into the asset index; a
    document is not exported (the archive format has none), with a warning;
    an upload nobody names stays out quietly."""

    def row(asset_id: str, asset_type: str) -> dict[str, Any]:
        return {
            "id": uuid.UUID(asset_id),
            "s3_key": f"goat/prod/users/u/{asset_type}/{asset_id}.x",
            "file_name": f"{asset_type}.png",
            "display_name": None,
            "category": None,
            "mime_type": "image/png",
            "file_size": 1,
            "asset_type": asset_type,
            "content_hash": "h",
        }

    icon, image, doc, unused = (
        f"00000000-0000-0000-0000-00000000000{i}" for i in range(4)
    )
    names = json.dumps(
        [
            f"asset:{icon}",
            f"https://goat.example/goat/prod/users/u/image/{image}.x",
            f"asset:{doc}",
        ]
    )
    rows = [
        row(icon, "icon"),
        row(image, "image"),
        row(doc, "document"),
        row(unused, "icon"),
    ]
    with caplog.at_level("WARNING"):
        matched = ProjectExportRunner._named_uploads(rows, names)
    assert [a["id"] for a in matched] == [icon, image]
    assert matched[0]["archive_path"] == f"assets/{icon}.png"
    assert [r.getMessage() for r in caplog.records if doc in r.getMessage()]
    assert not [r for r in caplog.records if unused in r.getMessage()]


def test_an_upload_lands_inside_the_archive_only(tmp_path: Path) -> None:
    """The archive path comes from the database; a file is written only when
    it stays inside the archive."""
    core = MagicMock()
    params = ProjectExportParams(
        user_id="00000000-0000-0000-0000-000000000001",
        project_id="00000000-0000-0000-0000-000000000099",
        core_url="http://core:8000",
    )
    archive = tmp_path / "archive"
    archive.mkdir()
    assets = [{"id": "a", "file_name": "x.png", "archive_path": "../x.png"}]
    with patch("goatlib.tools.project_export.CoreSession", return_value=core):
        ProjectExportRunner._fetch_uploads(params, assets, archive)
    core.download_upload.assert_not_called()


class TestRemoteFileAddress:
    """A raster layer added from a file's address may carry an access key in
    that address. The archive holds it whole only for an exporter who may edit
    the layer (core's `layer_write_allowed`, asked in the layer query); anyone
    else gets it without query string, fragment and credentials. A map
    service keeps its address: the browser loads its tiles from it."""

    project_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
    owner_id = uuid.UUID("00000000-0000-0000-0000-000000000011")
    exporter_id = uuid.UUID("00000000-0000-0000-0000-000000000022")
    cog_id = uuid.UUID("00000000-0000-0000-0000-0000000000c0")
    wms_id = uuid.UUID("00000000-0000-0000-0000-0000000000c1")
    wfs_id = uuid.UUID("00000000-0000-0000-0000-0000000000c2")
    FILE = "https://example.org/a/b.tif?sig=secret#x"
    WMS = "https://maps.example.org/wms?SERVICE=WMS&LAYERS=a&key=service-key"
    #: A WFS copy's source address (`other_properties.url`).
    WFS = "https://example.org/wfs?key=secret"

    @pytest.fixture()
    def runner(self) -> ProjectExportRunner:
        runner = ProjectExportRunner()
        settings = MagicMock()
        settings.customer_schema = "customer"
        settings.s3_bucket_name = "test-bucket"
        runner.settings = settings
        runner._duckdb_con = MagicMock()
        runner._s3_client = MagicMock()
        return runner

    def _layer(
        self,
        layer_id: uuid.UUID,
        data_type: str,
        url: str | None,
        *,
        can_edit: bool | None,
        other_properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "id": layer_id,
            "name": data_type,
            "description": None,
            "type": "feature" if data_type == "wfs" else "raster",
            "url": url,
            "data_type": data_type,
            "feature_layer_type": None,
            "feature_layer_geometry_type": None,
            "tool_type": None,
            "job_id": None,
            "style": None,
            "other_properties": other_properties or {},
            "size": None,
            "thumbnail_url": None,
            "tags": None,
            "public_read": False,
            "user_id": self.owner_id,
            "folder_id": None,
            "field_config": None,
            "is_catalog": False,
            # The query asks the write rule for remote files only.
            "can_edit": can_edit,
        }

    def _connection(self, can_edit: bool, layer_queries: list[Any]) -> AsyncMock:
        rows = [
            self._layer(self.cog_id, "cog", self.FILE, can_edit=can_edit),
            self._layer(self.wms_id, "wms", self.WMS, can_edit=None),
            self._layer(
                self.wfs_id,
                "wfs",
                None,
                can_edit=can_edit,
                other_properties={"url": self.WFS, "layers": ["trees"]},
            ),
        ]

        async def fake_fetchrow(query: str, *args: object) -> dict[str, Any] | None:
            if "FROM customer.project" in query:
                return _project_row(self.project_id, self.owner_id)
            return None

        async def fake_fetch(query: str, *args: object) -> list[dict[str, Any]]:
            if "FROM customer.layer_project lp\n" in query:
                return [
                    {
                        "id": index,
                        "layer_id": row["id"],
                        "project_id": self.project_id,
                        "layer_project_group_id": None,
                        "order": index,
                        "name": row["name"],
                        # The link keeps a copy of the layer's.
                        "other_properties": row["other_properties"],
                        "query": None,
                        "charts": None,
                        "styles": [],
                        "visible": True,
                        "position": "top",
                        "time_value": None,
                        "legend_expanded": True,
                    }
                    for index, row in enumerate(rows)
                ]
            if "FROM customer.layer l\n" in query:
                layer_queries.append((query, args))
                return rows
            return []

        conn = AsyncMock()
        conn.fetchrow = AsyncMock(side_effect=fake_fetchrow)
        conn.fetch = AsyncMock(side_effect=fake_fetch)
        conn.set_type_codec = AsyncMock()
        conn.close = AsyncMock()
        return conn

    async def _urls(self, runner: ProjectExportRunner, can_edit: bool) -> dict:
        """Each layer's `url`, and under `<id>:source` the WFS copy's
        `other_properties.url` in the layer and in its link."""
        layer_queries: list[Any] = []
        conn = self._connection(can_edit, layer_queries)
        with patch("goatlib.tools.project_export.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=conn)
            metadata = await runner._gather_metadata(
                str(self.project_id), str(self.exporter_id)
            )
        # The rule is asked of the exporter, in the one layer query.
        [(query, args)] = layer_queries
        assert "customer.layer_write_allowed(l.id, $2)" in query
        assert args[1] == self.exporter_id
        urls = {layer["id"]: layer["url"] for layer in metadata["layers"]}
        [layer] = [x for x in metadata["layers"] if x["id"] == str(self.wfs_id)]
        [link] = [
            x
            for x in metadata["layer_project_links"]
            if x["layer_id"] == str(self.wfs_id)
        ]
        urls["layer:source"] = layer["other_properties"]["url"]
        urls["link:source"] = link["other_properties"]["url"]
        return urls

    @pytest.mark.asyncio
    async def test_a_reader_gets_the_files_address_without_its_query(
        self, runner: ProjectExportRunner
    ) -> None:
        urls = await self._urls(runner, can_edit=False)
        assert urls[str(self.cog_id)] == "https://example.org/a/b.tif"
        assert urls[str(self.wms_id)] == self.WMS
        assert urls["layer:source"] == urls["link:source"] == "https://example.org/wfs"

    @pytest.mark.asyncio
    async def test_an_editor_gets_the_address_whole(
        self, runner: ProjectExportRunner
    ) -> None:
        urls = await self._urls(runner, can_edit=True)
        assert urls[str(self.cog_id)] == self.FILE
        assert urls[str(self.wms_id)] == self.WMS
        assert urls["layer:source"] == urls["link:source"] == self.WFS

    def test_no_secret_anywhere_in_a_readers_archive(
        self, runner: ProjectExportRunner
    ) -> None:
        import io

        uploaded: dict[str, bytes] = {}
        runner._s3_client.put_object.side_effect = lambda **kw: uploaded.update(
            zip=kw["Body"].read()
        )
        public = runner.settings.get_s3_public_client.return_value
        public.generate_presigned_url.return_value = "https://s3.example.com/p"
        conn = self._connection(False, [])
        with patch("goatlib.tools.project_export.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=conn)
            runner.run(
                ProjectExportParams(
                    user_id=str(self.exporter_id), project_id=str(self.project_id)
                )
            )

        with zipfile.ZipFile(io.BytesIO(uploaded["zip"])) as zf:
            contents = {name: zf.read(name) for name in zf.namelist()}
        index = json.loads(contents["layers/index.json"])
        assert {layer["url"] for layer in index["layers"]} == {
            "https://example.org/a/b.tif",
            self.WMS,
            None,
        }
        for name, data in contents.items():
            assert b"secret" not in data, name


# --- connections (format 1.2, connections spec section 12) --------------------

LAYER_A = "00000000-0000-0000-0000-aaaaaaaaaaaa"
LAYER_B = "00000000-0000-0000-0000-bbbbbbbbbbbb"
CONNECTION_A = "00000000-0000-0000-0000-0000000000ca"
CONNECTION_B = "00000000-0000-0000-0000-0000000000cb"
EXPORTED_CONNECTION_KEYS = {
    "id",
    "kind",
    "name",
    "url",
    "config",
    "delivery",
    "auth_kind",
    "children",
}


def _connection(connection_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": connection_id,
        "kind": "wms",
        "name": "Geodata",
        "url": "https://geo.example.org/wms",
        "config": {},
        "delivery": "server",
        "auth_kind": "basic",
        **extra,
    }


def _link(layer_id: str, connection_id: str) -> dict[str, Any]:
    return {
        "layer_id": layer_id,
        "connection_id": connection_id,
        "resource": {"layers": ["a"]},
        "legend_urls": None,
        "styles": None,
        "state": "ok",
    }


def _metadata(**extra: Any) -> dict[str, Any]:
    return {
        "project_metadata": {"name": "Linked"},
        "layers": [
            {"id": LAYER_A, "name": "A", "type": "raster", "data_type": "wms"},
        ],
        "layer_project_links": [{"layer_id": LAYER_A, "name": "A", "order": 0}],
        "layer_groups": [],
        "workflows": [],
        "reports": [],
        "assets": [],
        "asset_s3_keys": [],
        "thumbnail_s3_key": None,
        **extra,
    }


def test_export_format_version() -> None:
    """1.3 nests an OGC service entry's services in its `connections.json`
    entry. An archive before connections is told apart by the file's
    absence, not by its version."""
    assert FORMAT_VERSION == "1.3"


def test_archive_always_has_connections_json() -> None:
    """Even without a single connection, so an importer never mistakes a new
    archive for one written before connections."""
    files = archive_files(_metadata())
    assert files["connections.json"] == {"connections": [], "connection_layers": []}


def test_archive_carries_only_the_exported_layers_links() -> None:
    """A link of a layer that is not exported (a system layer) is left out,
    and so is a connection only such a layer drew from; any key beyond the
    exported fields never reaches the file."""
    files = archive_files(
        _metadata(
            connections=[
                _connection(
                    CONNECTION_A,
                    secret_encrypted="gAAAAA-token",
                    secret_hint={"username": "ann"},
                    service_description={"title": "stored-marker"},
                    described_at="2026-11-15T00:00:00Z",
                ),
                _connection(CONNECTION_B),
            ],
            connection_layers=[
                {**_link(LAYER_A, CONNECTION_A), "updated_at": "2026-11-15"},
                _link(LAYER_B, CONNECTION_B),
            ],
        )
    )
    index = files["connections.json"]
    (connection,) = index["connections"]
    assert set(connection) == EXPORTED_CONNECTION_KEYS
    assert connection["id"] == CONNECTION_A
    assert index["connection_layers"] == [_link(LAYER_A, CONNECTION_A)]
    text = json.dumps(files)
    for forbidden in ("secret", "gAAAAA", "stored-marker", "described_at"):
        assert forbidden not in text


async def test_gather_metadata_reads_connections_without_secrets() -> None:
    """The links of the exported layers and the connections they draw from,
    read by named columns: a live connection the exporter can read is
    carried; a link to any other is left out with its resource."""
    project_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
    user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
    queries: list[str] = []

    def layer_row(layer_id: str) -> dict[str, Any]:
        return {
            "id": uuid.UUID(layer_id),
            "name": "Layer",
            "description": None,
            "type": "raster",
            "url": None,
            "data_type": "wms",
            "feature_layer_type": None,
            "feature_layer_geometry_type": None,
            "tool_type": None,
            "job_id": None,
            "style": None,
            "other_properties": {"tile_size": 512},
            "size": None,
            "thumbnail_url": None,
            "tags": None,
            "public_read": False,
            "user_id": user_id,
            "folder_id": None,
            "field_config": {},
            "is_catalog": False,
            # The query asks the write rule for remote files only.
            "can_edit": None,
        }

    def link_row(layer_id: str, connection_id: str) -> dict[str, Any]:
        return {
            "layer_id": uuid.UUID(layer_id),
            "connection_id": uuid.UUID(connection_id),
            "resource": {"layers": ["a"]},
            "legend_urls": None,
            "styles": None,
            "state": "ok",
        }

    async def fake_fetchrow(query: str, *args: object) -> dict[str, Any] | None:
        if "FROM customer.project" in query:
            return _project_row(project_id, user_id)
        return None

    async def fake_fetch(query: str, *args: object) -> list[dict[str, Any]]:
        queries.append(query)
        if "FROM customer.layer_project lp\n" in query:
            return [
                {
                    "id": 101 + index,
                    "layer_id": uuid.UUID(layer_id),
                    "project_id": project_id,
                    "layer_project_group_id": None,
                    "order": index,
                    "name": "Layer",
                    "other_properties": None,
                    "query": None,
                    "charts": None,
                    "styles": [],
                    "visible": True,
                    "position": "top",
                    "time_value": None,
                    "legend_expanded": True,
                }
                for index, layer_id in enumerate((LAYER_A, LAYER_B))
            ]
        if "FROM customer.layer l\n" in query:
            return [layer_row(LAYER_A), layer_row(LAYER_B)]
        if "FROM customer.connection_layer cl" in query:
            return [link_row(LAYER_A, CONNECTION_A), link_row(LAYER_B, CONNECTION_B)]
        if "FROM customer.connection c" in query:
            # The database answers for the readable, live one only.
            return [
                {
                    "id": uuid.UUID(CONNECTION_A),
                    "parent_id": None,
                    "kind": "wms",
                    "url": "https://geo.example.org/wms",
                    "config": {"api_key_in": "header"},
                    "entry_kind": "wms",
                    "entry_url": "https://geo.example.org/wms",
                    "entry_config": {"api_key_in": "header"},
                    "name": "Geodata",
                    "delivery": "server",
                    "auth_kind": "api_key",
                }
            ]
        return []

    conn = AsyncMock()
    conn.fetchrow = AsyncMock(side_effect=fake_fetchrow)
    conn.fetch = AsyncMock(side_effect=fake_fetch)
    conn.set_type_codec = AsyncMock()
    conn.close = AsyncMock()

    runner = ProjectExportRunner()
    settings = MagicMock()
    settings.customer_schema = "customer"
    runner.settings = settings
    with patch("goatlib.tools.project_export.asyncpg") as mock_asyncpg:
        mock_asyncpg.connect = AsyncMock(return_value=conn)
        metadata = await runner._gather_metadata(str(project_id), str(user_id))

    connection_query = next(q for q in queries if "FROM customer.connection c" in q)
    for column in ("secret", "service_description", "described_at", "c.*"):
        assert column not in connection_query
    assert "deleted_at IS NULL" in connection_query
    assert "can('connection'" in connection_query
    assert metadata["connections"] == [
        {
            "id": CONNECTION_A,
            "kind": "wms",
            "name": "Geodata",
            "url": "https://geo.example.org/wms",
            "config": {"api_key_in": "header"},
            "delivery": "server",
            "auth_kind": "api_key",
            "children": [],
        }
    ]
    assert metadata["connection_layers"] == [_link(LAYER_A, CONNECTION_A)]


def test_run_writes_connections_json_with_its_checksum() -> None:
    """The manifest checksums `connections.json` like every JSON file."""
    runner = ProjectExportRunner()
    settings = MagicMock()
    settings.s3_bucket_name = "test-bucket"
    runner.settings = settings
    runner._duckdb_con = MagicMock()
    runner._s3_client = MagicMock()
    uploaded: dict[str, bytes] = {}

    def put_object(**kwargs: object) -> None:
        uploaded["zip"] = kwargs["Body"].read()  # type: ignore[union-attr]

    runner._s3_client.put_object.side_effect = put_object
    public_client = MagicMock()
    public_client.generate_presigned_url.return_value = "https://s3.example.com/x"
    settings.get_s3_public_client.return_value = public_client
    metadata = _metadata(
        connections=[_connection(CONNECTION_A)],
        connection_layers=[_link(LAYER_A, CONNECTION_A)],
    )
    with patch.object(
        runner, "_gather_metadata", new_callable=AsyncMock, return_value=metadata
    ):
        runner.run(
            ProjectExportParams(
                user_id="00000000-0000-0000-0000-000000000001",
                project_id="00000000-0000-0000-0000-000000000099",
            )
        )

    import io

    with zipfile.ZipFile(io.BytesIO(uploaded["zip"])) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        data = zf.read("connections.json")
    assert manifest["format_version"] == "1.3"
    assert manifest["checksums"]["connections.json"] == (
        f"sha256:{hashlib.sha256(data).hexdigest()}"
    )
    assert json.loads(data)["connection_layers"] == [_link(LAYER_A, CONNECTION_A)]


# --- OGC service entries (format 1.3, connectors spec 14.1) -------------------

PARENT = "00000000-0000-0000-0000-0000000000e0"
WMS_SERVICE = "00000000-0000-0000-0000-0000000000e1"
WFS_SERVICE = "00000000-0000-0000-0000-0000000000e2"
UNUSED_SERVICE = "00000000-0000-0000-0000-0000000000e3"
#: What a run, a schedule or a review of a copy is stored as: none of it
#: crosses an archive.
KEEP_UPDATED_NAMES = (
    "schedule",
    "next_refresh_at",
    "refresh_status",
    "failure_count",
    "last_refresh_at",
    "last_success_at",
    "review",
    "source_version",
    "waive_check",
    "pending_kind",
)


def _service(service_id: str, kind: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": service_id,
        "kind": kind,
        "url": f"https://geo.example.org/geoserver/{kind}",
        "config": {"protocol": "wfs"} if kind == "wfs" else {},
        **extra,
    }


def _ogc_entry(children: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": PARENT,
        "kind": "ogc",
        "name": "Geoserver",
        "url": "https://geo.example.org/geoserver/ows",
        "config": {"offers": [{"kind": "wms", "url": "https://geo.example.org/a"}]},
        "delivery": "browser",
        "auth_kind": "none",
        "children": children,
    }


def test_archive_nests_services_under_their_entry() -> None:
    """One entry for the OGC service entry, holding the services the
    exported layers draw from; the links name the services."""
    copy_link = {
        **_link(LAYER_B, WFS_SERVICE),
        "resource": {"type_name": "a"},
        "schedule_freq": "daily",
        "refresh_status": "paused",
        "review": {"reason": "zero_rows"},
    }
    files = archive_files(
        _metadata(
            layers=[
                {"id": LAYER_A, "name": "A", "type": "raster", "data_type": "wms"},
                {"id": LAYER_B, "name": "B", "type": "feature"},
            ],
            connections=[
                _ogc_entry(
                    [
                        _service(WMS_SERVICE, "wms", status="ok"),
                        _service(WFS_SERVICE, "wfs"),
                        _service(UNUSED_SERVICE, "wmts"),
                    ]
                )
            ],
            connection_layers=[_link(LAYER_A, WMS_SERVICE), copy_link],
        )
    )
    index = files["connections.json"]
    (entry,) = index["connections"]
    assert set(entry) == EXPORTED_CONNECTION_KEYS
    assert (entry["id"], entry["kind"]) == (PARENT, "ogc")
    assert entry["children"] == [
        _service(WMS_SERVICE, "wms"),
        _service(WFS_SERVICE, "wfs"),
    ]
    assert [link["connection_id"] for link in index["connection_layers"]] == [
        WMS_SERVICE,
        WFS_SERVICE,
    ]
    for link in index["connection_layers"]:
        assert set(link) == set(_link(LAYER_A, WMS_SERVICE))
    text = json.dumps(files["connections.json"])
    for name in KEEP_UPDATED_NAMES:
        assert name not in text


def test_entry_whose_services_draw_no_exported_layer_is_left_out() -> None:
    files = archive_files(
        _metadata(
            connections=[_ogc_entry([_service(WFS_SERVICE, "wfs")])],
            connection_layers=[_link(LAYER_B, WFS_SERVICE)],
        )
    )
    assert files["connections.json"] == {"connections": [], "connection_layers": []}


async def test_connection_metadata_nests_services_by_their_entry() -> None:
    """A link names a service; its entry is what travels, readable and live
    by the entry's own row (a service resolves both through its entry)."""
    user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
    queries: list[str] = []
    entry = {
        "entry_kind": "ogc",
        "entry_url": "https://geo.example.org/geoserver/ows",
        "entry_config": {"offers": []},
        "name": "Geoserver",
        "delivery": "browser",
        "auth_kind": "none",
        "parent_id": uuid.UUID(PARENT),
    }

    async def fake_fetch(query: str, *args: object) -> list[dict[str, Any]]:
        queries.append(query)
        if "FROM customer.connection_layer cl" in query:
            return [
                {
                    **_link(LAYER_A, WMS_SERVICE),
                    "layer_id": uuid.UUID(LAYER_A),
                    "connection_id": uuid.UUID(WMS_SERVICE),
                },
                {
                    **_link(LAYER_B, WFS_SERVICE),
                    "layer_id": uuid.UUID(LAYER_B),
                    "connection_id": uuid.UUID(WFS_SERVICE),
                },
            ]
        return [
            {
                **entry,
                "id": uuid.UUID(WFS_SERVICE),
                "kind": "wfs",
                "url": "https://geo.example.org/geoserver/wfs",
                "config": {"protocol": "wfs"},
            },
            {
                **entry,
                "id": uuid.UUID(WMS_SERVICE),
                "kind": "wms",
                "url": "https://geo.example.org/geoserver/wms",
                "config": {},
            },
        ]

    conn = AsyncMock()
    conn.fetch = AsyncMock(side_effect=fake_fetch)
    links, connections = await ProjectExportRunner._connection_metadata(
        conn, "customer", [uuid.UUID(LAYER_A), uuid.UUID(LAYER_B)], user_id
    )

    query = queries[1]
    assert "COALESCE(c.parent_id, c.id)" in query
    assert "e.deleted_at IS NULL" in query
    assert "can('connection', e.id" in query
    for column in ("secret", "service_description", "described_at", "schedule"):
        assert column not in query
    assert connections == [
        {
            "id": PARENT,
            "kind": "ogc",
            "name": "Geoserver",
            "url": "https://geo.example.org/geoserver/ows",
            "config": {"offers": []},
            "delivery": "browser",
            "auth_kind": "none",
            "children": [_service(WMS_SERVICE, "wms"), _service(WFS_SERVICE, "wfs")],
        }
    ]
    assert [link["connection_id"] for link in links] == [WMS_SERVICE, WFS_SERVICE]
