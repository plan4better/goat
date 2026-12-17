"""Unit tests for ProjectImport tool.

Tests the project import functionality including:
- Parameter validation
- Manifest validation
- Checksum verification
- ID mapping generation
- Workflow/report config remapping
- Cleanup on failure
- Full import run
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tempfile
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg
import pytest
from goatlib.models.project import DEFAULT_INITIAL_VIEW_STATE
from goatlib.style import version as versions
from goatlib.style.context import DataContext
from goatlib.tools.project_connections import (
    ConnectionIndex,
    connection_source,
    goat_storage_hosts,
    imported_connection,
    legacy_source,
    load_connection_index,
    place_link,
)
from goatlib.tools.project_import import (
    ImportCleanupTracker,
    ProjectImportParams,
    ProjectImportRunner,
)
from goatlib.tools.project_schemas import (
    ExportConnectionLayer,
    ExportLayerMetadata,
    ExportManifest,
)


@pytest.fixture(autouse=True)
def _plain_table_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A mocked connection cannot measure rows, so the import's ordered write
    (`create_hilbert_table`, run for real in test_project_import_order) is the
    statement it ends in."""

    def create(
        con: Any, table: str, columns: str, relation: str, geometry: str, **_: Any
    ) -> None:
        con.execute(f"CREATE TABLE {table} AS SELECT {columns} FROM {relation}")

    monkeypatch.setattr("goatlib.tools.project_import.create_hilbert_table", create)


class TestProjectImportParams:
    """Test parameter validation."""

    def test_valid_params(self) -> None:
        """Basic param construction works."""
        params = ProjectImportParams(
            user_id="00000000-0000-0000-0000-000000000001",
            s3_key="imports/test.zip",
            target_folder_id="00000000-0000-0000-0000-ffffffffffff",
        )
        assert params.user_id == "00000000-0000-0000-0000-000000000001"
        assert params.s3_key == "imports/test.zip"
        assert params.target_folder_id == "00000000-0000-0000-0000-ffffffffffff"


class TestProjectImportRunner:
    """Test the runner logic with mocks."""

    @pytest.fixture()
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.customer_schema = "customer"
        settings.s3_bucket_name = "test-bucket"
        settings.max_upload_dataset_file_size = 5 * 1024 * 1024 * 1024
        settings.s3_endpoint_url = "http://localhost:9000"
        settings.s3_provider = "minio"
        settings.s3_region_name = "us-east-1"
        settings.s3_access_key_id = "minioadmin"
        settings.s3_secret_access_key = "minioadmin"
        settings.ducklake_postgres_uri = "postgresql://localhost/test"
        settings.ducklake_catalog_schema = "ducklake"
        settings.ducklake_data_dir = "/tmp/ducklake"
        settings.postgres_server = "localhost"
        settings.postgres_port = 5432
        settings.postgres_user = "postgres"
        settings.postgres_password = "postgres"
        settings.postgres_db = "test"
        return settings

    @pytest.fixture()
    def runner(self, mock_settings: MagicMock) -> ProjectImportRunner:
        """Create runner with mocked settings."""
        runner = ProjectImportRunner()
        runner.settings = mock_settings
        runner._duckdb_con = MagicMock()
        runner._s3_client = MagicMock()
        runner._s3_client.head_object.return_value = {"ContentLength": 1}
        return runner

    def test_validate_manifest_valid(self, runner: ProjectImportRunner) -> None:
        """Valid manifest passes validation."""
        manifest_data = {
            "format_version": "1.0",
            "exported_at": "2025-01-01T00:00:00Z",
            "project_name": "Test",
            "layer_count": 1,
            "internal_layer_count": 1,
            "external_layer_count": 0,
        }
        manifest = runner._validate_manifest(manifest_data)
        assert manifest.format_version == "1.0"
        assert manifest.project_name == "Test"

    def test_validate_manifest_incompatible_version(
        self, runner: ProjectImportRunner
    ) -> None:
        """Major version mismatch raises ValueError."""
        manifest_data = {
            "format_version": "2.0",
            "exported_at": "2025-01-01T00:00:00Z",
            "project_name": "Test",
        }
        with pytest.raises(ValueError, match="Incompatible format version"):
            runner._validate_manifest(manifest_data)

    def test_verify_checksums_valid(self, runner: ProjectImportRunner) -> None:
        """Matching checksums pass without error."""
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp)
            test_file = archive_dir / "project.json"
            test_file.write_text('{"name": "test"}')

            h = hashlib.sha256(test_file.read_bytes()).hexdigest()
            manifest = ExportManifest(
                format_version="1.0",
                exported_at="2025-01-01T00:00:00Z",
                project_name="Test",
                checksums={"project.json": f"sha256:{h}"},
            )

            # Should not raise
            runner._verify_checksums(manifest, archive_dir)

    def test_verify_checksums_mismatch(self, runner: ProjectImportRunner) -> None:
        """Mismatched checksum raises ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp)
            test_file = archive_dir / "project.json"
            test_file.write_text('{"name": "test"}')

            manifest = ExportManifest(
                format_version="1.0",
                exported_at="2025-01-01T00:00:00Z",
                project_name="Test",
                checksums={"project.json": "sha256:0000000000000000"},
            )

            with pytest.raises(ValueError, match="Checksum mismatch"):
                runner._verify_checksums(manifest, archive_dir)

    def test_generate_id_mapping(self, runner: ProjectImportRunner) -> None:
        """Creates new UUIDs for all entities."""
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp)

            # Create layers/index.json
            layers_dir = archive_dir / "layers"
            layers_dir.mkdir()
            index = {
                "layers": [
                    {"id": "layer-1", "name": "L1", "type": "feature"},
                    {"id": "layer-2", "name": "L2", "type": "feature"},
                ]
            }
            (layers_dir / "index.json").write_text(json.dumps(index))

            # Create layer_groups.json
            groups = {
                "groups": [
                    {"id": "group-1", "name": "G1", "order": 0},
                ]
            }
            (archive_dir / "layer_groups.json").write_text(json.dumps(groups))

            # Create workflows
            wf_dir = archive_dir / "workflows"
            wf_dir.mkdir()
            wf = {
                "id": "wf-1",
                "name": "Workflow 1",
                "config": {"nodes": [], "edges": []},
            }
            (wf_dir / "wf-1.json").write_text(json.dumps(wf))

            # Create reports
            rpt_dir = archive_dir / "reports"
            rpt_dir.mkdir()
            rpt = {
                "id": "rpt-1",
                "name": "Report 1",
                "config": {"sections": []},
            }
            (rpt_dir / "rpt-1.json").write_text(json.dumps(rpt))

            # Uploads get their new ids from core, not here: references to
            # them elsewhere (a report's image, for one) keep their ids.
            (archive_dir / "assets").mkdir()
            upload_id = "00000000-0000-0000-0000-0000000000a1"
            (archive_dir / "assets" / "index.json").write_text(
                json.dumps(
                    {
                        "assets": [
                            {
                                "id": upload_id,
                                "file_name": "pin.svg",
                                "mime_type": "image/svg+xml",
                                "asset_type": "icon",
                            }
                        ]
                    }
                )
            )

            id_map = runner._generate_id_mapping(archive_dir)

        assert "layer-1" in id_map
        assert "layer-2" in id_map
        assert "group-1" in id_map
        assert "wf-1" in id_map
        assert "rpt-1" in id_map
        assert upload_id not in id_map
        # All new IDs should be unique
        new_ids = list(id_map.values())
        assert len(new_ids) == len(set(new_ids))
        # New IDs should differ from old
        for old, new in id_map.items():
            assert old != new

    def test_remap_workflow_config(self, runner: ProjectImportRunner) -> None:
        """Remaps layerId in dataset nodes, clears export state."""
        id_map = {"old-layer-id": "new-layer-id"}
        config = {
            "nodes": [
                {
                    "id": "n1",
                    "data": {
                        "type": "dataset",
                        "layerId": "old-layer-id",
                        "exportedLayerId": "some-export-id",
                        "jobId": "job-123",
                        "status": "completed",
                    },
                },
                {
                    "id": "n2",
                    "data": {
                        "type": "tool",
                        "processId": "buffer",
                    },
                },
            ],
            "edges": [{"source": "n1", "target": "n2"}],
        }

        result = runner._remap_workflow_config(config, id_map)

        # Layer ID remapped
        assert result["nodes"][0]["data"]["layerId"] == "new-layer-id"
        # Export state cleared
        assert result["nodes"][0]["data"]["exportedLayerId"] is None
        assert result["nodes"][0]["data"]["jobId"] is None
        assert result["nodes"][0]["data"]["status"] is None
        # Non-dataset node untouched
        assert result["nodes"][1]["data"]["processId"] == "buffer"
        # Original not mutated
        assert config["nodes"][0]["data"]["layerId"] == "old-layer-id"

    def test_remap_workflow_config_drops_entry_ids_the_archive_did_not_carry(
        self, runner: ProjectImportRunner
    ) -> None:
        """A project entry id is a serial of the exporting database. One the
        import did not recreate names nothing here, or an unrelated entry that
        happens to share the number, which the runner would then read."""
        config = {
            "nodes": [
                {"id": "n1", "data": {"type": "dataset", "projectLayerId": 101}},
                {"id": "n2", "data": {"type": "dataset", "projectLayerId": 4711}},
            ],
            "edges": [],
        }

        result = runner._remap_workflow_config(config, {}, {101: 5001})

        assert result["nodes"][0]["data"]["projectLayerId"] == 5001
        assert "projectLayerId" not in result["nodes"][1]["data"]

    def test_remap_workflow_config_remaps_the_area_layers(
        self, runner: ProjectImportRunner
    ) -> None:
        """An area layer follows the import like a dataset: its layer id, its
        entry, and the entry serial is dropped when not recreated."""
        refs = [
            {"layerId": "old-a", "projectLayerId": 101},
            {"layerId": "old-b", "projectLayerId": 4711},
        ]
        config = {
            "nodes": [
                {
                    "id": "n1",
                    "data": {
                        "type": "dataset",
                        "filter": {
                            "op": "and",
                            "expressions": [{"id": "area", "layers": refs}],
                        },
                    },
                }
            ],
            "edges": [],
        }

        result = runner._remap_workflow_config(
            config, {"old-a": "new-a", "old-b": "new-b"}, {101: 5001}
        )

        out = result["nodes"][0]["data"]["filter"]["expressions"][0]["layers"]
        assert out == [
            {"layerId": "new-a", "projectLayerId": 5001},
            {"layerId": "new-b"},
        ]
        assert refs[0]["layerId"] == "old-a"

    def test_remap_layer_other_properties_workflow_export(
        self, runner: ProjectImportRunner
    ) -> None:
        """Workflow_export stamp's workflow_id is remapped via id_map.

        Layers persisted by a 'Save as Dataset' node carry a stamp that
        the overwrite-on-rerun lookup matches against. The workflow row
        gets a new UUID on import, so the stamp must follow.
        """
        old_wf = "old-workflow-id"
        new_wf = "new-workflow-id"
        id_map = {old_wf: new_wf}
        other_properties = {
            "workflow_export": {
                "workflow_id": old_wf,
                "export_node_id": "n_export_1",
            }
        }

        result = runner._remap_layer_other_properties(other_properties, id_map)

        assert result is not None
        assert result["workflow_export"]["workflow_id"] == new_wf
        assert result["workflow_export"]["export_node_id"] == "n_export_1"
        # Original not mutated
        assert other_properties["workflow_export"]["workflow_id"] == old_wf

    def test_remap_layer_other_properties_handles_missing_stamp(
        self, runner: ProjectImportRunner
    ) -> None:
        """Layers without a workflow_export stamp pass through untouched."""
        assert runner._remap_layer_other_properties(None, {}) is None
        assert runner._remap_layer_other_properties({}, {}) == {}
        assert runner._remap_layer_other_properties({"foo": "bar"}, {"x": "y"}) == {
            "foo": "bar"
        }

    def test_remap_layer_other_properties_orphan_workflow(
        self, runner: ProjectImportRunner
    ) -> None:
        """Stamp pointing to a workflow not in id_map is left as-is.

        Happens when the layer is exported but its source workflow was
        excluded. Better to leave the stale stamp than guess.
        """
        other_properties = {
            "workflow_export": {
                "workflow_id": "orphan-wf",
                "export_node_id": "n1",
            }
        }
        result = runner._remap_layer_other_properties(other_properties, {})
        assert result == other_properties

    def test_remap_report_config(self, runner: ProjectImportRunner) -> None:
        """Replaces old UUIDs with new in config JSON."""
        old_uuid_1 = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        new_uuid_1 = "11111111-2222-3333-4444-555555555555"
        old_uuid_2 = "f0e1d2c3-b4a5-9687-fedc-ba0987654321"
        new_uuid_2 = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        id_map = {
            old_uuid_1: new_uuid_1,
            old_uuid_2: new_uuid_2,
        }
        config = {
            "sections": [
                {"layerId": old_uuid_1, "title": "Section 1"},
                {"layerId": old_uuid_2, "title": "Section 2"},
            ]
        }

        result = runner._remap_report_config(config, id_map)

        assert result["sections"][0]["layerId"] == new_uuid_1
        assert result["sections"][1]["layerId"] == new_uuid_2

    def test_remap_builder_config_keeps_numbers_that_are_not_link_ids(
        self, runner: ProjectImportRunner
    ) -> None:
        """Only fields that name a project entry are remapped; a panel's
        shadow or opacity that equals an old link id keeps its value."""
        config = {
            "interface": [
                {
                    "config": {"appearance": {"shadow": 5, "opacity": 1}},
                    "widgets": [
                        {
                            "config": {
                                "layer_project_id": 5,
                                "options": {"downloadable_layers": [1, 5]},
                            }
                        }
                    ],
                }
            ]
        }

        result = runner._remap_builder_config(config, {1: 29, 5: 48})

        panel = result["interface"][0]
        assert panel["config"]["appearance"] == {"shadow": 5, "opacity": 1}
        widget = panel["widgets"][0]["config"]
        assert widget["layer_project_id"] == 48
        assert widget["options"]["downloadable_layers"] == [29, 48]

    def test_remap_builder_config_remaps_interaction_rules(
        self, runner: ProjectImportRunner
    ) -> None:
        """An imported dashboard's rules point at the imported entries and
        groups, as in a copy (core's crud_project_copy)."""
        config = {
            "interactions": [
                {
                    "id": "sync",
                    "trigger": {"type": "visibility_changed", "sourceId": 1},
                    "action": {"type": "sync_visibility"},
                    "mapping": [{"sourceId": 2, "actionParams": {}}],
                },
                {
                    "id": "tabs",
                    "trigger": {"type": "group_activated"},
                    "action": {"type": "switch_tab", "targetWidgetId": "w"},
                    "mapping": [{"sourceId": 7, "actionParams": {"tabId": "a"}}],
                },
            ]
        }

        result = runner._remap_builder_config(config, {1: 29, 2: 30}, {7: 70})

        sync, tabs = result["interactions"]
        assert sync["trigger"]["sourceId"] == 29
        assert sync["mapping"][0]["sourceId"] == 30
        assert tabs["mapping"][0]["sourceId"] == 70

    def test_remap_builder_config_remaps_group_icon_keys(
        self, runner: ProjectImportRunner
    ) -> None:
        """Group IDs embedded in widget config keys must be remapped.

        Regression: `group_icon_<old_group_id>` keys and `group_info` keys
        survived import unchanged, so after import they pointed at group IDs
        from the source project that no longer exist. Result: custom group
        icons silently fell back to the generic LAYERS icon, and group_info
        descriptions appeared on no group.
        """
        lp_id_map: dict[int, int] = {}
        group_id_map: dict[int, int] = {220: 69, 222: 71, 223: 68, 227: 70}

        config = {
            "interface": [
                {
                    "widgets": [
                        {
                            "config": {
                                "type": "layers",
                                "setup": {
                                    "title": "",
                                    "group_info": {
                                        "220": "Parking description",
                                        "227": "Charging description",
                                        "999": "Stale description",
                                    },
                                },
                                "options": {
                                    "group_icon_110": {"url": "stale.svg"},
                                    "group_icon_220": {"url": "parking.svg"},
                                    "group_icon_222": {"url": "road.svg"},
                                    "group_icon_223": {"url": "warn.svg"},
                                    "group_icon_227": {"url": "ev.svg"},
                                },
                            }
                        }
                    ]
                }
            ]
        }

        result = runner._remap_builder_config(config, lp_id_map, group_id_map)

        widget = result["interface"][0]["widgets"][0]["config"]
        opts = widget["options"]
        info = widget["setup"]["group_info"]

        # Known groups get remapped to their new IDs.
        assert opts["group_icon_69"] == {"url": "parking.svg"}, opts
        assert opts["group_icon_71"] == {"url": "road.svg"}, opts
        assert opts["group_icon_68"] == {"url": "warn.svg"}, opts
        assert opts["group_icon_70"] == {"url": "ev.svg"}, opts

        # Stale keys (no mapping) are left untouched so the operation is
        # lossless — frontend will silently ignore them, same as before.
        assert opts["group_icon_110"] == {"url": "stale.svg"}, opts

        # Old keys must NOT linger after remap.
        for old_gid in group_id_map:
            assert (
                f"group_icon_{old_gid}" not in opts
            ), f"group_icon_{old_gid} should have been renamed: {opts}"

        # group_info: known keys remapped, unknown left as-is.
        assert info["69"] == "Parking description", info
        assert info["70"] == "Charging description", info
        assert info["999"] == "Stale description", info
        assert "220" not in info, info
        assert "227" not in info, info

    def test_remap_basemap_layer_config_remaps_targets(
        self, runner: ProjectImportRunner
    ) -> None:
        """Vector-basemap layer_config targets must be remapped to new link IDs.

        Regression: custom_basemaps were dropped entirely on export/import, and
        once restored their per-layer `target` still pointed at source-project
        layer_project link IDs. A non-"all" target must be rewritten via the
        link map; an unmapped target falls back to "all"; "all" is preserved.
        Solid basemaps (no layer_config) pass through untouched.
        """
        lp_id_map: dict[int, int] = {66: 201, 67: 202}
        custom_basemaps = [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "type": "vector",
                "name": "Streets",
                "layer_config": {
                    "roads": {"visible": True, "relation": "below", "target": "66"},
                    "labels": {"visible": True, "relation": "above", "target": "all"},
                    "orphan": {"visible": True, "relation": "below", "target": "999"},
                },
            },
            {
                "id": "22222222-2222-2222-2222-222222222222",
                "type": "solid",
                "name": "Grey",
                "color": "#cccccc",
            },
        ]

        result = runner._remap_basemap_layer_config(custom_basemaps, lp_id_map)

        cfg = result[0]["layer_config"]
        assert cfg["roads"]["target"] == "201", cfg
        assert cfg["labels"]["target"] == "all", cfg
        # Unmapped non-"all" target falls back to "all".
        assert cfg["orphan"]["target"] == "all", cfg
        # Non-target settings preserved.
        assert cfg["roads"]["relation"] == "below"
        # Solid basemap (no layer_config) untouched.
        assert result[1] == custom_basemaps[1]

    def test_export_project_metadata_preserves_custom_basemaps(self) -> None:
        """project.json contract must carry custom_basemaps end-to-end.

        Regression: ExportProjectMetadata had no custom_basemaps field and
        `extra="ignore"` silently dropped it, so imported projects always got
        an empty basemap library even when the archive contained one.
        """
        from goatlib.tools.project_schemas import ExportProjectMetadata

        basemaps = [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "type": "raster",
                "name": "Aerial",
                "url": "https://tiles.example.com/{z}/{x}/{y}.png",
            }
        ]
        meta = ExportProjectMetadata.model_validate(
            {"name": "P", "custom_basemaps": basemaps}
        )
        assert meta.custom_basemaps == basemaps

    def test_export_project_metadata_preserves_scene_and_locale(self) -> None:
        """project.json carries the 3D scene and the label locale; an archive
        without them (older exports) reads as automatic and the viewer's language."""
        from goatlib.tools.project_schemas import ExportProjectMetadata

        scene = {"buildings": False, "terrain": {"exaggeration": 1.5}}
        meta = ExportProjectMetadata.model_validate(
            {"name": "P", "scene": scene, "locale": "de"}
        )
        assert (meta.scene, meta.locale) == (scene, "de")
        old = ExportProjectMetadata.model_validate({"name": "P"})
        assert (old.scene, old.locale) == (None, None)

    def test_an_icon_named_by_url_gets_its_uploads_id(self) -> None:
        """A style before 1.2 names an uploaded icon by its URL: it becomes
        `asset:<id>` with the id core gave the upload this import, else the id
        it has on the server that exported it."""
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            (archive / "assets").mkdir()
            (archive / "assets" / "index.json").write_text(
                json.dumps(
                    {
                        "assets": [
                            {
                                "id": "old-1",
                                "s3_key": "goat/prod/users/x/icon/0a.svg",
                                "file_name": "pin.svg",
                                "mime_type": "image/svg+xml",
                                "asset_type": "icon",
                            }
                        ]
                    }
                )
            )
            asset_for_url = ProjectImportRunner._asset_for_url(archive, {})
            uploaded = ProjectImportRunner._asset_for_url(archive, {"old-1": "new-1"})
        url = "https://goat.example/goat/prod/users/x/icon/0a.svg"
        assert asset_for_url(url) == "old-1"
        assert uploaded(url) == "new-1"
        assert asset_for_url("https://goat.example/other.svg") is None

    @staticmethod
    def _archive_with_uploads(archive: Path) -> None:
        (archive / "assets").mkdir()
        entries = []
        for asset_id, name, asset_type, has_file in (
            ("icon-1", "pin.svg", "icon", True),
            ("image-1", "photo.png", "image", True),
            ("gone-1", "lost.png", "image", False),
        ):
            path = f"assets/{asset_id}{Path(name).suffix}"
            if has_file:
                (archive / path).write_bytes(b"x")
            entries.append(
                {
                    "id": asset_id,
                    "file_name": name,
                    "mime_type": "application/octet-stream",
                    "asset_type": asset_type,
                    "display_name": "Pin" if asset_type == "icon" else None,
                    "category": "Shops" if asset_type == "icon" else None,
                    "archive_path": path,
                }
            )
        (archive / "assets" / "index.json").write_text(json.dumps({"assets": entries}))

    def test_upload_archive_files_through_core(
        self, runner: ProjectImportRunner, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Icons and images the archive carries go to core one by one; a
        missing file and a failed upload are left out with a warning, the
        others still go."""
        core = MagicMock()

        def upload(path: Path, **kw: object) -> str:
            if kw["file_name"] == "photo.png":
                raise RuntimeError("413 too large")
            return f"new-{kw['file_name']}"

        core.upload.side_effect = upload
        with tempfile.TemporaryDirectory() as tmp, caplog.at_level("WARNING"):
            archive = Path(tmp)
            self._archive_with_uploads(archive)
            new_ids = runner._upload_archive_files(core, archive)

        assert new_ids == {"icon-1": "new-pin.svg"}
        assert [c.kwargs["file_name"] for c in core.upload.call_args_list] == [
            "pin.svg",
            "photo.png",
        ]
        assert core.upload.call_args_list[0].kwargs["display_name"] == "Pin"
        assert core.upload.call_args_list[0].kwargs["category"] == "Shops"
        messages = " ".join(r.getMessage() for r in caplog.records)
        for left_out in ("image-1", "gone-1"):
            assert left_out in messages

    def test_an_unsafe_archive_path_is_not_uploaded(
        self, runner: ProjectImportRunner
    ) -> None:
        core = MagicMock()
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive"
            (archive / "assets").mkdir(parents=True)
            (Path(tmp) / "secret.svg").write_bytes(b"x")
            (archive / "assets" / "index.json").write_text(
                json.dumps(
                    {
                        "assets": [
                            {
                                "id": "a",
                                "file_name": "pin.svg",
                                "mime_type": "image/svg+xml",
                                "asset_type": "icon",
                                "archive_path": "../secret.svg",
                            }
                        ]
                    }
                )
            )
            assert runner._upload_archive_files(core, archive) == {}
        core.upload.assert_not_called()

    def test_uploads_first_remembers_only_the_ones_it_created(
        self, runner: ProjectImportRunner
    ) -> None:
        """Core reuses an identical file the user already has; a failed import
        must never delete that one, so only new ids are kept for the rollback."""
        core = MagicMock()
        core.upload_ids.return_value = {"had-before"}
        names = iter(["had-before", "new-1"])
        core.upload.side_effect = lambda path, **kw: next(names)
        params = ProjectImportParams(
            user_id="u",
            s3_key="k",
            target_folder_id="f",
            core_url="http://core:8000",
            access_token="tok",
        )
        tracker = ImportCleanupTracker()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "goatlib.tools.project_import.CoreSession", return_value=core
            ) as session,
        ):
            archive = Path(tmp)
            self._archive_with_uploads(archive)
            new_ids = runner._upload_archive_uploads(params, archive, tracker)

        session.assert_called_once_with("http://core:8000", "tok")
        assert new_ids == {"icon-1": "had-before", "image-1": "new-1"}
        assert tracker.upload_ids == ["new-1"]
        assert tracker.core is core

    def test_without_cores_address_uploads_stay_out(
        self, runner: ProjectImportRunner, caplog: pytest.LogCaptureFixture
    ) -> None:
        params = ProjectImportParams(user_id="u", s3_key="k", target_folder_id="f")
        tracker = ImportCleanupTracker()
        with tempfile.TemporaryDirectory() as tmp, caplog.at_level("WARNING"):
            archive = Path(tmp)
            self._archive_with_uploads(archive)
            assert runner._upload_archive_uploads(params, archive, tracker) == {}
        assert tracker.core is None
        messages = " ".join(r.getMessage() for r in caplog.records)
        assert "icon-1" in messages and "image-1" in messages

    def test_a_failed_import_deletes_the_uploads_it_created(
        self, runner: ProjectImportRunner, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Best effort, with the same token: a delete that fails is logged and
        the rest still go."""
        runner._recorded_layer_ids = lambda ids: set()
        core = MagicMock()
        core.delete_upload.side_effect = [RuntimeError("401"), None]
        tracker = ImportCleanupTracker()
        tracker.core = core
        tracker.upload_ids = ["new-1", "new-2"]
        with caplog.at_level("WARNING"):
            runner._cleanup_on_failure(tracker)
        assert [c.args[0] for c in core.delete_upload.call_args_list] == [
            "new-1",
            "new-2",
        ]
        assert any("new-1" in r.getMessage() for r in caplog.records)

    def test_named_styles_take_the_uploads_new_ids(self) -> None:
        """The records are written with the ids core gave the uploads."""
        style = {
            "version": "1.0.0",
            "kind": "vector",
            "symbol": {"marker": {"shape": "icon", "icon": "asset:old-1"}},
        }
        styles, _ = ProjectImportRunner._link_styles(
            {"styles": [{"name": "Default", "document": style, "active": True}]},
            DataContext(kind="vector", geometry="point"),
            seed="s",
            asset_ids={"old-1": "new-1"},
            asset_for_url=lambda path: None,
            stamp=lambda document: document,
        )
        assert styles[0]["document"]["symbol"]["marker"]["icon"] == "asset:new-1"

    def test_cleanup_on_failure(self, runner: ProjectImportRunner) -> None:
        """DuckLake tables without a layer row dropped, S3 objects deleted.

        A table whose layer row exists stays: the rows were committed before
        the failure (or the commit's reply was lost), and dropping it would
        leave an imported layer without data.
        """
        orphaned = "11111111-1111-1111-1111-111111111111"
        recorded = "22222222-2222-2222-2222-222222222222"
        runner._track_new_table(orphaned, "lake.main.t_layer1")
        runner._track_new_table(recorded, "lake.main.t_layer2")
        runner._recorded_layer_ids = lambda ids: {recorded} & set(ids)
        tracker = ImportCleanupTracker()
        tracker.s3_keys = ["thumbnails/p1/thumbnail.png"]

        runner._cleanup_on_failure(tracker)

        drop_calls = [
            str(c)
            for c in runner._duckdb_con.execute.call_args_list
            if "DROP TABLE" in str(c)
        ]
        assert len(drop_calls) == 1
        assert "lake.main.t_layer1" in drop_calls[0]

        runner._s3_client.delete_object.assert_called_once_with(
            Bucket="test-bucket", Key="thumbnails/p1/thumbnail.png"
        )

    @pytest.mark.parametrize("with_core", [True, False])
    def test_run_full_import(
        self,
        runner: ProjectImportRunner,
        caplog: pytest.LogCaptureFixture,
        with_core: bool,
    ) -> None:
        """Full import run with a real ZIP file.

        Uploads are core's: the job writes no file and no `uploaded_asset` row
        for the archive's icon itself. With core's address it uploads the icon
        through core as the user first, while the token is fresh (before any
        data or record is written), and writes the records with the id core
        returns; without, the icon is left out with a warning.
        """
        user_id = "00000000-0000-0000-0000-000000000001"
        folder_id = "00000000-0000-0000-0000-ffffffffffff"
        layer_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

        # Build a real ZIP file matching the export format
        with tempfile.TemporaryDirectory() as build_dir:
            zip_path = Path(build_dir) / "export.zip"

            # Prepare archive contents
            project_data = {"name": "Imported Project", "description": "test"}
            layer_meta = {
                "id": layer_id,
                "name": "Test Layer",
                "type": "feature",
                "data_type": None,
            }
            layer_index = {"layers": [layer_meta]}
            layer_link = {"name": "Test Layer", "order": 0}
            layer_groups = {
                "groups": [
                    {"id": "grp-1", "name": "Group A", "order": 0},
                ]
            }
            workflow = {
                "id": "wf-1",
                "name": "Test WF",
                "config": {
                    "nodes": [
                        {
                            "id": "n1",
                            "data": {
                                "type": "dataset",
                                "layerId": layer_id,
                            },
                        }
                    ],
                    "edges": [],
                },
            }

            # Compute checksums
            checksums: dict[str, str] = {}

            def _checksum(data: bytes) -> str:
                return f"sha256:{hashlib.sha256(data).hexdigest()}"

            project_bytes = json.dumps(project_data, indent=2).encode()
            checksums["project.json"] = _checksum(project_bytes)

            index_bytes = json.dumps(layer_index, indent=2).encode()
            checksums["layers/index.json"] = _checksum(index_bytes)

            meta_bytes = json.dumps(layer_meta, indent=2).encode()
            checksums[f"layers/{layer_id}/metadata.json"] = _checksum(meta_bytes)

            link_bytes = json.dumps(layer_link, indent=2).encode()
            checksums[f"layers/{layer_id}/project_link.json"] = _checksum(link_bytes)

            groups_bytes = json.dumps(layer_groups, indent=2).encode()
            checksums["layer_groups.json"] = _checksum(groups_bytes)

            wf_bytes = json.dumps(workflow, indent=2).encode()
            checksums["workflows/wf-1.json"] = _checksum(wf_bytes)

            assets_index = {
                "assets": [
                    {
                        "id": "icon-1",
                        "s3_key": "goat/prod/users/x/icon/0a.svg",
                        "file_name": "pin.svg",
                        "mime_type": "image/svg+xml",
                        "asset_type": "icon",
                        "archive_path": "assets/icon-1.svg",
                    }
                ]
            }
            assets_bytes = json.dumps(assets_index, indent=2).encode()
            checksums["assets/index.json"] = _checksum(assets_bytes)

            manifest = {
                "format_version": "1.0",
                "exported_at": "2025-06-01T00:00:00Z",
                "project_name": "Imported Project",
                "checksums": checksums,
                "layer_count": 1,
                "internal_layer_count": 1,
                "external_layer_count": 0,
                "workflow_count": 1,
                "report_count": 0,
            }

            # Create the ZIP
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project.json", project_bytes)
                zf.writestr("layers/index.json", index_bytes)
                zf.writestr(f"layers/{layer_id}/metadata.json", meta_bytes)
                zf.writestr(f"layers/{layer_id}/project_link.json", link_bytes)
                # Create a dummy parquet file for the internal layer
                zf.writestr(f"layers/{layer_id}/data.parquet", b"FAKE_PARQUET")
                zf.writestr("layer_groups.json", groups_bytes)
                zf.writestr("workflows/wf-1.json", wf_bytes)
                zf.writestr("assets/index.json", assets_bytes)
                zf.writestr("assets/icon-1.svg", b"<svg/>")
                zf.writestr(
                    "manifest.json",
                    json.dumps(manifest, indent=2).encode(),
                )

            zip_bytes = zip_path.read_bytes()

        params = ProjectImportParams(
            user_id=user_id,
            s3_key="imports/test-export.zip",
            target_folder_id=folder_id,
            core_url="http://core:8000" if with_core else None,
            access_token="tok" if with_core else None,
        )

        # Mock S3 download_file to copy our test ZIP
        def mock_download_file(**kwargs: object) -> None:
            dest = str(kwargs["Filename"])
            Path(dest).write_bytes(zip_bytes)

        runner._s3_client.download_file.side_effect = mock_download_file

        # Mock DuckDB for layer import
        mock_con = runner._duckdb_con
        mock_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("name", "VARCHAR"),
            ("geometry", "GEOMETRY"),
        ]

        # Mock asyncpg connection
        mock_asyncpg_conn = AsyncMock()
        # For RETURNING id on group insert (fetchval)
        mock_asyncpg_conn.fetchval.return_value = 1
        mock_asyncpg_conn.set_type_codec = AsyncMock()
        # transaction() must return an async context manager (not a coroutine)
        mock_txn = MagicMock()
        mock_txn.__aenter__ = AsyncMock(return_value=mock_txn)
        mock_txn.__aexit__ = AsyncMock(return_value=False)
        mock_asyncpg_conn.transaction = MagicMock(return_value=mock_txn)

        # Track execute calls for assertion
        execute_calls_log: list[str] = []
        original_execute = mock_asyncpg_conn.execute

        async def tracking_execute(query: str, *args: object) -> None:
            execute_calls_log.append(query)
            return await original_execute(query, *args)

        mock_asyncpg_conn.execute = AsyncMock(side_effect=tracking_execute)

        async def tracking_fetchval(query: str, *args: object) -> int:
            execute_calls_log.append(query)
            return 1

        mock_asyncpg_conn.fetchval = AsyncMock(side_effect=tracking_fetchval)

        core = MagicMock()
        core.upload_ids.return_value = set()
        state_at_upload: list[tuple[int, int]] = []

        def upload(path: Path, **kw: object) -> str:
            tables = [
                c for c in mock_con.execute.call_args_list if "CREATE TABLE" in str(c)
            ]
            state_at_upload.append((len(execute_calls_log), len(tables)))
            assert path.read_bytes() == b"<svg/>"
            return "new-icon"

        core.upload.side_effect = upload
        insert = AsyncMock(wraps=runner._insert_pg_records)
        with (
            patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg,
            patch(
                "goatlib.tools.project_import.CoreSession", return_value=core
            ) as session,
            patch.object(runner, "_insert_pg_records", insert),
            caplog.at_level("WARNING"),
        ):
            mock_asyncpg.connect = AsyncMock(return_value=mock_asyncpg_conn)
            result = runner.run(params)

        # Verify output structure
        assert "project_id" in result
        assert result["project_name"] == "Imported Project"

        # The job itself writes no upload: no row, no file.
        assert not [q for q in execute_calls_log if "uploaded_asset" in q]
        runner._s3_client.put_object.assert_not_called()
        runner._s3_client.upload_file.assert_not_called()
        runner._s3_client.upload_fileobj.assert_not_called()
        if with_core:
            core.upload.assert_called_once()
            assert core.upload.call_args.kwargs == {
                "file_name": "pin.svg",
                "mime_type": "image/svg+xml",
                "asset_type": "icon",
                "display_name": None,
                "category": None,
            }
            session.assert_called_once_with("http://core:8000", "tok")
            # First: no record and no DuckLake table yet.
            assert state_at_upload == [(0, 0)]
            assert insert.await_args.kwargs["asset_ids"] == {"icon-1": "new-icon"}
            core.close.assert_called_once()
            core.delete_upload.assert_not_called()
        else:
            session.assert_not_called()
            assert insert.await_args.kwargs["asset_ids"] == {}
            assert any("icon-1" in r.getMessage() for r in caplog.records)
        assert result["layer_count"] == 1
        assert result["workflow_count"] == 1
        assert result["report_count"] == 0

        # Verify DuckLake table creation was attempted
        # Should have CREATE SCHEMA and CREATE TABLE calls
        duckdb_calls = [str(c) for c in mock_con.execute.call_args_list]
        create_schema_calls = [c for c in duckdb_calls if "CREATE SCHEMA" in c]
        create_table_calls = [
            c for c in duckdb_calls if "CREATE TABLE" in c and "lake." in c
        ]
        assert len(create_schema_calls) >= 1
        assert len(create_table_calls) >= 1

        # Verify PostgreSQL INSERT statements were executed via asyncpg
        insert_calls = [q for q in execute_calls_log if "INSERT" in q]
        # Should have inserts for: project, user_project, layer_project_group,
        # layer, layer_project, workflow
        assert len(insert_calls) >= 5

        # Verify S3 download was called (ZIP fetch)
        runner._s3_client.download_file.assert_called_once()
        dl_kwargs = runner._s3_client.download_file.call_args.kwargs
        assert dl_kwargs["Bucket"] == "test-bucket"
        assert dl_kwargs["Key"] == "imports/test-export.zip"
        assert isinstance(dl_kwargs["Filename"], str)

    def test_import_preserves_link_group_membership(
        self, runner: ProjectImportRunner
    ) -> None:
        """A 1.1 archive carrying `layer_project_group_id` per link must
        produce layer_project rows with that group remapped to the new
        serial id — not NULL.

        Regression: ExportLayerProjectLinkEntry had no field for
        `layer_project_group_id`, and `extra="ignore"` silently dropped it
        during validation, so every imported link ended up with NULL group.
        """
        user_id = "00000000-0000-0000-0000-000000000001"
        folder_id = "00000000-0000-0000-0000-ffffffffffff"
        layer_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

        with tempfile.TemporaryDirectory() as build_dir:
            zip_path = Path(build_dir) / "export.zip"

            project_data = {"name": "Grouped Project"}
            layer_meta = {
                "id": layer_id,
                "name": "Charging",
                "type": "feature",
                "data_type": None,
            }
            layer_index = {"layers": [layer_meta]}
            layer_groups = {
                "groups": [{"id": 76, "name": "Laden", "order": 0, "parent_id": None}]
            }
            # Two links to the same layer, both attached to group 76 in the
            # source. The import must remap 76 -> new serial and stamp it on
            # both links.
            links_payload = {
                "links": [
                    {
                        "id": 575,
                        "layer_id": layer_id,
                        "layer_project_group_id": 76,
                        "name": "Locations",
                        "order": 0,
                    },
                    {
                        "id": 576,
                        "layer_id": layer_id,
                        "layer_project_group_id": 76,
                        "name": "Status",
                        "order": 1,
                    },
                ]
            }

            def _cs(b: bytes) -> str:
                return f"sha256:{hashlib.sha256(b).hexdigest()}"

            checksums: dict[str, str] = {}
            project_bytes = json.dumps(project_data, indent=2).encode()
            checksums["project.json"] = _cs(project_bytes)
            index_bytes = json.dumps(layer_index, indent=2).encode()
            checksums["layers/index.json"] = _cs(index_bytes)
            meta_bytes = json.dumps(layer_meta, indent=2).encode()
            checksums[f"layers/{layer_id}/metadata.json"] = _cs(meta_bytes)
            groups_bytes = json.dumps(layer_groups, indent=2).encode()
            checksums["layer_groups.json"] = _cs(groups_bytes)
            links_bytes = json.dumps(links_payload, indent=2).encode()
            checksums["layer_project_links.json"] = _cs(links_bytes)

            manifest = {
                "format_version": "1.1",
                "exported_at": "2025-06-01T00:00:00Z",
                "project_name": "Grouped Project",
                "checksums": checksums,
                "layer_count": 1,
                "internal_layer_count": 1,
                "external_layer_count": 0,
                "workflow_count": 0,
                "report_count": 0,
            }

            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project.json", project_bytes)
                zf.writestr("layers/index.json", index_bytes)
                zf.writestr(f"layers/{layer_id}/metadata.json", meta_bytes)
                zf.writestr(f"layers/{layer_id}/data.parquet", b"FAKE_PARQUET")
                zf.writestr("layer_groups.json", groups_bytes)
                zf.writestr("layer_project_links.json", links_bytes)
                zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode())

            zip_bytes = zip_path.read_bytes()

        params = ProjectImportParams(
            user_id=user_id,
            s3_key="imports/grouped.zip",
            target_folder_id=folder_id,
        )

        def mock_download_file(**kwargs: object) -> None:
            Path(str(kwargs["Filename"])).write_bytes(zip_bytes)

        runner._s3_client.download_file.side_effect = mock_download_file
        runner._duckdb_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("name", "VARCHAR"),
            ("geometry", "GEOMETRY"),
        ]

        # Capture the parameters passed to layer_project inserts.
        lp_insert_args: list[tuple[object, ...]] = []
        next_serial = [1000]
        # First fetchval call is the layer_project_group insert -> returns
        # a deterministic new serial we can assert against later.
        new_group_serial = 9000

        mock_asyncpg_conn = AsyncMock()
        mock_asyncpg_conn.set_type_codec = AsyncMock()
        mock_txn = MagicMock()
        mock_txn.__aenter__ = AsyncMock(return_value=mock_txn)
        mock_txn.__aexit__ = AsyncMock(return_value=False)
        mock_asyncpg_conn.transaction = MagicMock(return_value=mock_txn)
        mock_asyncpg_conn.execute = AsyncMock(return_value=None)

        async def tracking_fetchval(query: str, *args: object) -> int:
            if "INSERT INTO customer.layer_project_group" in query:
                return new_group_serial
            if "INSERT INTO customer.layer_project\n" in query:
                lp_insert_args.append(args)
                next_serial[0] += 1
                return next_serial[0]
            return next_serial[0]

        mock_asyncpg_conn.fetchval = AsyncMock(side_effect=tracking_fetchval)

        with patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=mock_asyncpg_conn)
            runner.run(params)

        # Layer_project insert signature (see _insert_pg_records):
        # (layer_uuid, project_uuid, name, order, other_properties, query,
        #  charts, group_serial, visible, position, time_value, legend_expanded)
        assert (
            len(lp_insert_args) == 2
        ), f"Expected 2 layer_project inserts, got {len(lp_insert_args)}"
        for args in lp_insert_args:
            group_serial = args[7]
            assert group_serial == new_group_serial, (
                f"Link must be assigned to remapped group {new_group_serial},"
                f" got {group_serial!r}. Full args: {args}"
            )

    def test_import_restores_field_config(self, runner: ProjectImportRunner) -> None:
        """An archive carrying `field_config` restores it on the new layer row.

        Regression: formula columns (and the other computed kinds) live in
        `customer.layer.field_config`. The importer's layer INSERT omitted
        the column, so imported layers lost their formulas and the values
        stopped being recomputed on edit.
        """
        user_id = "00000000-0000-0000-0000-000000000001"
        folder_id = "00000000-0000-0000-0000-ffffffffffff"
        layer_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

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

        with tempfile.TemporaryDirectory() as build_dir:
            zip_path = Path(build_dir) / "export.zip"

            project_data = {"name": "Formula Project"}
            layer_meta = {
                "id": layer_id,
                "name": "Stops",
                "type": "feature",
                "data_type": None,
                "field_config": field_config,
            }
            layer_index = {"layers": [layer_meta]}
            layer_project_links = {
                "links": [
                    {"id": 101, "layer_id": layer_id, "name": "Stops", "order": 0}
                ]
            }

            checksums: dict[str, str] = {}

            def _cs(b: bytes) -> str:
                return f"sha256:{hashlib.sha256(b).hexdigest()}"

            project_bytes = json.dumps(project_data, indent=2).encode()
            checksums["project.json"] = _cs(project_bytes)

            index_bytes = json.dumps(layer_index, indent=2).encode()
            checksums["layers/index.json"] = _cs(index_bytes)

            meta_bytes = json.dumps(layer_meta, indent=2).encode()
            checksums[f"layers/{layer_id}/metadata.json"] = _cs(meta_bytes)

            links_bytes = json.dumps(layer_project_links, indent=2).encode()
            checksums["layer_project_links.json"] = _cs(links_bytes)

            manifest = {
                "format_version": "1.1",
                "exported_at": "2025-06-01T00:00:00Z",
                "project_name": "Formula Project",
                "checksums": checksums,
                "layer_count": 1,
                "internal_layer_count": 1,
                "external_layer_count": 0,
                "workflow_count": 0,
                "report_count": 0,
            }

            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project.json", project_bytes)
                zf.writestr("layers/index.json", index_bytes)
                zf.writestr(f"layers/{layer_id}/metadata.json", meta_bytes)
                zf.writestr(f"layers/{layer_id}/data.parquet", b"FAKE_PARQUET")
                zf.writestr("layer_project_links.json", links_bytes)
                zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode())

            zip_bytes = zip_path.read_bytes()

        params = ProjectImportParams(
            user_id=user_id,
            s3_key="imports/formula.zip",
            target_folder_id=folder_id,
        )

        def mock_download_file(**kwargs: object) -> None:
            Path(str(kwargs["Filename"])).write_bytes(zip_bytes)

        runner._s3_client.download_file.side_effect = mock_download_file
        runner._duckdb_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("risk_score", "DOUBLE"),
            ("geometry", "GEOMETRY"),
        ]

        layer_insert_calls: list[tuple[str, tuple[object, ...]]] = []

        mock_asyncpg_conn = AsyncMock()
        mock_asyncpg_conn.set_type_codec = AsyncMock()
        mock_txn = MagicMock()
        mock_txn.__aenter__ = AsyncMock(return_value=mock_txn)
        mock_txn.__aexit__ = AsyncMock(return_value=False)
        mock_asyncpg_conn.transaction = MagicMock(return_value=mock_txn)

        async def tracking_execute(query: str, *args: object) -> None:
            if "INSERT INTO customer.layer\n" in query:
                layer_insert_calls.append((query, args))
            return None

        mock_asyncpg_conn.execute = AsyncMock(side_effect=tracking_execute)
        mock_asyncpg_conn.fetchval = AsyncMock(return_value=1)

        with patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=mock_asyncpg_conn)
            runner.run(params)

        assert (
            len(layer_insert_calls) == 1
        ), f"Expected 1 layer insert, got {len(layer_insert_calls)}"
        query, args = layer_insert_calls[0]
        assert "field_config" in query, (
            "layer INSERT must write field_config, got:\n" + query
        )
        assert (
            field_config in args
        ), f"field_config value not passed to the layer INSERT: {args}"

    def test_import_sets_space_id_on_project_and_layer(
        self, runner: ProjectImportRunner
    ) -> None:
        """The imported project and its layers must carry the target
        folder's `space_id` (Task 9): without it both rows would be
        unreachable through any space-scoped listing or grant."""
        import uuid as uuid_module

        user_id = "00000000-0000-0000-0000-000000000001"
        folder_id = "00000000-0000-0000-0000-ffffffffffff"
        layer_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        folder_space_id = uuid_module.UUID("11111111-1111-1111-1111-111111111111")

        with tempfile.TemporaryDirectory() as build_dir:
            zip_path = Path(build_dir) / "export.zip"

            project_data = {"name": "Spaced Project"}
            layer_meta = {
                "id": layer_id,
                "name": "Stops",
                "type": "feature",
                "data_type": None,
            }
            layer_index = {"layers": [layer_meta]}
            layer_link = {"name": "Stops", "order": 0}

            checksums: dict[str, str] = {}

            def _cs(b: bytes) -> str:
                return f"sha256:{hashlib.sha256(b).hexdigest()}"

            project_bytes = json.dumps(project_data, indent=2).encode()
            checksums["project.json"] = _cs(project_bytes)

            index_bytes = json.dumps(layer_index, indent=2).encode()
            checksums["layers/index.json"] = _cs(index_bytes)

            meta_bytes = json.dumps(layer_meta, indent=2).encode()
            checksums[f"layers/{layer_id}/metadata.json"] = _cs(meta_bytes)

            link_bytes = json.dumps(layer_link, indent=2).encode()
            checksums[f"layers/{layer_id}/project_link.json"] = _cs(link_bytes)

            manifest = {
                "format_version": "1.0",
                "exported_at": "2025-06-01T00:00:00Z",
                "project_name": "Spaced Project",
                "checksums": checksums,
                "layer_count": 1,
                "internal_layer_count": 1,
                "external_layer_count": 0,
                "workflow_count": 0,
                "report_count": 0,
            }

            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project.json", project_bytes)
                zf.writestr("layers/index.json", index_bytes)
                zf.writestr(f"layers/{layer_id}/metadata.json", meta_bytes)
                zf.writestr(f"layers/{layer_id}/project_link.json", link_bytes)
                zf.writestr(f"layers/{layer_id}/data.parquet", b"FAKE_PARQUET")
                zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode())

            zip_bytes = zip_path.read_bytes()

        params = ProjectImportParams(
            user_id=user_id,
            s3_key="imports/spaced.zip",
            target_folder_id=folder_id,
        )

        def mock_download_file(**kwargs: object) -> None:
            Path(str(kwargs["Filename"])).write_bytes(zip_bytes)

        runner._s3_client.download_file.side_effect = mock_download_file
        runner._duckdb_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("geometry", "GEOMETRY"),
        ]

        project_insert_calls: list[tuple[str, tuple[object, ...]]] = []
        layer_insert_calls: list[tuple[str, tuple[object, ...]]] = []

        mock_asyncpg_conn = AsyncMock()
        mock_asyncpg_conn.set_type_codec = AsyncMock()
        mock_txn = MagicMock()
        mock_txn.__aenter__ = AsyncMock(return_value=mock_txn)
        mock_txn.__aexit__ = AsyncMock(return_value=False)
        mock_asyncpg_conn.transaction = MagicMock(return_value=mock_txn)

        async def tracking_execute(query: str, *args: object) -> None:
            if "INSERT INTO customer.project\n" in query:
                project_insert_calls.append((query, args))
            elif "INSERT INTO customer.layer\n" in query:
                layer_insert_calls.append((query, args))
            return None

        async def tracking_fetchval(query: str, *args: object) -> object:
            if "SELECT space_id FROM customer.folder" in query:
                return folder_space_id
            return 1  # group/link RETURNING id elsewhere in the import

        mock_asyncpg_conn.execute = AsyncMock(side_effect=tracking_execute)
        mock_asyncpg_conn.fetchval = AsyncMock(side_effect=tracking_fetchval)

        with patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=mock_asyncpg_conn)
            runner.run(params)

        assert len(project_insert_calls) == 1
        project_query, project_args = project_insert_calls[0]
        assert "space_id" in project_query, (
            "project INSERT must write space_id, got:\n" + project_query
        )
        assert (
            folder_space_id in project_args
        ), f"target folder's space_id not passed to the project INSERT: {project_args}"

        assert len(layer_insert_calls) == 1
        layer_query, layer_args = layer_insert_calls[0]
        assert "space_id" in layer_query, (
            "layer INSERT must write space_id, got:\n" + layer_query
        )
        assert (
            folder_space_id in layer_args
        ), f"target folder's space_id not passed to the layer INSERT: {layer_args}"

    def test_import_duplicate_layer_links(self, runner: ProjectImportRunner) -> None:
        """A 1.1 archive with 2 links to the same layer creates 2 layer_project rows.

        Regression: previously the import iterated the layer index and inserted
        one layer_project row per layer. The unique dataset must be inserted
        once, but each link in layer_project_links.json must produce its own
        layer_project row.
        """
        user_id = "00000000-0000-0000-0000-000000000001"
        folder_id = "00000000-0000-0000-0000-ffffffffffff"
        layer_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

        with tempfile.TemporaryDirectory() as build_dir:
            zip_path = Path(build_dir) / "export.zip"

            project_data = {"name": "Dup Project"}
            layer_meta = {
                "id": layer_id,
                "name": "Shared Dataset",
                "type": "feature",
                "data_type": None,
            }
            layer_index = {"layers": [layer_meta]}
            layer_project_links = {
                "links": [
                    {
                        "id": 101,
                        "layer_id": layer_id,
                        "name": "View A",
                        "order": 0,
                    },
                    {
                        "id": 102,
                        "layer_id": layer_id,
                        "name": "View B",
                        "order": 1,
                    },
                ]
            }

            checksums: dict[str, str] = {}

            def _cs(b: bytes) -> str:
                return f"sha256:{hashlib.sha256(b).hexdigest()}"

            project_bytes = json.dumps(project_data, indent=2).encode()
            checksums["project.json"] = _cs(project_bytes)

            index_bytes = json.dumps(layer_index, indent=2).encode()
            checksums["layers/index.json"] = _cs(index_bytes)

            meta_bytes = json.dumps(layer_meta, indent=2).encode()
            checksums[f"layers/{layer_id}/metadata.json"] = _cs(meta_bytes)

            links_bytes = json.dumps(layer_project_links, indent=2).encode()
            checksums["layer_project_links.json"] = _cs(links_bytes)

            manifest = {
                "format_version": "1.1",
                "exported_at": "2025-06-01T00:00:00Z",
                "project_name": "Dup Project",
                "checksums": checksums,
                "layer_count": 1,
                "internal_layer_count": 1,
                "external_layer_count": 0,
                "workflow_count": 0,
                "report_count": 0,
            }

            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project.json", project_bytes)
                zf.writestr("layers/index.json", index_bytes)
                zf.writestr(f"layers/{layer_id}/metadata.json", meta_bytes)
                zf.writestr(f"layers/{layer_id}/data.parquet", b"FAKE_PARQUET")
                zf.writestr("layer_project_links.json", links_bytes)
                zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode())

            zip_bytes = zip_path.read_bytes()

        params = ProjectImportParams(
            user_id=user_id,
            s3_key="imports/dup.zip",
            target_folder_id=folder_id,
        )

        def mock_download_file(**kwargs: object) -> None:
            Path(str(kwargs["Filename"])).write_bytes(zip_bytes)

        runner._s3_client.download_file.side_effect = mock_download_file
        runner._duckdb_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("name", "VARCHAR"),
            ("geometry", "GEOMETRY"),
        ]

        # Track INSERT statements per target table.
        layer_inserts = 0
        layer_project_inserts = 0
        execute_log: list[str] = []

        mock_asyncpg_conn = AsyncMock()
        mock_asyncpg_conn.set_type_codec = AsyncMock()
        mock_txn = MagicMock()
        mock_txn.__aenter__ = AsyncMock(return_value=mock_txn)
        mock_txn.__aexit__ = AsyncMock(return_value=False)
        mock_asyncpg_conn.transaction = MagicMock(return_value=mock_txn)

        async def tracking_execute(query: str, *args: object) -> None:
            nonlocal layer_inserts
            execute_log.append(query)
            if "INSERT INTO customer.layer\n" in query or query.lstrip().startswith(
                "INSERT INTO customer.layer "
            ):
                layer_inserts += 1
            return None

        # asyncpg's INSERT INTO customer.layer query in source is multi-line.
        # Use a simpler matcher: any insert mentioning customer.layer but not
        # layer_project or layer_project_group.
        async def tracking_execute_strict(query: str, *args: object) -> None:
            execute_log.append(query)
            return None

        mock_asyncpg_conn.execute = AsyncMock(side_effect=tracking_execute_strict)

        # layer_project insert returns id via fetchval; track those too.
        next_link_id = [1000]

        async def tracking_fetchval(query: str, *args: object) -> int:
            nonlocal layer_project_inserts
            execute_log.append(query)
            if "INSERT INTO customer.layer_project\n" in query or (
                "INSERT INTO customer.layer_project " in query
                and "layer_project_group" not in query
            ):
                layer_project_inserts += 1
            next_link_id[0] += 1
            return next_link_id[0]

        mock_asyncpg_conn.fetchval = AsyncMock(side_effect=tracking_fetchval)

        with patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=mock_asyncpg_conn)
            result = runner.run(params)

        # Count actual inserts via execute_log. The trailing whitespace after
        # the table name disambiguates layer vs layer_project vs
        # layer_project_group (each followed by a newline + column list).
        layer_inserts = sum(
            1 for q in execute_log if "INSERT INTO customer.layer\n" in q
        )
        layer_project_inserts = sum(
            1 for q in execute_log if "INSERT INTO customer.layer_project\n" in q
        )

        assert result["layer_count"] == 1
        # Unique dataset inserted once.
        assert layer_inserts == 1, (
            f"Expected 1 layer insert, got {layer_inserts}. " f"Queries: {execute_log}"
        )
        # Both layer_project links inserted.
        assert layer_project_inserts == 2, (
            f"Expected 2 layer_project inserts, got {layer_project_inserts}. "
            f"Queries: {execute_log}"
        )


def _archive_with_project(project_data: dict[str, Any]) -> bytes:
    """A minimal valid archive: project.json plus a manifest with its checksum."""
    project_bytes = json.dumps(project_data, indent=2).encode()
    manifest = {
        "format_version": "1.0",
        "exported_at": "2025-06-01T00:00:00Z",
        "project_name": project_data["name"],
        "checksums": {
            "project.json": f"sha256:{hashlib.sha256(project_bytes).hexdigest()}"
        },
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.json", project_bytes)
        zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode())
    return buf.getvalue()


def _run_import_capturing_inserts(
    runner: ProjectImportRunner, zip_bytes: bytes
) -> list[tuple[str, tuple[object, ...]]]:
    """Run a full import against a mocked database; return every INSERT with its args."""

    def mock_download_file(**kwargs: object) -> None:
        Path(str(kwargs["Filename"])).write_bytes(zip_bytes)

    runner._s3_client.download_file.side_effect = mock_download_file

    inserts: list[tuple[str, tuple[object, ...]]] = []

    async def tracking_execute(query: str, *args: object) -> None:
        if "INSERT" in query:
            inserts.append((query, args))

    conn = AsyncMock()
    conn.set_type_codec = AsyncMock()
    txn = MagicMock()
    txn.__aenter__ = AsyncMock(return_value=txn)
    txn.__aexit__ = AsyncMock(return_value=False)
    conn.transaction = MagicMock(return_value=txn)
    conn.execute = AsyncMock(side_effect=tracking_execute)
    conn.fetchval = AsyncMock(return_value=None)

    with patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg:
        mock_asyncpg.connect = AsyncMock(return_value=conn)
        runner.run(
            ProjectImportParams(
                user_id="00000000-0000-0000-0000-000000000001",
                s3_key="imports/test-export.zip",
                target_folder_id="00000000-0000-0000-0000-ffffffffffff",
            )
        )
    return inserts


def _user_project_view_state(
    inserts: list[tuple[str, tuple[object, ...]]],
) -> object:
    query, args = next(i for i in inserts if ".user_project" in i[0])
    return args[2]


class TestImportInitialViewState:
    """`user_project.initial_view_state` is NOT NULL; the archive may lack it.

    Regression: a project exported by someone without their own view-state
    row arrived with `initial_view_state: null` and the insert was refused.
    """

    @pytest.fixture()
    def runner(self) -> ProjectImportRunner:
        runner = ProjectImportRunner()
        settings = MagicMock()
        settings.customer_schema = "customer"
        settings.s3_bucket_name = "test-bucket"
        settings.max_upload_dataset_file_size = 5 * 1024 * 1024 * 1024
        runner.settings = settings
        runner._duckdb_con = MagicMock()
        runner._s3_client = MagicMock()
        runner._s3_client.head_object.return_value = {"ContentLength": 1}
        return runner

    def test_missing_view_state_gets_the_default(
        self, runner: ProjectImportRunner
    ) -> None:
        inserts = _run_import_capturing_inserts(
            runner, _archive_with_project({"name": "Shared Project"})
        )
        assert _user_project_view_state(inserts) == DEFAULT_INITIAL_VIEW_STATE

    def test_null_view_state_gets_the_default(
        self, runner: ProjectImportRunner
    ) -> None:
        inserts = _run_import_capturing_inserts(
            runner,
            _archive_with_project(
                {"name": "Shared Project", "initial_view_state": None}
            ),
        )
        assert _user_project_view_state(inserts) == DEFAULT_INITIAL_VIEW_STATE

    def test_present_view_state_is_kept(self, runner: ProjectImportRunner) -> None:
        view = {"zoom": 12, "latitude": 52.5, "longitude": 13.4}
        inserts = _run_import_capturing_inserts(
            runner,
            _archive_with_project(
                {"name": "Shared Project", "initial_view_state": view}
            ),
        )
        assert _user_project_view_state(inserts) == view


class TestImportWorkflowExportLinks:
    """An imported workflow keeps overwriting its imported result, and a
    dataset node reading that result follows the imported project entry.

    The project entry carries a ``workflow_export`` stamp naming the workflow
    whose export node it shows (see ``workflow_export_target``); workflow ids
    and entry ids are both regenerated on import.
    """

    LAYER = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

    @pytest.fixture()
    def runner(self) -> ProjectImportRunner:
        runner = ProjectImportRunner()
        settings = MagicMock()
        settings.customer_schema = "customer"
        settings.s3_bucket_name = "test-bucket"
        settings.max_upload_dataset_file_size = 5 * 1024 * 1024 * 1024
        runner.settings = settings
        runner._duckdb_con = MagicMock()
        runner._duckdb_con.execute.return_value.fetchall.return_value = [
            ("id", "INTEGER"),
            ("geometry", "GEOMETRY"),
        ]
        runner._s3_client = MagicMock()
        runner._s3_client.head_object.return_value = {"ContentLength": 1}
        return runner

    def _archive(self) -> bytes:
        stamp = {"workflow_id": "wf-1", "export_node_id": "export-1"}
        files: dict[str, bytes] = {
            "project.json": json.dumps({"name": "Chained"}).encode(),
            "layers/index.json": json.dumps(
                {"layers": [{"id": self.LAYER, "name": "Result", "type": "feature"}]}
            ).encode(),
            f"layers/{self.LAYER}/metadata.json": json.dumps(
                {
                    "id": self.LAYER,
                    "name": "Result",
                    "type": "feature",
                    "other_properties": {"workflow_export": stamp},
                }
            ).encode(),
            "layer_project_links.json": json.dumps(
                {
                    "links": [
                        {
                            "id": 101,
                            "layer_id": self.LAYER,
                            "name": "Result",
                            "order": 0,
                            "other_properties": {
                                "table_config": {"hidden": []},
                                "workflow_export": stamp,
                            },
                        }
                    ]
                }
            ).encode(),
            "workflows/wf-1.json": json.dumps(
                {
                    "id": "wf-1",
                    "name": "Chained",
                    "config": {
                        "nodes": [
                            {
                                "id": "dataset-1",
                                "data": {
                                    "type": "dataset",
                                    "layerId": self.LAYER,
                                    "projectLayerId": 101,
                                },
                            },
                            {"id": "export-1", "data": {"type": "export"}},
                        ],
                        "edges": [],
                    },
                }
            ).encode(),
        }
        manifest = {
            "format_version": "1.1",
            "exported_at": "2025-06-01T00:00:00Z",
            "project_name": "Chained",
            "checksums": {
                name: f"sha256:{hashlib.sha256(data).hexdigest()}"
                for name, data in files.items()
            },
            "layer_count": 1,
            "internal_layer_count": 1,
            "external_layer_count": 0,
            "workflow_count": 1,
            "report_count": 0,
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(name, data)
            zf.writestr(f"layers/{self.LAYER}/data.parquet", b"FAKE_PARQUET")
            zf.writestr("manifest.json", json.dumps(manifest).encode())
        return buf.getvalue()

    def test_entry_stamp_and_dataset_node_follow_the_imported_ids(
        self, runner: ProjectImportRunner
    ) -> None:
        zip_bytes = self._archive()
        runner._s3_client.download_file.side_effect = lambda **kw: Path(
            str(kw["Filename"])
        ).write_bytes(zip_bytes)

        link_inserts: list[tuple[object, ...]] = []
        workflow_inserts: list[tuple[object, ...]] = []

        async def execute(query: str, *args: object) -> None:
            if "INSERT INTO customer.workflow" in query:
                workflow_inserts.append(args)

        async def fetchval(query: str, *args: object) -> int:
            if "INSERT INTO customer.layer_project\n" in query:
                link_inserts.append(args)
                return 5001
            return 1

        conn = AsyncMock()
        conn.set_type_codec = AsyncMock()
        txn = MagicMock()
        txn.__aenter__ = AsyncMock(return_value=txn)
        txn.__aexit__ = AsyncMock(return_value=False)
        conn.transaction = MagicMock(return_value=txn)
        conn.execute = AsyncMock(side_effect=execute)
        conn.fetchval = AsyncMock(side_effect=fetchval)

        with patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg:
            mock_asyncpg.connect = AsyncMock(return_value=conn)
            runner.run(
                ProjectImportParams(
                    user_id="00000000-0000-0000-0000-000000000001",
                    s3_key="imports/chained.zip",
                    target_folder_id="00000000-0000-0000-0000-ffffffffffff",
                )
            )

        (workflow_args,) = workflow_inserts
        new_workflow_id = str(workflow_args[0])
        assert new_workflow_id != "wf-1"
        (link_args,) = link_inserts
        assert link_args[4] == {
            "table_config": {"hidden": []},
            "workflow_export": {
                "workflow_id": new_workflow_id,
                "export_node_id": "export-1",
            },
        }
        dataset_node = workflow_args[5]["nodes"][0]  # type: ignore[index]
        assert dataset_node["data"]["projectLayerId"] == 5001


class TestImportDucklakeLayerGeometry:
    """An exported empty layer must come back as a layer users can draw into."""

    @pytest.fixture
    def con(self) -> Any:
        import duckdb

        con = duckdb.connect()
        con.execute("INSTALL spatial; LOAD spatial")
        con.execute("ATTACH ':memory:' AS lake")
        yield con
        con.close()

    def _import(self, con: Any, parquet_path: Path) -> dict[str, str]:
        runner = ProjectImportRunner()
        runner.settings = MagicMock()
        runner._duckdb_con = con
        layer_id = "0f0e8a4c-5d1f-4c1b-9a51-0d8f2c7e4a10"
        runner._import_ducklake_layer(parquet_path, "user", layer_id)
        schema, table = runner._new_layer_tables[layer_id].split(".")[1:]
        return dict(
            con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_catalog = 'lake' AND table_schema = ? AND table_name = ?",
                [schema, table],
            ).fetchall()
        )

    def test_an_empty_layer_keeps_its_geometry_type(
        self, con: Any, tmp_path: Path
    ) -> None:
        """DuckDB writes no GeoParquet metadata for an empty table, so the
        geometry of an empty exported layer reads back as WKB BLOB."""
        con.execute(
            "CREATE TABLE src AS SELECT 'x' AS name, ST_Point(1, 1) AS geometry "
            "WHERE false"
        )
        parquet_path = tmp_path / "data.parquet"
        con.execute(f"COPY src TO '{parquet_path}' (FORMAT PARQUET)")
        assert (
            con.execute(f"DESCRIBE SELECT * FROM '{parquet_path}'").fetchall()[1][1]
            == "BLOB"
        )

        types = self._import(con, parquet_path)

        assert types["geometry"].startswith("GEOMETRY")
        assert types["name"] == "VARCHAR"

    def test_a_layer_with_features_keeps_its_geometry(
        self, con: Any, tmp_path: Path
    ) -> None:
        con.execute(
            "CREATE TABLE src AS SELECT 'x' AS name, ST_Point(7.1, 50.7) AS geometry"
        )
        parquet_path = tmp_path / "data.parquet"
        con.execute(f"COPY src TO '{parquet_path}' (FORMAT PARQUET)")

        types = self._import(con, parquet_path)

        assert types["geometry"].startswith("GEOMETRY")
        table = con.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_catalog = 'lake'"
        ).fetchone()
        assert con.execute(
            f'SELECT ST_AsText(geometry) FROM lake."{table[0]}"."{table[1]}"'
        ).fetchall() == [("POINT (7.1 50.7)",)]


class TestImportNamedStyles:
    """An archive's named styles (format 1.2) as the importer stores them."""

    def test_at_most_ten_named_styles_are_kept_with_the_active_one(self) -> None:
        from goatlib.style.context import DataContext

        doc = {
            "version": "1.0.0",
            "kind": "vector",
            "symbol": {"fill": {"color": "#00aa00"}},
        }
        link = {
            "styles": [
                {"name": f"s{i}", "position": i, "document": doc, "active": i == 11}
                for i in range(12)
            ]
        }
        styles, _ = ProjectImportRunner._link_styles(
            link,
            DataContext(kind="vector", geometry="polygon"),
            seed="L",
            asset_ids={},
            asset_for_url=None,
            stamp=lambda d: d,
        )
        assert len(styles) == 10
        assert [s["name"] for s in styles if s["active"]] == ["s11"]
        assert [s["name"] for s in styles][:9] == [f"s{i}" for i in range(9)]


DISTRICTS = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
#: Where an archive carries GOAT Style documents, and a name the messages give.
STYLE_PLACES = {
    "dataset": "Districts",
    "named": "Green",
    "workflow": "Buffer",
    "report": "Print",
}


def _style(version: str | int) -> dict[str, Any]:
    return {
        "version": version,
        "kind": "vector",
        "symbol": {"fill": {"color": "#00aa00"}},
    }


def _versioned_archive(
    where: str, version: str | int, goat_version: str | None = None
) -> bytes:
    """A format 1.2 archive with one polygon layer, its data and an icon, whose
    style at `where` says `version`; its other styles say 1.0.0."""
    styles = {
        place: _style(version if place == where else "1.0.0") for place in STYLE_PLACES
    }
    files: dict[str, bytes] = {
        "project.json": {"name": "Shared Project"},
        "layers/index.json": {
            "layers": [
                {
                    "id": DISTRICTS,
                    "name": "Districts",
                    "type": "feature",
                    "feature_layer_type": "standard",
                    "feature_layer_geometry_type": "polygon",
                    "style": styles["dataset"],
                }
            ]
        },
        "layer_project_links.json": {
            "links": [
                {
                    "id": 7,
                    "layer_id": DISTRICTS,
                    "name": "Districts",
                    "styles": [
                        {
                            "name": "Green",
                            "position": 0,
                            "document": styles["named"],
                            "active": True,
                        }
                    ],
                }
            ]
        },
        "workflows/wf-1.json": {
            "id": "wf-1",
            "name": "Buffer",
            "config": {
                "nodes": [
                    {
                        "id": "n1",
                        "data": {"type": "tool", "outputStyle": styles["workflow"]},
                    }
                ],
                "edges": [],
            },
        },
        "reports/r-1.json": {
            "id": "r-1",
            "name": "Print",
            "config": {
                "elements": [
                    {"config": {"locked_layer_styles": {"7": styles["report"]}}}
                ]
            },
        },
        "assets/index.json": {
            "assets": [
                {
                    "id": "icon-1",
                    "file_name": "pin.svg",
                    "mime_type": "image/svg+xml",
                    "asset_type": "icon",
                    "archive_path": "assets/icon-1.svg",
                }
            ]
        },
    }
    contents = {
        name: json.dumps(value, indent=2).encode() for name, value in files.items()
    }
    contents[f"layers/{DISTRICTS}/data.parquet"] = b"FAKE_PARQUET"
    contents["assets/icon-1.svg"] = b"<svg/>"
    manifest = {
        "format_version": "1.2",
        "goat_version": goat_version,
        "exported_at": "2026-11-19T00:00:00Z",
        "project_name": "Shared Project",
        "checksums": {
            name: f"sha256:{hashlib.sha256(data).hexdigest()}"
            for name, data in contents.items()
            if name.endswith(".json")
        },
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in contents.items():
            zf.writestr(name, data)
        zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode())
    return buf.getvalue()


@contextmanager
def _import_job(runner: ProjectImportRunner, zip_bytes: bytes) -> Iterator[Any]:
    """The import's surroundings, mocked: the archive in S3, core, DuckLake and the
    database. `calls` holds every statement the job sent, with its arguments."""

    def download(**kwargs: object) -> None:
        Path(str(kwargs["Filename"])).write_bytes(zip_bytes)

    runner._s3_client.download_file.side_effect = download
    calls: list[tuple[str, tuple[object, ...]]] = []

    async def execute(query: str, *args: object) -> None:
        calls.append((query, args))

    async def fetchval(query: str, *args: object) -> int:
        calls.append((query, args))
        return 1

    conn = AsyncMock()
    conn.set_type_codec = AsyncMock()
    txn = MagicMock()
    txn.__aenter__ = AsyncMock(return_value=txn)
    txn.__aexit__ = AsyncMock(return_value=False)
    conn.transaction = MagicMock(return_value=txn)
    conn.execute = AsyncMock(side_effect=execute)
    conn.fetchval = AsyncMock(side_effect=fetchval)
    core = MagicMock()
    core.upload_ids.return_value = set()
    core.upload.return_value = "new-icon"
    with (
        patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg,
        patch("goatlib.tools.project_import.CoreSession", return_value=core),
        patch.object(runner, "_import_ducklake_layer") as ducklake,
        patch.object(runner, "_get_ducklake_snapshot_id", return_value=None),
    ):
        mock_asyncpg.connect = AsyncMock(return_value=conn)
        yield SimpleNamespace(
            params=ProjectImportParams(
                user_id="00000000-0000-0000-0000-000000000001",
                s3_key="imports/test-export.zip",
                target_folder_id="00000000-0000-0000-0000-ffffffffffff",
                core_url="http://core:8000",
                access_token="tok",
            ),
            calls=calls,
            core=core,
            ducklake=ducklake,
            connect=mock_asyncpg.connect,
        )


def _stored_styles(calls: list[tuple[str, tuple[object, ...]]]) -> list[Any]:
    """The documents of the `layer_style` rows the job inserted."""
    return [
        json.loads(arg)
        for query, args in calls
        if re.search(r"INSERT INTO \w+\.layer_style\s*\(", query)
        for arg in args
        if isinstance(arg, str) and arg.startswith("{")
    ]


def _config_style_versions(calls: list[tuple[str, tuple[object, ...]]]) -> list[Any]:
    """The versions of the styles inside the workflow and report layout configs
    the job inserted."""
    from goatlib.style.configs import config_styles

    return [
        style["version"]
        for query, args in calls
        if re.search(r"INSERT INTO \w+\.(workflow|report_layout)\b", query)
        for arg in args
        if isinstance(arg, dict)
        for style in config_styles(arg)
    ]


class TestImportStyleVersions:
    """An archive written by a newer GOAT (spec 14): a style of a newer minor or
    major GOAT Style version refuses the whole import before anything is written;
    a newer patch is imported with a warning."""

    @pytest.fixture()
    def runner(self) -> ProjectImportRunner:
        runner = ProjectImportRunner()
        settings = MagicMock()
        settings.customer_schema = "customer"
        settings.s3_bucket_name = "test-bucket"
        settings.max_upload_dataset_file_size = 5 * 1024 * 1024 * 1024
        runner.settings = settings
        runner._duckdb_con = MagicMock()
        runner._s3_client = MagicMock()
        runner._s3_client.head_object.return_value = {"ContentLength": 1}
        return runner

    @pytest.mark.parametrize("version", ["1.9.0", "2.0.0"])
    @pytest.mark.parametrize("where", list(STYLE_PLACES))
    def test_import_refuses_a_newer_minor_style_before_writing(
        self, runner: ProjectImportRunner, where: str, version: str
    ) -> None:
        with _import_job(runner, _versioned_archive(where, version)) as job:
            with pytest.raises(ValueError) as refused:
                runner.run(job.params)
        message = str(refused.value)
        assert STYLE_PLACES[where] in message
        assert f"GOAT Style {version}" in message
        assert f"reads up to {versions.SPEC_VERSION}" in message
        assert "Update GOAT" in message
        job.core.upload.assert_not_called()
        job.ducklake.assert_not_called()
        job.connect.assert_not_called()
        assert job.calls == []

    def test_the_refusal_names_the_goat_that_exported_the_project(
        self, runner: ProjectImportRunner
    ) -> None:
        archive = _versioned_archive("named", "1.9.0", goat_version="3.4.0")
        with _import_job(runner, archive) as job:
            with pytest.raises(ValueError) as refused:
                runner.run(job.params)
        assert "exported from GOAT 3.4.0" in str(refused.value)
        assert "GOAT Style 1.9.0" in str(refused.value)

    @pytest.mark.parametrize("where", list(STYLE_PLACES))
    def test_import_takes_a_newer_patch_with_a_warning(
        self,
        runner: ProjectImportRunner,
        where: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with (
            _import_job(runner, _versioned_archive(where, "1.1.9")) as job,
            caplog.at_level("WARNING"),
        ):
            result = runner.run(job.params)
        [warning] = result["warnings"]
        assert STYLE_PLACES[where] in warning and "1.1.9" in warning
        assert any(warning in r.getMessage() for r in caplog.records)
        job.ducklake.assert_called_once()
        documents = _stored_styles(job.calls)
        assert len(documents) == 2
        assert {d["version"] for d in documents} == {"1.0.0"}
        assert {d["symbol"]["fill"]["color"] for d in documents} == {"#00aa00"}
        # The styles inside the workflow and report layout configs too.
        assert _config_style_versions(job.calls) == ["1.0.0", "1.0.0"]

    @pytest.mark.parametrize("where", list(STYLE_PLACES))
    def test_the_integer_version_1_imports_as_1_0_0_without_a_warning(
        self, runner: ProjectImportRunner, where: str
    ) -> None:
        with _import_job(runner, _versioned_archive(where, 1)) as job:
            result = runner.run(job.params)
        assert result["warnings"] == []
        documents = _stored_styles(job.calls)
        assert len(documents) == 2
        assert {d["version"] for d in documents} == {"1.0.0"}
        assert {d["symbol"]["fill"]["color"] for d in documents} == {"#00aa00"}


# --- connections (connections spec section 12, goatlib.tools.project_connections)

LAYER = "11111111-1111-1111-1111-111111111111"
CONNECTION = "22222222-2222-2222-2222-222222222222"
EXISTING = "33333333-3333-3333-3333-333333333333"
SPACE = "44444444-4444-4444-4444-444444444444"
HOME = "55555555-5555-5555-5555-555555555555"
TARGET_FOLDER = "00000000-0000-0000-0000-ffffffffffff"
USER = "00000000-0000-0000-0000-000000000001"
GETMAP = (
    "https://geo.example.org/wms?bbox={bbox-epsg-3857}&SERVICE=WMS"
    "&REQUEST=GetMap&LAYERS=a&STYLES=&FORMAT=image/png&CRS=EPSG:3857"
)
LEGEND = "https://geo.example.org/wms?REQUEST=GetLegendGraphic&LAYER=a"
STYLES = [{"name": "default", "title": "Default", "legend_url": LEGEND}]


def _exported_connection(**extra: Any) -> dict[str, Any]:
    return {
        "id": CONNECTION,
        "kind": "wms",
        "name": "Geodata",
        "url": "https://geo.example.org/wms",
        "config": {},
        "delivery": "browser",
        "auth_kind": "none",
        **extra,
    }


def _exported_link(**extra: Any) -> dict[str, Any]:
    return {
        "layer_id": LAYER,
        "connection_id": CONNECTION,
        "resource": {"layers": ["a"]},
        "legend_urls": [LEGEND],
        "styles": STYLES,
        "state": "ok",
        **extra,
    }


def _layer(**extra: Any) -> ExportLayerMetadata:
    return ExportLayerMetadata.model_validate(
        {
            "id": LAYER,
            "name": "Aerial",
            "type": "raster",
            "data_type": "wms",
            "url": GETMAP,
            **extra,
        }
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"url": "https://geo.example.org/wms?map=a\u0000b"},
        {"url": "https://geo.example.org/wms\u0007"},
        {"url": "https://[::1/wms"},
        {"url": "https://geo.example.org:port/wms"},
        {"url": "ftp://geo.example.org/wms"},
        {"url": "https:///wms"},
        {"url": "https://ann:pw@geo.example.org/wms"},
        {"url": "https://geo.example.org/" + "a" * 4096},
        {"name": "Geo\u0000data"},
        {"name": ""},
        {"name": "n" * 256},
        {"config": {"title": "a\u0000b"}},
        {"config": {"title": "a" * 5000}},
        {"config": {"api_key_in": "body"}},
        {"config": {"api_key_name": "x key"}},
        {"config": {"api_key_name": "a" * 65}},
        {"config": {"layer_count": "many"}},
        {"config": ["apikey"]},
        {"kind": "gopher"},
        {"delivery": "courier"},
        {"auth_kind": "oauth"},
        {"kind": "cog", "auth_kind": "basic"},
        {"id": 7},
        {"url": None},
    ],
)
def test_connection_that_does_not_validate_is_left_out(fields: dict[str, Any]) -> None:
    assert imported_connection(_exported_connection(**fields)) is None


def test_connection_validates_without_its_secrets() -> None:
    """Fields beyond the exported ones are not read; a sign-in makes the
    connection server delivered, as on create; the address loses its
    surrounding blanks, as core's `check_service_url` does."""
    connection = imported_connection(
        _exported_connection(
            url="  https://GEO.example.org:443/wms?SERVICE=WMS&map=a ",
            auth_kind="basic",
            secret_encrypted="gAAAAA-token",
            service_description={"title": "stored-marker"},
        )
    )
    assert connection is not None
    assert connection.address == "https://geo.example.org/wms?map=a"
    assert connection.url == "https://GEO.example.org:443/wms?SERVICE=WMS&map=a"
    assert connection.host == "geo.example.org"
    assert connection.delivery == "server"
    assert "secret" not in repr(connection)
    assert "stored-marker" not in repr(connection)


def _placed(
    connection_fields: dict[str, Any] | None = None,
    layer_fields: dict[str, Any] | None = None,
    **link_fields: Any,
) -> Any:
    connection = imported_connection(_exported_connection(**(connection_fields or {})))
    assert connection is not None
    return place_link(
        connection,
        _layer(**(layer_fields or {})),
        ExportConnectionLayer.model_validate(_exported_link(**link_fields)),
    )


def test_browser_link_keeps_url_legends_and_styles() -> None:
    placed = _placed(legend_urls=[LEGEND, "javascript:alert(1)", "/relative.png"])
    assert placed.url == GETMAP
    assert placed.resource == {"layers": ["a"], "styles": []}
    assert placed.legend_urls == [LEGEND]
    assert placed.styles == STYLES


def test_server_link_draws_through_goat() -> None:
    """No address and no legend of its own, whatever the archive says (an
    address it drops is not even read); the style names stay."""
    for layer_url in (GETMAP, GETMAP + "\u0000", None):
        placed = _placed({"delivery": "server"}, {"url": layer_url})
        assert placed.url is None
        assert placed.legend_urls is None
        assert placed.styles == [
            {"name": "default", "title": "Default", "legend_url": None}
        ]


def test_styles_only_for_one_service_layer() -> None:
    placed = _placed(resource={"layers": ["a", "b"]})
    assert placed.styles is None


def test_wfs_link_of_a_copy() -> None:
    placed = _placed(
        {"kind": "wfs"},
        {"type": "feature", "data_type": None, "url": None},
        resource={"type_name": "ave:Flurstueck"},
    )
    assert placed.url is None
    assert placed.resource == {"type_name": "ave:Flurstueck"}
    assert placed.legend_urls is None and placed.styles is None


@pytest.mark.parametrize(
    ("connection_fields", "layer_fields", "link_fields"),
    [
        ({}, {}, {"resource": {"layers": ["a\u0000b"]}}),
        ({}, {}, {"resource": {"layers": ["a"], "url": "https://x.example.org"}}),
        ({}, {}, {"resource": {"layers": []}}),
        ({}, {}, {"styles": [{"name": "a\u0001"}]}),
        ({}, {}, {"legend_urls": ["https://geo.example.org/l\u0000.png"]}),
        ({}, {}, {"state": "maybe"}),
        ({}, {"data_type": "wmts"}, {}),
        ({}, {"type": "feature"}, {}),
        ({}, {"url": None}, {}),
        ({}, {"url": "javascript:alert(1)"}, {}),
        ({"kind": "wfs"}, {}, {"resource": {"type_name": "a"}}),
    ],
)
def test_link_that_does_not_validate_is_unlinked(
    connection_fields: dict[str, Any],
    layer_fields: dict[str, Any],
    link_fields: dict[str, Any],
) -> None:
    assert _placed(connection_fields, layer_fields, **link_fields) is None


OLD_KEYS = {
    "layers": ["a"],
    "legend_urls": [LEGEND],
    "service_styles": [{"name": "default", "title": "Default", "legendUrl": LEGEND}],
    "tile_size": 512,
}


def test_legacy_wms_layer_gets_a_browser_source() -> None:
    source = legacy_source(_layer(other_properties=OLD_KEYS), frozenset())
    assert source is not None
    assert source.kind == "wms"
    assert source.address == "https://geo.example.org/wms"
    assert source.host == "geo.example.org"
    assert source.placement.url == GETMAP
    assert source.placement.resource == {
        "layers": ["a"],
        "styles": [""],
        "format": "image/png",
        "crs": "EPSG:3857",
    }
    assert source.placement.legend_urls == [LEGEND]
    assert source.placement.styles == STYLES


@pytest.mark.parametrize(
    "layer_fields",
    [
        # GOAT's own storage, not a service.
        {"data_type": "cog", "url": "https://files.example.com/goat/dem.tif"},
        # No service layer to read.
        {"url": "https://geo.example.org/wms?SERVICE=WMS", "other_properties": {}},
        {"url": None},
        {"url": "https://[::1/wms?LAYERS=a"},
        {"url": "https://ann:pw@geo.example.org/wms?LAYERS=a"},
        {"url": GETMAP + "\u0000"},
        {"other_properties": {**OLD_KEYS, "service_styles": [{"name": "a\u0001"}]}},
        {"type": "feature", "data_type": "wfs"},
        {"data_type": None},
    ],
)
def test_legacy_layer_that_stays_as_it_is(layer_fields: dict[str, Any]) -> None:
    hosts = frozenset({"files.example.com"})
    assert legacy_source(_layer(**layer_fields), hosts) is None


def test_legacy_cog_off_goat_storage_and_xyz() -> None:
    hosts = frozenset({"files.example.com"})
    cog = legacy_source(
        _layer(data_type="cog", url="https://dem.example.org/dem.tif"), hosts
    )
    assert cog is not None and cog.kind == "cog" and cog.placement.resource == {}
    xyz = legacy_source(
        _layer(data_type="xyz", url="https://{s}.tiles.example.org/{z}/{x}/{y}.png"),
        hosts,
    )
    assert (
        xyz is not None
        and xyz.address == "https://{s}.tiles.example.org/{z}/{x}/{y}.png"
    )
    # A subdomain list in the host is no port: linked, the list kept.
    listed = legacy_source(
        _layer(
            data_type="xyz",
            url="https://{switch:T0,t1}.tiles.example.org/{z}/{x}/{-y}.png",
        ),
        hosts,
    )
    assert (
        listed is not None
        and listed.address
        == "https://{switch:t0,t1}.tiles.example.org/{z}/{x}/{-y}.png"
    )


def test_legacy_legend_urls_keep_only_web_addresses() -> None:
    """The same rule as core's compatibility path (`legacy_legend_urls`): a
    legend URL a browser may not load is dropped, the layer still linked."""
    source = legacy_source(
        _layer(
            other_properties={
                **OLD_KEYS,
                "legend_urls": ["https://x.example.org/\u0000", "javascript:x", LEGEND],
            }
        ),
        frozenset(),
    )
    assert source is not None and source.placement.legend_urls == [LEGEND]


def test_legacy_wmts_tile_template_has_an_empty_resource() -> None:
    """Ruling T14-1, through `resource_from_legacy`: a z/x/y template stored
    as WMTS is a direct address, whatever `other_properties.layers` says."""
    source = legacy_source(
        _layer(
            data_type="wmts",
            url="https://t.example.org/tiles/{z}/{x}/{y}.png",
            other_properties={"layers": ["a"]},
        ),
        frozenset(),
    )
    assert source is not None and source.placement.resource == {}
    assert source.placement.styles is None


class _Targets:
    """Stands in for `ConnectionTargets`: every lookup finds `EXISTING`, or
    nothing when `space` is False."""

    def __init__(self, space: bool = True) -> None:
        self.space = space

    async def for_archive(self, connection: Any) -> uuid.UUID | None:
        return uuid.UUID(EXISTING) if self.space else None

    async def for_legacy(self, source: Any) -> uuid.UUID | None:
        return uuid.UUID(EXISTING) if self.space else None


def _index(**link_fields: Any) -> ConnectionIndex:
    connection = imported_connection(_exported_connection())
    assert connection is not None
    link = ExportConnectionLayer.model_validate(_exported_link(**link_fields))
    return ConnectionIndex(connections={CONNECTION: connection}, links={LAYER: link})


async def test_link_states_on_import() -> None:
    """The connection is live after the import (found or created), so a link
    that said its source was missing draws again; one no longer offered
    stays so."""
    for exported, imported in (
        ("ok", "ok"),
        ("source_missing", "ok"),
        ("no_longer_offered", "no_longer_offered"),
    ):
        source = await connection_source(
            _layer(),
            _index(state=exported),
            _Targets(),
            frozenset(),  # type: ignore[arg-type]
        )
        assert source is not None and source.state == imported


async def test_every_unlinked_layer_is_logged_by_its_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING", logger="goatlib.tools.project_connections")
    cases: list[tuple[Any, Any]] = [
        # A link whose connection is not in the archive.
        (_layer(), ConnectionIndex(connections={}, links=_index().links)),
        # A link that does not pass the checks.
        (_layer(), _index(resource={"layers": []})),
        # An archive before connections, nothing a connection can hold.
        (_layer(url="https://geo.example.org/wms?SERVICE=WMS"), None),
    ]
    for layer, index in cases:
        caplog.clear()
        assert (
            await connection_source(layer, index, _Targets(), frozenset())  # type: ignore[arg-type]
            is None
        )
        assert LAYER in caplog.text
    # No space to create a connection in.
    for layer, index in (
        (_layer(), _index()),
        (_layer(other_properties=OLD_KEYS), None),
    ):
        caplog.clear()
        assert (
            await connection_source(layer, index, _Targets(space=False), frozenset())  # type: ignore[arg-type]
            is None
        )
        assert LAYER in caplog.text
    # A layer no service draws (a feature layer) is not a skip: nothing logged.
    caplog.clear()
    feature = _layer(type="feature", data_type=None, url=None)
    assert await connection_source(feature, None, _Targets(), frozenset()) is None  # type: ignore[arg-type]
    assert caplog.text == ""


def test_goat_storage_hosts_come_from_the_s3_settings() -> None:
    settings = MagicMock()
    settings.s3_public_endpoint_url = "https://Files.example.com"
    settings.s3_endpoint_url = "http://storage.example.org:9000"
    assert goat_storage_hosts(settings) == frozenset(
        {"files.example.com", "storage.example.org"}
    )
    assert goat_storage_hosts(MagicMock()) == frozenset()


class _Records:
    """A fake asyncpg connection for `_insert_pg_records` that answers the
    connection lookups and records every statement."""

    def __init__(self, candidates: list[dict[str, Any]] | None = None) -> None:
        self.candidates = candidates or []
        self.statements: list[tuple[str, tuple[object, ...]]] = []
        self.conn = AsyncMock()
        self.conn.set_type_codec = AsyncMock()
        txn = MagicMock()
        txn.__aenter__ = AsyncMock(return_value=txn)
        txn.__aexit__ = AsyncMock(return_value=False)
        self.conn.transaction = MagicMock(return_value=txn)
        self.conn.execute = AsyncMock(side_effect=self._execute)
        self.conn.fetchval = AsyncMock(side_effect=self._fetchval)
        self.conn.fetch = AsyncMock(side_effect=self._fetch)
        self.conn.close = AsyncMock()

    async def _execute(self, query: str, *args: object) -> None:
        self.statements.append((query, args))

    async def _fetchval(self, query: str, *args: object) -> object:
        self.statements.append((query, args))
        if "SELECT space_id FROM customer.folder" in query:
            return uuid.UUID(SPACE)
        if "name = 'home'" in query:
            return uuid.UUID(HOME)
        if "can('folder'" in query:
            return True
        return 1

    async def _fetch(self, query: str, *args: object) -> list[dict[str, Any]]:
        self.statements.append((query, args))
        if "FROM customer.connection c" in query:
            return self.candidates
        return []

    def inserts(self, table: str) -> list[tuple[object, ...]]:
        return [
            args
            for query, args in self.statements
            if f"INSERT INTO customer.{table}\n" in query
            or f"INSERT INTO customer.{table} " in query
        ]


async def _insert_records(
    tmp_path: Path, files: dict[str, Any], records: _Records
) -> dict[str, str]:
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content))
    runner = ProjectImportRunner()
    settings = MagicMock()
    settings.customer_schema = "customer"
    settings.s3_public_endpoint_url = None
    settings.s3_endpoint_url = None
    runner.settings = settings
    id_map = runner._generate_id_mapping(tmp_path)
    with patch("goatlib.tools.project_import.asyncpg") as mock_asyncpg:
        mock_asyncpg.connect = AsyncMock(return_value=records.conn)
        await runner._insert_pg_records(
            archive_dir=tmp_path,
            id_map=id_map,
            new_project_id="00000000-0000-0000-0000-0000000000aa",
            new_user_id=USER,
            target_folder_id=TARGET_FOLDER,
        )
    return id_map


def _files(
    layer: dict[str, Any],
    connections: dict[str, Any] | None,
    link_properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    files: dict[str, Any] = {
        "project.json": {"name": "Imported"},
        "layers/index.json": {"layers": [layer]},
        "layer_project_links.json": {
            "links": [
                {
                    "id": 1,
                    "layer_id": layer["id"],
                    "name": "Aerial",
                    "other_properties": link_properties,
                }
            ]
        },
    }
    if connections is not None:
        files["connections.json"] = connections
    return files


async def test_import_reuses_readable_connection(tmp_path: Path) -> None:
    """A readable connection with the same normalised address, kind, sign-in
    kind and delivery is linked; none is created."""
    records = _Records(
        candidates=[
            {"id": uuid.UUID(EXISTING), "url": "https://GEO.example.org:443/wms"}
        ]
    )
    id_map = await _insert_records(
        tmp_path,
        _files(
            {**_layer().model_dump(), "other_properties": OLD_KEYS},
            {
                "connections": [_exported_connection()],
                "connection_layers": [_exported_link()],
            },
        ),
        records,
    )

    lookup = next(q for q, _ in records.statements if "FROM customer.connection c" in q)
    assert "can('connection'" in lookup
    assert "deleted_at IS NULL" in lookup
    assert records.inserts("connection") == []
    (link,) = records.inserts("connection_layer")
    assert link[:2] == (uuid.UUID(id_map[LAYER]), uuid.UUID(EXISTING))
    # A live layer: no schedule and no refresh status.
    assert link[2:] == ({"layers": ["a"], "styles": []}, [LEGEND], STYLES, "ok", None)
    (layer,) = records.inserts("layer")
    assert layer[10] == GETMAP
    assert layer[11] == {"tile_size": 512}


async def test_import_creates_needs_sign_in_and_links_layers(tmp_path: Path) -> None:
    """No readable match: a connection owned by the importer in the target
    space's home folder, waiting for its sign-in; the server delivered layer
    has no address of its own."""
    records = _Records()
    id_map = await _insert_records(
        tmp_path,
        _files(
            _layer().model_dump(),
            {
                "connections": [
                    _exported_connection(
                        delivery="server",
                        auth_kind="api_key",
                        secret_encrypted="gAAAAA-token",
                    )
                ],
                "connection_layers": [_exported_link()],
            },
            link_properties=OLD_KEYS,
        ),
        records,
    )

    ((query, args),) = [
        (q, a)
        for q, a in records.statements
        if "INSERT INTO customer.connection\n" in q
    ]
    for column in ("secret", "service_description", "described_at"):
        assert column not in query
    new_id = args[0]
    assert args[1:] == (
        "Geodata",
        "wms",
        "https://geo.example.org/wms",
        {},
        "server",
        "api_key",
        "needs_sign_in",
        uuid.UUID(USER),
        uuid.UUID(SPACE),
        uuid.UUID(HOME),
    )
    (link,) = records.inserts("connection_layer")
    assert link == (
        uuid.UUID(id_map[LAYER]),
        new_id,
        {"layers": ["a"], "styles": []},
        None,
        [{"name": "default", "title": "Default", "legend_url": None}],
        "ok",
        None,
    )
    (layer,) = records.inserts("layer")
    assert layer[10] is None
    (project_link,) = [
        a for q, a in records.statements if "INSERT INTO customer.layer_project\n" in q
    ]
    assert project_link[4] == {"tile_size": 512}


async def test_import_old_archive_places_service_keys(tmp_path: Path) -> None:
    """An archive without `connections.json` (format 1.1 and 1.2): its WMS
    layer is drawn from a browser connection made for its address, and the
    service keys leave `other_properties`."""
    records = _Records()
    id_map = await _insert_records(
        tmp_path,
        _files(
            {**_layer().model_dump(), "other_properties": OLD_KEYS},
            None,
            link_properties=OLD_KEYS,
        ),
        records,
    )

    lookup = next(q for q, _ in records.statements if "FROM customer.connection c" in q)
    assert "can('connection'" in lookup
    ((query, args),) = [
        (q, a)
        for q, a in records.statements
        if "INSERT INTO customer.connection\n" in q
    ]
    assert args[1:] == (
        "geo.example.org (WMS)",
        "wms",
        "https://geo.example.org/wms",
        {},
        "browser",
        "none",
        "unknown",
        uuid.UUID(USER),
        uuid.UUID(SPACE),
        uuid.UUID(HOME),
    )
    (link,) = records.inserts("connection_layer")
    assert link == (
        uuid.UUID(id_map[LAYER]),
        args[0],
        {"layers": ["a"], "styles": [""], "format": "image/png", "crs": "EPSG:3857"},
        [LEGEND],
        STYLES,
        "ok",
        None,
    )
    (layer,) = records.inserts("layer")
    assert layer[10] == GETMAP
    assert layer[11] == {"tile_size": 512}
    (project_link,) = [
        a for q, a in records.statements if "INSERT INTO customer.layer_project\n" in q
    ]
    assert project_link[4] == {"tile_size": 512}


async def test_new_archive_layer_without_link_is_not_placed(tmp_path: Path) -> None:
    """With `connections.json`, a layer that has no link is imported as it
    was exported: nothing is looked up or created for it."""
    records = _Records()
    await _insert_records(
        tmp_path,
        _files(
            {**_layer().model_dump(), "other_properties": OLD_KEYS},
            {"connections": [], "connection_layers": []},
        ),
        records,
    )
    assert not any("connection" in q for q, _ in records.statements)
    (layer,) = records.inserts("layer")
    assert layer[11] == OLD_KEYS


# --- OGC service entries (format 1.3, connectors spec 14.1) -------------------

PARENT = "66666666-6666-6666-6666-666666666666"
WMS_SERVICE = "77777777-7777-7777-7777-777777777777"
WFS_SERVICE = "88888888-8888-8888-8888-888888888888"
COPY = "99999999-9999-9999-9999-999999999999"
EXISTING_PARENT = "aaaaaaaa-0000-0000-0000-000000000000"
OGC_ADDRESS = "https://geo.example.org/geoserver/ows"
WMS_ADDRESS = "https://geo.example.org/geoserver/wms"
WFS_ADDRESS = "https://geo.example.org/geoserver/wfs"
OFFERS = [
    {"kind": "wms", "url": WMS_ADDRESS, "version": "1.3.0", "count": 2},
    {"kind": "wfs", "url": WFS_ADDRESS, "version": "2.0.0", "count": 1},
]


def _wms_service(**extra: Any) -> dict[str, Any]:
    return {"id": WMS_SERVICE, "kind": "wms", "url": WMS_ADDRESS, "config": {}, **extra}


def _wfs_service(**extra: Any) -> dict[str, Any]:
    return {
        "id": WFS_SERVICE,
        "kind": "wfs",
        "url": WFS_ADDRESS,
        "config": {"protocol": "wfs"},
        **extra,
    }


def _ogc_entry(**extra: Any) -> dict[str, Any]:
    return {
        "id": PARENT,
        "kind": "ogc",
        "name": "Geoserver",
        "url": OGC_ADDRESS,
        "config": {"offers": OFFERS},
        "delivery": "browser",
        "auth_kind": "none",
        "children": [_wms_service(), _wfs_service()],
        **extra,
    }


def _copy_layer() -> dict[str, Any]:
    return {"id": COPY, "name": "Flurstuecke", "type": "feature"}


def _ogc_files(
    entry: dict[str, Any] | None = None,
    *,
    copy_link: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A 1.3 archive: a WMS layer and a WFS copy of one OGC service entry."""
    layers = [_layer().model_dump(), _copy_layer()]
    return {
        "project.json": {"name": "Imported"},
        "layers/index.json": {"layers": layers},
        "layer_project_links.json": {
            "links": [
                {"id": index + 1, "layer_id": layer["id"], "name": layer["name"]}
                for index, layer in enumerate(layers)
            ]
        },
        "connections.json": {
            "connections": [entry if entry is not None else _ogc_entry()],
            "connection_layers": [
                _exported_link(connection_id=WMS_SERVICE),
                copy_link
                or {
                    "layer_id": COPY,
                    "connection_id": WFS_SERVICE,
                    "resource": {"type_name": "ave:Flurstueck"},
                    "legend_urls": None,
                    "styles": None,
                    "state": "ok",
                },
            ],
        },
    }


def _index_of(tmp_path: Path, entry: dict[str, Any]) -> ConnectionIndex:
    (tmp_path / "connections.json").write_text(
        json.dumps({"connections": [entry], "connection_layers": []})
    )
    index = load_connection_index(tmp_path)
    assert index is not None
    return index


def test_ogc_entry_validates_with_its_services(tmp_path: Path) -> None:
    """Each service is read as the connection a layer draws from: its own
    kind and address, its entry's delivery, sign-in kind and name."""
    index = _index_of(tmp_path, _ogc_entry(delivery="server", auth_kind="basic"))
    assert set(index.children) == {WMS_SERVICE, WFS_SERVICE}
    wfs = index.children[WFS_SERVICE]
    assert wfs.parent.kind == "ogc"
    assert wfs.parent.address == OGC_ADDRESS
    assert wfs.protocol == "wfs"
    assert (wfs.connection.kind, wfs.connection.url) == ("wfs", WFS_ADDRESS)
    assert wfs.connection.address == WFS_ADDRESS
    assert wfs.connection.host == "geo.example.org"
    assert (wfs.connection.delivery, wfs.connection.auth_kind) == ("server", "basic")
    assert wfs.connection.name == "Geoserver"
    assert index.children[WMS_SERVICE].protocol is None


@pytest.mark.parametrize(
    "fields",
    [
        {"url": "https://geo.example.org/wms\u0000"},
        {"url": "ftp://geo.example.org/wms"},
        {"url": "https://ann:pw@geo.example.org/wms"},
        {"url": None},
        {"kind": "ogc"},
        {"kind": "gopher"},
        {"config": {"title": "a\u0000b"}},
        {"config": {"protocol": "gopher"}},
        {"config": ["protocol"]},
        {"id": 7},
    ],
)
def test_service_that_does_not_validate_is_left_out(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    """Only the service is left out (its layers import unlinked); the
    entry's other services stay."""
    index = _index_of(
        tmp_path, _ogc_entry(children=[_wms_service(**fields), _wfs_service()])
    )
    assert set(index.children) == {WFS_SERVICE}


def test_services_of_a_single_kind_entry_are_ignored(tmp_path: Path) -> None:
    """Only an OGC service entry holds services."""
    index = _index_of(tmp_path, _exported_connection(children=[_wfs_service()]))
    assert index.children == {}
    assert set(index.connections) == {CONNECTION}


def test_offers_never_reach_an_imported_config(tmp_path: Path) -> None:
    """An entry's offers decide where its sign-in may go, so only the server
    writes them (a job's insert with offers is refused and would end the
    import): neither an entry, a service nor a single kind connection keeps
    them from the archive."""
    standalone = imported_connection(
        _exported_connection(kind="wfs", config={"offers": OFFERS, "title": "t"})
    )
    assert standalone is not None and standalone.config == {"title": "t"}
    index = _index_of(
        tmp_path,
        _ogc_entry(
            config={"offers": OFFERS, "api_key_in": "header"},
            children=[_wfs_service(config={"protocol": "wfs", "offers": OFFERS})],
        ),
    )
    service = index.children[WFS_SERVICE]
    assert service.parent.config == {"api_key_in": "header"}
    assert service.connection.config == {"api_key_in": "header", "protocol": "wfs"}


def test_an_entry_whose_offers_are_too_large_keeps_its_services(
    tmp_path: Path,
) -> None:
    """Offers are not imported, so their size does not count."""
    offers = [{"kind": "wms", "url": WMS_ADDRESS, "title": "x" * 200}] * 100
    index = _index_of(tmp_path, _ogc_entry(config={"offers": offers}))
    assert set(index.children) == {WMS_SERVICE, WFS_SERVICE}


class _OgcRecords(_Records):
    """`_Records` with OGC service entries: the lookups of an entry (kind
    `ogc`) answer `parents`, any other lookup `candidates`;
    `connection_child` answers one id per entry and kind, or is refused for
    the kinds in `refuse` as the function refuses (an error)."""

    def __init__(
        self,
        parents: list[dict[str, Any]] | None = None,
        candidates: list[dict[str, Any]] | None = None,
        refuse: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(candidates)
        self.parents = parents or []
        self.refuse = refuse

    async def _fetch(self, query: str, *args: object) -> list[dict[str, Any]]:
        self.statements.append((query, args))
        if "FROM customer.connection c" in query:
            return self.parents if args[0] == "ogc" else self.candidates
        return []

    async def _fetchval(self, query: str, *args: object) -> object:
        if "connection_child(" in query:
            self.statements.append((query, args))
            if args[1] in self.refuse:
                raise asyncpg.InvalidParameterValueError(
                    "connection_child: the address is not on the server"
                )
            return uuid.uuid5(uuid.NAMESPACE_URL, f"{args[0]}/{args[1]}")
        return await super()._fetchval(query, *args)

    def child_calls(self) -> list[tuple[object, ...]]:
        return [a for q, a in self.statements if "connection_child(" in q]

    def stamps(self) -> list[tuple[object, ...]]:
        return [
            a
            for q, a in self.statements
            if "UPDATE customer.connection_layer" in q and "last_success_at" in q
        ]


def _service_id(parent: str, kind: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"{uuid.UUID(parent)}/{kind}")


async def test_import_reuses_readable_ogc_entry_and_makes_its_services(
    tmp_path: Path,
) -> None:
    """A readable entry with the same normalised address, sign-in kind and
    delivery is reused; the services the layers need are made through
    `connection_child` (never inserted directly), each in a savepoint. The
    copy starts Off and Updated, with the import as its last good read; the
    live layer has no refresh status."""
    records = _OgcRecords(
        parents=[{"id": uuid.UUID(EXISTING_PARENT), "url": OGC_ADDRESS + "#x"}]
    )
    id_map = await _insert_records(tmp_path, _ogc_files(), records)

    lookup, lookup_args = next(
        (q, a) for q, a in records.statements if "FROM customer.connection c" in q
    )
    assert "parent_id IS NULL" in lookup
    assert lookup_args[:3] == ("ogc", "none", "browser")
    assert records.inserts("connection") == []
    assert records.child_calls() == [
        (uuid.UUID(EXISTING_PARENT), "wms", WMS_ADDRESS, None),
        (uuid.UUID(EXISTING_PARENT), "wfs", WFS_ADDRESS, "wfs"),
    ]
    # The outer transaction, then one savepoint per service.
    assert records.conn.transaction.call_count == 3
    links = {link[0]: link for link in records.inserts("connection_layer")}
    live = links[uuid.UUID(id_map[LAYER])]
    assert live[1] == _service_id(EXISTING_PARENT, "wms")
    assert live[5:] == ("ok", None)
    copy = links[uuid.UUID(id_map[COPY])]
    assert copy[1] == _service_id(EXISTING_PARENT, "wfs")
    assert copy[2:] == ({"type_name": "ave:Flurstueck"}, None, None, "ok", "updated")
    (query,) = {
        q for q, _ in records.statements if "INSERT INTO customer.connection_layer" in q
    }
    assert "'off'" in query
    for column in ("failure_count", "review", "waive_check", "next_refresh_at"):
        assert column not in query
    assert records.stamps() == [(uuid.UUID(id_map[COPY]),)]


async def test_import_without_a_readable_ogc_entry_makes_single_kind_ones(
    tmp_path: Path,
) -> None:
    """A tools job may not write an OGC service entry (only the server
    writes offers), so without a readable one each service becomes a
    connection of its own kind, as phase 1 stores them, and no statement
    carries an entry or offers."""
    records = _OgcRecords()
    id_map = await _insert_records(
        tmp_path,
        _ogc_files(
            _ogc_entry(
                config={"offers": OFFERS},
                children=[
                    _wms_service(config={"offers": OFFERS}),
                    _wfs_service(),
                ],
            )
        ),
        records,
    )

    assert records.child_calls() == []
    created = {args[2]: args for args in records.inserts("connection")}
    assert set(created) == {"wms", "wfs"}
    for args in created.values():
        assert args[1] == "Geoserver"
        assert args[5:8] == ("browser", "none", "unknown")
        assert "offers" not in args[4]
    assert created["wms"][3] == WMS_ADDRESS
    assert created["wfs"][3:5] == (WFS_ADDRESS, {"protocol": "wfs"})
    for query, args in records.statements:
        if "INSERT" in query or "UPDATE" in query:
            assert "ogc" not in args
            assert not any(isinstance(a, dict) and "offers" in a for a in args)
    links = {link[0]: link for link in records.inserts("connection_layer")}
    assert links[uuid.UUID(id_map[LAYER])][1] == created["wms"][0]
    assert links[uuid.UUID(id_map[COPY])][1] == created["wfs"][0]
    assert links[uuid.UUID(id_map[COPY])][6] == "updated"
    assert records.stamps() == [(uuid.UUID(id_map[COPY]),)]


async def test_a_refused_service_leaves_its_layer_unlinked(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """`connection_child` refuses an address on another server: the
    savepoint keeps the import going, that layer is imported unlinked and
    logged by its id, the other one is linked."""
    caplog.set_level("WARNING", logger="goatlib.tools.project_connections")
    records = _OgcRecords(
        parents=[{"id": uuid.UUID(EXISTING_PARENT), "url": OGC_ADDRESS}],
        refuse=frozenset({"wms"}),
    )
    id_map = await _insert_records(tmp_path, _ogc_files(), records)

    (link,) = records.inserts("connection_layer")
    assert link[0] == uuid.UUID(id_map[COPY])
    assert LAYER in caplog.text
    assert "not on the server" not in caplog.text


async def test_single_kind_lookup_never_matches_a_service(tmp_path: Path) -> None:
    """A service row has the service's kind and address but no sign-in kind
    of its own: a single kind connection of the archive is matched only
    against entries."""
    records = _OgcRecords()
    await _insert_records(
        tmp_path,
        _files(
            _layer().model_dump(),
            {
                "connections": [_exported_connection()],
                "connection_layers": [_exported_link()],
            },
        ),
        records,
    )
    lookup = next(q for q, _ in records.statements if "FROM customer.connection c" in q)
    assert "parent_id IS NULL" in lookup


async def test_archive_without_services_imports_a_wfs_copy_off_and_updated(
    tmp_path: Path,
) -> None:
    """A 1.2 archive (no `children`) with a single kind WFS connection: as
    before, plus the copy starts Off and Updated with its last good read."""
    records = _OgcRecords()
    wfs = _exported_connection(kind="wfs", url=WFS_ADDRESS)
    id_map = await _insert_records(
        tmp_path,
        _files(
            _copy_layer(),
            {
                "connections": [wfs],
                "connection_layers": [
                    {
                        "layer_id": COPY,
                        "connection_id": CONNECTION,
                        "resource": {"type_name": "ave:Flurstueck"},
                        "legend_urls": None,
                        "styles": None,
                        "state": "source_missing",
                    }
                ],
            },
        ),
        records,
    )
    ((connection_args),) = records.inserts("connection")
    assert connection_args[2:4] == ("wfs", WFS_ADDRESS)
    (link,) = records.inserts("connection_layer")
    assert link == (
        uuid.UUID(id_map[COPY]),
        connection_args[0],
        {"type_name": "ave:Flurstueck"},
        None,
        None,
        "ok",
        "updated",
    )
    assert records.stamps() == [(uuid.UUID(id_map[COPY]),)]


async def test_service_under_a_reused_entry_takes_the_entrys_offer_address(
    tmp_path: Path,
) -> None:
    """A service's address is the one its entry's server-written offers
    give for its kind (spec 7.2); the archive's only where the entry offers
    no such kind."""
    offered_wfs = "https://geo.example.org/geoserver/ows?service=WFS"

    class _Offering(_OgcRecords):
        async def _fetchval(self, query: str, *args: object) -> object:
            if "SELECT config FROM customer.connection" in query:
                self.statements.append((query, args))
                return {"offers": [{"kind": "wfs", "url": offered_wfs}, "junk"]}
            return await super()._fetchval(query, *args)

    records = _Offering(
        parents=[{"id": uuid.UUID(EXISTING_PARENT), "url": OGC_ADDRESS}]
    )
    await _insert_records(tmp_path, _ogc_files(), records)
    assert records.child_calls() == [
        (uuid.UUID(EXISTING_PARENT), "wms", WMS_ADDRESS, None),
        (uuid.UUID(EXISTING_PARENT), "wfs", offered_wfs, "wfs"),
    ]
