"""Project export tool — produces a self-contained ZIP archive.

Gathers project metadata directly from PostgreSQL, reads layer data from
DuckLake, fetches S3 assets, and assembles the ZIP.

Usage (Windmill entry point):
    result = main(ProjectExportParams(...))
    # result = {"s3_key": "exports/user_id/...", "presigned_url": "https://..."}
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Self

import asyncpg
import duckdb
from pydantic import BaseModel, Field

from goatlib.tools.base import SimpleToolRunner
from goatlib.tools.core_api import CoreAddressInput, CoreSession
from goatlib.tools.project_schemas import (
    EXTERNAL_DATA_TYPES,
    FORMAT_VERSION,
    ExportConnectionIndex,
    ExportManifest,
)
from goatlib.tools.schemas import ToolInputBase
from goatlib.utils.layer import (
    quoted_relation,
)
from goatlib.utils.layer_address import layer_shown
from goatlib.utils.workflow_layers import drop_layer_refs, workflow_layer_refs

logger = logging.getLogger(__name__)


class ProjectExportParams(ToolInputBase, CoreAddressInput):
    """Parameters for project export tool."""

    source_instance: str | None = Field(None, description="Source GOAT instance URL")


class ProjectExportOutput(BaseModel):
    """Output of project export."""

    s3_key: str
    presigned_url: str
    download_url: str = ""  # Alias for presigned_url, used by jobs panel
    file_name: str = ""  # Filename for download
    file_size: int = 0
    wm_labels: list[str] = Field(default_factory=list)


def connection_index(metadata: dict[str, Any], kept: set[str]) -> dict[str, Any]:
    """`connections.json`: the links of the exported layers and the
    connections they draw from, each with the exported fields only (so no
    sign-in or stored description, whatever the gathered rows held, and no
    schedule, run or review of a link). An OGC service entry keeps the
    services these links name."""
    links = [
        link
        for link in metadata.get("connection_layers", [])
        if link.get("layer_id") in kept
    ]
    linked = {link.get("connection_id") for link in links}
    connections = []
    for connection in metadata.get("connections", []):
        children = [
            child
            for child in connection.get("children") or []
            if child.get("id") in linked
        ]
        if connection.get("id") in linked or children:
            connections.append({**connection, "children": children})
    index = ExportConnectionIndex.model_validate(
        {"connections": connections, "connection_layers": links}
    )
    return index.model_dump(mode="json")


def archive_files(metadata: dict[str, Any]) -> dict[str, Any]:
    """The archive's JSON files, path -> content, from the gathered metadata.

    Links of layers that are not exported (system layers) are left out.
    `connections.json` is always written, empty or not: an archive without
    it was written before connections.
    """
    layers = [
        {**layer, "is_external": layer.get("data_type") in EXTERNAL_DATA_TYPES}
        for layer in metadata["layers"]
    ]
    kept = {layer["id"] for layer in layers}
    files: dict[str, Any] = {
        "project.json": metadata["project_metadata"],
        "layers/index.json": {"layers": layers},
        "layer_project_links.json": {
            "links": [
                link
                for link in metadata["layer_project_links"]
                if link.get("layer_id") in kept
            ]
        },
        "layer_groups.json": {"groups": metadata["layer_groups"]},
        "connections.json": connection_index(metadata, kept),
    }
    for layer in layers:
        files[f"layers/{layer['id']}/metadata.json"] = layer
    for wf in metadata["workflows"]:
        files[f"workflows/{wf['id']}.json"] = wf
    for rpt in metadata["reports"]:
        files[f"reports/{rpt['id']}.json"] = rpt
    if metadata["assets"]:
        files["assets/index.json"] = {"assets": metadata["assets"]}
    return files


class ProjectExportRunner(SimpleToolRunner):
    """Runner for project export."""

    async def _gather_metadata(
        self: Self,
        project_id: str,
        user_id: str,
    ) -> dict[str, Any]:
        """Gather all project metadata from PostgreSQL via asyncpg."""
        if self.settings is None:
            raise RuntimeError("Settings not initialized")

        schema = self.settings.customer_schema

        conn = await asyncpg.connect(
            **self.settings.postgres_connect_args(),
        )

        try:
            # Set up JSON/JSONB codecs
            await conn.set_type_codec(
                "jsonb",
                encoder=json.dumps,
                decoder=json.loads,
                schema="pg_catalog",
            )
            await conn.set_type_codec(
                "json",
                encoder=json.dumps,
                decoder=json.loads,
                schema="pg_catalog",
            )

            project_uuid = uuid.UUID(project_id)
            user_uuid = uuid.UUID(user_id)

            # 1. Project record
            project_row = await conn.fetchrow(
                f"""
                SELECT id, user_id, name, description, basemap, locale, custom_basemaps,
                       max_extent, builder_config, scene, tags, thumbnail_url
                FROM {schema}.project
                WHERE id = $1
                """,
                project_uuid,
            )
            if project_row is None:
                raise ValueError(f"Project {project_id} not found")

            project_metadata: dict[str, Any] = {
                "id": str(project_row["id"]),
                "name": project_row["name"],
                "description": project_row["description"],
                "basemap": project_row["basemap"],
                "locale": project_row["locale"],
                "custom_basemaps": project_row["custom_basemaps"],
                "max_extent": project_row["max_extent"],
                "builder_config": project_row["builder_config"],
                "scene": project_row["scene"],
                "tags": project_row["tags"],
            }

            # 2. Thumbnail S3 key. A URL or a root-relative path (the artwork
            # the web app ships) is not in the bucket.
            thumbnail_s3_key: str | None = None
            thumb_url = project_row["thumbnail_url"]
            if thumb_url and not thumb_url.startswith(("http", "/")):
                thumbnail_s3_key = thumb_url

            # 3. UserProjectLink — initial_view_state. The exporter's own row
            # when they have one; otherwise the owner's, which is the view the
            # project actually opens to. Someone exporting a shared project they
            # never opened has no row at all, and the key is left out so the
            # importer applies its default rather than inserting NULL.
            owner_uuid: uuid.UUID | None = project_row["user_id"]
            view_candidates = [
                uid for uid in dict.fromkeys((user_uuid, owner_uuid)) if uid
            ]
            view_rows = await conn.fetch(
                f"""
                SELECT user_id, initial_view_state
                FROM {schema}.user_project
                WHERE project_id = $1 AND user_id = ANY($2::uuid[])
                """,
                project_uuid,
                view_candidates,
            )
            view_by_user = {
                row["user_id"]: row["initial_view_state"] for row in view_rows
            }
            initial_view_state = view_by_user.get(user_uuid) or view_by_user.get(
                owner_uuid
            )
            if initial_view_state:
                project_metadata["initial_view_state"] = initial_view_state

            # 4. LayerProjectLinks + Layer records
            lp_rows = await conn.fetch(
                f"""
                SELECT lp.id, lp.layer_id, lp.project_id, lp.layer_project_group_id,
                       lp."order", lp.name, lp.other_properties, lp.query, lp.charts,
                       lp.visible, lp.position, lp.time_value, lp.legend_expanded,
                       COALESCE((
                           SELECT jsonb_agg(jsonb_build_object(
                               'name', s.name, 'position', s.position,
                               'document', s.document,
                               'active', s.id = lp.active_style_id
                           ) ORDER BY s.position)
                           FROM {schema}.layer_style s
                           WHERE s.layer_project_id = lp.id
                       ), '[]'::jsonb) AS styles
                FROM {schema}.layer_project lp
                WHERE lp.project_id = $1
                """,
                project_uuid,
            )

            # 4a. Workflows, read before the layers: the datasets they name
            # besides the project's layers travel with the project too
            wf_rows = await conn.fetch(
                f"""
                SELECT id, name, description, is_default, config, thumbnail_url
                FROM {schema}.workflow
                WHERE project_id = $1
                """,
                project_uuid,
            )
            workflows: list[dict[str, Any]] = [
                {
                    "id": str(row["id"]),
                    "name": row["name"],
                    "description": row["description"],
                    "is_default": row["is_default"],
                    "config": row["config"],
                    "thumbnail_url": row["thumbnail_url"],
                }
                for row in wf_rows
            ]

            # A workflow can name datasets that are not the project's layers
            # (picked from someone's own datasets). Those the exporter may read
            # are packed like the project's layers; catalog layers and public
            # datasets keep their id, as everyone may read them; any other is
            # removed from the archive, so no copy names someone else's data,
            # and its node asks for a dataset after the import.
            project_layer_ids = {str(row["layer_id"]) for row in lp_rows}
            named = (
                set().union(*(workflow_layer_refs(wf["config"]) for wf in workflows))
                - project_layer_ids
            )
            workflow_only_ids: list[uuid.UUID] = []
            if named:
                access_rows = await conn.fetch(
                    f"""
                    SELECT CAST(l AS text) AS id,
                           {schema}.layer_is_catalog(l)
                           OR EXISTS (
                               SELECT 1 FROM {schema}.layer x
                               WHERE x.id = l AND x.public_read
                           ) AS everyone_reads,
                           COALESCE({schema}.can('layer', l, $2, 'read'), FALSE)
                               AS readable
                    FROM unnest($1::uuid[]) AS l
                    """,
                    [uuid.UUID(layer_id) for layer_id in named],
                    user_uuid,
                )
                kept = {r["id"] for r in access_rows if r["everyone_reads"]}
                packed = {
                    r["id"]
                    for r in access_rows
                    if r["readable"] and not r["everyone_reads"]
                }
                unreadable = named - kept - packed
                if unreadable:
                    workflows = [
                        {**wf, "config": drop_layer_refs(wf["config"], unreadable)}
                        for wf in workflows
                    ]
                workflow_only_ids = [uuid.UUID(layer_id) for layer_id in packed]

            layer_ids: list[uuid.UUID] = [
                *(row["layer_id"] for row in lp_rows),
                *workflow_only_ids,
            ]

            # Fetch layers in batch. A remote raster file's address (`url`)
            # and a WFS copy's source address (`other_properties.url`, also in
            # its project links) may carry an access key: the archive holds
            # them whole only for an exporter who may edit that layer (core's
            # write rule, asked for those two kinds only); anyone else gets
            # them without query string, fragment and credentials
            # (`layer_shown`).
            layers_by_id: dict[str, dict[str, Any]] = {}
            #: Per layer, whether its addresses are shown whole: catalog, can edit.
            address_rule: dict[str, tuple[bool, bool]] = {}
            layer_rows: list[Any] = []
            if layer_ids:
                layer_rows = await conn.fetch(
                    f"""
                    SELECT l.id, l.name, l.description, l.type, l.url,
                           l.data_type, l.feature_layer_type,
                           l.feature_layer_geometry_type, l.tool_type, l.job_id,
                           l.other_properties, l.size,
                           l.thumbnail_url, l.tags, l.public_read,
                           l.user_id, l.folder_id, l.field_config,
                           l.catalog_external_uid IS NOT NULL AS is_catalog,
                           CASE WHEN l.data_type::text IN ('cog', 'wfs')
                                THEN {schema}.layer_write_allowed(l.id, $2)
                           END AS can_edit,
                           (SELECT d.document FROM {schema}.layer_style d
                            WHERE d.layer_id = l.id) AS style
                    FROM {schema}.layer l
                    WHERE l.id = ANY($1)
                    """,
                    layer_ids,
                    user_uuid,
                )
                for row in layer_rows:
                    lid = str(row["id"])
                    address_rule[lid] = (bool(row["is_catalog"]), bool(row["can_edit"]))
                    layers_by_id[lid] = {
                        "id": lid,
                        "name": row["name"],
                        "description": row["description"],
                        "type": row["type"],
                        "url": row["url"],
                        "data_type": row["data_type"],
                        "feature_layer_type": row["feature_layer_type"],
                        "feature_layer_geometry_type": row[
                            "feature_layer_geometry_type"
                        ],
                        "tool_type": row["tool_type"],
                        "job_id": str(row["job_id"]) if row["job_id"] else None,
                        "style": row["style"],
                        "other_properties": row["other_properties"],
                        "size": row["size"],
                        "thumbnail_url": row["thumbnail_url"],
                        "tags": list(row["tags"]) if row["tags"] else None,
                        "public_read": row["public_read"],
                        "user_id": str(row["user_id"]) if row["user_id"] else None,
                        "folder_id": (
                            str(row["folder_id"]) if row["folder_id"] else None
                        ),
                        # Per-column metadata: formula/computed kinds and
                        # display config. Without it, imported layers keep
                        # the values but lose the definitions.
                        "field_config": row["field_config"] or {},
                    }
                    catalog, can_edit = address_rule[lid]
                    layers_by_id[lid] = dict(
                        layer_shown(
                            layers_by_id[lid], catalog=catalog, can_edit=can_edit
                        )
                    )

            # Exclude system layers (e.g. street_network) from export
            excluded_layer_ids: set[str] = set()
            for lid, layer_data in list(layers_by_id.items()):
                if layer_data.get("feature_layer_type") == "street_network":
                    excluded_layer_ids.add(lid)
                    del layers_by_id[lid]
                    logger.info(
                        "Excluding system layer from export: %s", layer_data.get("name")
                    )

            # 4b. What the exported layers show of saved connections
            connection_layers, connections = await self._connection_metadata(
                conn, schema, [uuid.UUID(lid) for lid in layers_by_id], user_uuid
            )

            # Serialise layer_project_links as a list — multiple links may
            # reference the same layer_id (same dataset rendered with
            # different style/query), so a dict keyed by layer_id would
            # silently collapse them.
            layer_project_links_list: list[dict[str, Any]] = []
            for lp in lp_rows:
                if str(lp["layer_id"]) in excluded_layer_ids:
                    continue
                link_other = lp["other_properties"]
                layer = layers_by_id.get(str(lp["layer_id"]))
                if layer is not None:
                    catalog, can_edit = address_rule[layer["id"]]
                    link_other = layer_shown(
                        {
                            "data_type": layer["data_type"],
                            "other_properties": link_other,
                        },
                        catalog=catalog,
                        can_edit=can_edit,
                    )["other_properties"]
                layer_project_links_list.append(
                    {
                        "id": lp["id"],
                        "layer_id": str(lp["layer_id"]),
                        "project_id": str(lp["project_id"]),
                        "layer_project_group_id": lp["layer_project_group_id"],
                        "order": lp["order"],
                        "name": lp["name"],
                        "other_properties": link_other,
                        "query": lp["query"],
                        "charts": lp["charts"],
                        "styles": lp["styles"],
                        "visible": lp["visible"],
                        "position": lp["position"],
                        "time_value": lp["time_value"],
                        "legend_expanded": lp["legend_expanded"],
                    }
                )

            # 5. LayerProjectGroups
            group_rows = await conn.fetch(
                f"""
                SELECT id, name, "order", visible, expanded, project_id, parent_id
                FROM {schema}.layer_project_group
                WHERE project_id = $1
                """,
                project_uuid,
            )
            layer_groups: list[dict[str, Any]] = [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "order": row["order"],
                    "visible": row["visible"],
                    "expanded": row["expanded"],
                    "project_id": str(row["project_id"]),
                    "parent_id": row["parent_id"],
                }
                for row in group_rows
            ]

            # 7. ReportLayouts
            rpt_rows = await conn.fetch(
                f"""
                SELECT id, name, description, is_default, is_predefined,
                       config, thumbnail_url
                FROM {schema}.report_layout
                WHERE project_id = $1
                """,
                project_uuid,
            )
            reports: list[dict[str, Any]] = [
                {
                    "id": str(row["id"]),
                    "name": row["name"],
                    "description": row["description"],
                    "is_default": row["is_default"],
                    "is_predefined": row["is_predefined"],
                    "config": row["config"],
                    "thumbnail_url": row["thumbnail_url"],
                }
                for row in rpt_rows
            ]

            # 8. UploadedAssets: icons the styles name (`asset:<id>`), and
            # objects other properties name by their S3 key (`_named_uploads`).
            # Icons and images are owned by whoever uploaded them: the exporter,
            # the project owner, or the owner of a layer in the project. All of
            # those are candidates; the reference scan below decides.
            asset_owner_ids = [
                uid
                for uid in dict.fromkeys(
                    (user_uuid, owner_uuid, *(row["user_id"] for row in layer_rows))
                )
                if uid
            ]
            asset_rows = await conn.fetch(
                f"""
                SELECT id, s3_key, file_name, display_name, category,
                       mime_type, file_size, asset_type, content_hash
                FROM {schema}.uploaded_asset
                WHERE user_id = ANY($1::uuid[])
                """,
                asset_owner_ids,
            )

            combined_str = json.dumps(
                [
                    *(
                        (layer.get("style"), layer.get("other_properties"))
                        for layer in layers_by_id.values()
                    ),
                    *(
                        (lk["styles"], lk["other_properties"])
                        for lk in layer_project_links_list
                    ),
                ],
                default=str,
            )
            matched_assets = self._named_uploads(asset_rows, combined_str)
            asset_s3_keys = [a["s3_key"] for a in matched_assets]

            return {
                "project_metadata": project_metadata,
                "layers": list(layers_by_id.values()),
                "layer_project_links": layer_project_links_list,
                "layer_groups": layer_groups,
                "workflows": workflows,
                "reports": reports,
                "assets": matched_assets,
                "asset_s3_keys": asset_s3_keys,
                "thumbnail_s3_key": thumbnail_s3_key,
                "connections": connections,
                "connection_layers": connection_layers,
            }

        finally:
            await conn.close()

    @staticmethod
    def _named_uploads(asset_rows: Any, names: str) -> list[dict[str, Any]]:
        """The asset index: the uploads `names` (the project's styles and
        properties as JSON) names by id (`asset:<id>`) or by key. Icons and
        images only, as the archive format has no documents: a named document
        stays out with a warning."""
        matched: list[dict[str, Any]] = []
        for asset in asset_rows:
            asset_id = str(asset["id"])
            if f"asset:{asset_id}" not in names and asset["s3_key"] not in names:
                continue
            if asset["asset_type"] not in ("icon", "image"):
                logger.warning(
                    "Uploaded document %s (%s) is not exported.",
                    asset_id,
                    asset["file_name"],
                )
                continue
            matched.append(
                {
                    "id": asset_id,
                    "s3_key": asset["s3_key"],
                    "file_name": asset["file_name"],
                    "display_name": asset["display_name"],
                    "category": asset["category"],
                    "mime_type": asset["mime_type"],
                    "file_size": asset["file_size"],
                    "asset_type": asset["asset_type"],
                    "content_hash": asset["content_hash"],
                    "archive_path": (
                        f"assets/{asset_id}{Path(asset['file_name']).suffix}"
                    ),
                }
            )
        return matched

    @staticmethod
    def _fetch_uploads(
        params: ProjectExportParams, assets: list[dict[str, Any]], archive_dir: Path
    ) -> None:
        """The files of the uploads the project uses, into the archive. They are
        core's: the job fetches each icon and image from core's public file
        route, with no token. Without core's address, or when a download fails,
        a file stays out with a warning; the asset index names them all."""
        if not assets:
            return
        if not params.core_url:
            for asset in assets:
                logger.warning(
                    "Uploaded file %s (%s) is not exported: no address of core.",
                    asset["id"],
                    asset["file_name"],
                )
            return
        core = CoreSession(params.core_url, None)
        try:
            for asset in assets:
                dest = (archive_dir / asset["archive_path"]).resolve()
                if not dest.is_relative_to(archive_dir.resolve()):
                    logger.warning(
                        "Skipping unsafe asset path: %s", asset["archive_path"]
                    )
                    continue
                try:
                    core.download_upload(asset["id"], dest)
                except Exception as e:
                    logger.warning(
                        "Uploaded file %s (%s) is not exported: %s",
                        asset["id"],
                        asset["file_name"],
                        e,
                    )
        finally:
            core.close()

    @staticmethod
    async def _connection_metadata(
        conn: Any, schema: str, layer_ids: list[uuid.UUID], user_id: uuid.UUID
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The `connection_layer` rows of the exported layers and the
        connections they draw from (connections spec section 12; OGC service
        entries, connectors spec 14.1).

        A link of a service of an OGC service entry names the service; the
        entry travels as one connection with the services the links name
        nested (kind, address, protocol), never as entries of their own.

        Only a live entry the exporter can read travels: a connection is
        content with its own access, and its address, settings and the
        layers' resources are hidden from those who only read the layers. A
        service resolves both through its entry (its own `deleted_at` and
        grants are not read). A layer whose connection does not travel
        (trashed, purged, or not readable) is exported without its link.
        Connections are read by named columns: never the sign-in
        (`secret_encrypted`, `secret_hint`) and never the stored service
        description (`service_description`, `described_at`), which the
        importer's first opening reads again. A link is read by its link
        columns: no schedule, run or review crosses an archive.
        """
        if not layer_ids:
            return [], []
        link_rows = await conn.fetch(
            f"""
            SELECT cl.layer_id, cl.connection_id, cl.resource, cl.legend_urls,
                   cl.styles, cl.state
            FROM {schema}.connection_layer cl
            WHERE cl.layer_id = ANY($1::uuid[]) AND cl.connection_id IS NOT NULL
            ORDER BY cl.layer_id
            """,
            layer_ids,
        )
        wanted = sorted({row["connection_id"] for row in link_rows})
        if not wanted:
            return [], []
        connection_rows = await conn.fetch(
            f"""
            SELECT c.id, c.parent_id, c.kind, c.url, c.config,
                   e.kind AS entry_kind, e.url AS entry_url,
                   e.config AS entry_config, e.name, e.delivery, e.auth_kind
            FROM {schema}.connection c
            JOIN {schema}.connection e ON e.id = COALESCE(c.parent_id, c.id)
            WHERE c.id = ANY($1::uuid[]) AND e.deleted_at IS NULL
              AND COALESCE({schema}.can('connection', e.id, $2, 'read'), FALSE)
            ORDER BY c.id
            """,
            wanted,
            user_id,
        )

        def config_of(value: Any) -> dict[str, Any]:
            return value if isinstance(value, dict) else {}

        entries: dict[uuid.UUID, dict[str, Any]] = {}
        for row in connection_rows:
            entry_id = row["parent_id"] or row["id"]
            entry = entries.setdefault(
                entry_id,
                {
                    "id": str(entry_id),
                    "kind": row["entry_kind"],
                    "name": row["name"],
                    "url": row["entry_url"],
                    "config": config_of(row["entry_config"]),
                    "delivery": row["delivery"],
                    "auth_kind": row["auth_kind"],
                    "children": [],
                },
            )
            if row["parent_id"] is not None:
                entry["children"].append(
                    {
                        "id": str(row["id"]),
                        "kind": row["kind"],
                        "url": row["url"],
                        "config": config_of(row["config"]),
                    }
                )
        connections = []
        for entry_id in sorted(entries):
            entry = entries[entry_id]
            entry["children"].sort(key=lambda child: child["id"])
            connections.append(entry)
        carried = {row["id"] for row in connection_rows}
        links: list[dict[str, Any]] = []
        for row in link_rows:
            # Free JSONB a backfill also writes: what does not have the
            # exported shape is left out rather than failing the export.
            if row["connection_id"] not in carried or not isinstance(
                row["resource"], dict
            ):
                continue
            legend_urls, styles = row["legend_urls"], row["styles"]
            links.append(
                {
                    "layer_id": str(row["layer_id"]),
                    "connection_id": str(row["connection_id"]),
                    "resource": row["resource"],
                    "legend_urls": (
                        [url for url in legend_urls if isinstance(url, str)]
                        if legend_urls is not None
                        else None
                    ),
                    "styles": (
                        [style for style in styles if isinstance(style, dict)]
                        if isinstance(styles, list)
                        else None
                    ),
                    "state": row["state"],
                }
            )
        return links, connections

    def _compute_sha256(self: Self, file_path: Path) -> str:
        """Compute SHA-256 hash of a file."""
        h = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return f"sha256:{h.hexdigest()}"

    def _write_json(self: Self, data: Any, path: Path) -> None:
        """Write JSON data to a file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(data, f, indent=2, default=str)

    def _export_layer_data(
        self: Self,
        layer_id: str,
        owner_id: str,
        output_path: Path,
    ) -> int:
        """Export a single layer's data from DuckLake to GeoParquet.

        Returns row count.
        """
        from goatlib.io.parquet import write_optimized_parquet

        table_path = self.resolve_layer_table_path(layer_id)

        # Check table exists. DESCRIBE probes only this table;
        # information_schema.tables would lazily load every table in the
        # catalog to answer.
        try:
            self.duckdb_con.execute(f"DESCRIBE {quoted_relation(table_path)}")
        except duckdb.CatalogException:
            logger.warning("DuckLake table not found: %s", table_path)
            return 0

        # Check if table has geometry
        columns = self.duckdb_con.execute(
            f"DESCRIBE SELECT * FROM {table_path}"
        ).fetchall()
        has_geometry = any(col[1].upper() == "GEOMETRY" for col in columns)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        geometry_col = "geometry" if has_geometry else "__no_geometry__"

        row_count = write_optimized_parquet(
            con=self.duckdb_con,
            source=table_path,
            output_path=str(output_path),
            geometry_column=geometry_col,
        )

        logger.info(
            "Exported layer %s: %d rows to %s", layer_id, row_count, output_path
        )
        return row_count

    def _fetch_s3_asset(self: Self, s3_key: str, output_path: Path) -> bool:
        """Download an S3 object to a local file. Returns True on success."""
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            self.s3_client.download_file(
                Bucket=self.settings.s3_bucket_name,
                Key=s3_key,
                Filename=str(output_path),
            )
            return True
        except Exception as e:
            logger.warning("Failed to fetch S3 asset %s: %s", s3_key, e)
            return False

    def run(self: Self, params: ProjectExportParams) -> dict:
        """Execute the project export."""
        if self.settings is None:
            raise RuntimeError("Settings not initialized. Call init_from_env() first.")

        if not params.project_id:
            raise ValueError("project_id is required for project export")

        wm_labels: list[str] = []
        if params.triggered_by_email:
            wm_labels.append(params.triggered_by_email)

        # 1. Gather metadata from PostgreSQL
        metadata = asyncio.run(self._gather_metadata(params.project_id, params.user_id))

        project_metadata: dict[str, Any] = metadata["project_metadata"]
        workflows: list[dict[str, Any]] = metadata["workflows"]
        reports: list[dict[str, Any]] = metadata["reports"]
        assets: list[dict[str, Any]] = metadata["assets"]
        thumbnail_s3_key: str | None = metadata["thumbnail_s3_key"]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            archive_dir = tmp_dir / "archive"
            archive_dir.mkdir()

            checksums: dict[str, str] = {}

            # 2. The JSON files: project, layers, links, groups, workflows,
            # reports, the asset index
            files = archive_files(metadata)
            for name, content in files.items():
                self._write_json(content, archive_dir / name)
            layers = files["layers/index.json"]["layers"]

            # 3. Layer data (internal layers only)
            layers_dir = archive_dir / "layers"
            internal_count = 0
            external_count = 0
            for layer in layers:
                if layer["is_external"]:
                    external_count += 1
                    continue
                layer_id = layer["id"]
                # `or`, not a dict default: the key is always present now,
                # and it is None for an unowned catalog layer.
                owner_id = layer.get("user_id") or params.user_id
                data_path = layers_dir / layer_id / "data.parquet"
                row_count = self._export_layer_data(
                    layer_id=layer_id,
                    owner_id=owner_id,
                    output_path=data_path,
                )
                if row_count > 0:
                    checksums[f"layers/{layer_id}/data.parquet"] = self._compute_sha256(
                        data_path
                    )
                internal_count += 1

            # 4. Fetch S3 assets
            assets_dir = archive_dir / "assets"
            if thumbnail_s3_key:
                self._fetch_s3_asset(
                    thumbnail_s3_key,
                    assets_dir / "thumbnail.png",
                )
            # Uploaded icons and images through core's asset route, as the user
            self._fetch_uploads(params, assets, archive_dir)

            # 5. Compute checksums for JSON files
            for json_file in archive_dir.rglob("*.json"):
                rel = json_file.relative_to(archive_dir)
                checksums[str(rel)] = self._compute_sha256(json_file)

            # 6. Write manifest.json
            project_name = project_metadata.get("name", "project")
            manifest = ExportManifest(
                format_version=FORMAT_VERSION,
                exported_at=datetime.now(timezone.utc),
                source_instance=params.source_instance,
                project_name=project_name,
                checksums=checksums,
                layer_count=len(layers),
                internal_layer_count=internal_count,
                external_layer_count=external_count,
                workflow_count=len(workflows),
                report_count=len(reports),
            )
            manifest_path = archive_dir / "manifest.json"
            self._write_json(manifest.model_dump(mode="json"), manifest_path)

            # 7. Assemble ZIP
            safe_name = "".join(
                c if c.isalnum() or c in "-_" else "_" for c in project_name
            )
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            zip_name = f"project-export-{safe_name}-{timestamp}.zip"
            zip_path = tmp_dir / zip_name

            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for file_path in sorted(archive_dir.rglob("*")):
                    if file_path.is_file():
                        arcname = str(file_path.relative_to(archive_dir))
                        zf.write(file_path, arcname)

            file_size = zip_path.stat().st_size
            logger.info("ZIP assembled: %s (%d bytes)", zip_name, file_size)

            # 8. Upload ZIP to S3
            s3_key = f"exports/{params.user_id}/{zip_name}"
            with open(zip_path, "rb") as f:
                self.s3_client.put_object(
                    Bucket=self.settings.s3_bucket_name,
                    Key=s3_key,
                    Body=f,
                    ContentType="application/zip",
                )

            # 9. Generate presigned URL
            presigned_url = self.s3_public_client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.settings.s3_bucket_name,
                    "Key": s3_key,
                },
                ExpiresIn=86400,  # 24 hours
            )

            output = ProjectExportOutput(
                s3_key=s3_key,
                presigned_url=presigned_url,
                download_url=presigned_url,
                file_name=zip_name,
                file_size=file_size,
                wm_labels=wm_labels,
            )
            return output.model_dump()


def main(params: ProjectExportParams) -> dict:
    """Windmill entry point for project export."""
    runner = ProjectExportRunner()
    runner.init_from_env()
    try:
        return runner.run(params)
    finally:
        runner.cleanup()
