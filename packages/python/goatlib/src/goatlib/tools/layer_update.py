"""LayerUpdate Tool - Update layer data while preserving metadata and IDs.

This tool handles updating layer data without changing the layer ID:
1. Imports new data from S3 (file upload) or refreshes from WFS (a layer without a
   `connection_layer` row, from the address its `other_properties` keep, without a
   sign-in; a copy from a saved connection is refreshed only through its refresh
   route, which starts a run of this tool with `run_id`)
2. Replaces DuckLake table data (DROP + CREATE)
3. Updates PostgreSQL metadata (extent, size, feature_count, etc.)
4. Preserves: layer ID, folder, name, description, tags, style, project links

A refresh run (`run_id`, a kept-updated copy) reads the copy's connection with its
sign-in and validates the read before it replaces anything
(`goatlib.connections.refresh_job`): an unchanged, held or failed run leaves the
DuckLake table as it was, and the run's outcome is written with
`refresh_store.finish_run` and reported in the output.

Usage:
    from goatlib.tools.layer_update import LayerUpdateParams, main

    # Update from new file upload
    result = main(LayerUpdateParams(
        user_id="...",
        layer_id="...",
        s3_key="uploads/new_data.gpkg",
    ))

    # Refresh WFS layer (a layer without a connection_layer row)
    result = main(LayerUpdateParams(
        user_id="...",
        layer_id="...",
        refresh_wfs=True,
    ))

    # A refresh run of a kept-updated copy (started by processes)
    result = main(LayerUpdateParams(user_id="<owner>", layer_id="...", run_id="..."))
"""

import asyncio
import dataclasses
import logging
import os
import shutil
import tempfile
import time
import traceback
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from pydantic import ConfigDict, Field, model_validator

from goatlib.analysis.schemas.ui import (
    SECTION_INPUT,
    ui_field,
    ui_sections,
)
from goatlib.io.converter import IOConverter
from goatlib.io.formats import refuse_unsupported_format
from goatlib.models.io import DatasetMetadata
from goatlib.tools.base import SimpleToolRunner
from goatlib.tools.db import _decode_jsonb
from goatlib.tools.layer_replace import LayerReplaceMixin
from goatlib.tools.schemas import ToolInputBase
from goatlib.utils.credentials import redact_url
from goatlib.utils.layer_address import text_without_keys

if TYPE_CHECKING:
    from goatlib.connections.refresh import RunResult
    from goatlib.connections.source import ConnectionSource

logger = logging.getLogger(__name__)

#: The error of `refresh_wfs` on a layer with a `connection_layer` row.
REFRESH_ROUTE_ERROR = "Refresh it with POST /layers/{id}/refresh"
#: A refresh run's message when the copy's connection is in the trash or gone.
SOURCE_GONE_MESSAGE = "Not refreshed: the connection is in the trash or deleted."
#: A refresh run's message when the layer has no `connection_layer` row any more.
UNLINKED_MESSAGE = "Not refreshed: the layer is no longer a kept-updated copy."
#: A refresh run's message when its layer went to the trash during the read.
LAYER_GONE_MESSAGE = "Not refreshed: the layer was deleted during the refresh."


class LayerUpdateParams(ToolInputBase):
    """Parameters for LayerUpdate tool."""

    model_config = ConfigDict(json_schema_extra=ui_sections(SECTION_INPUT))

    layer_id: str = Field(
        ...,
        description="ID of the layer to update",
        json_schema_extra=ui_field(
            section="input",
            field_order=1,
            widget="layer-selector",
        ),
    )
    s3_key: str | None = Field(
        None,
        description="S3 object key for new data file (for file-based layers)",
        json_schema_extra=ui_field(
            section="input",
            field_order=2,
            mutually_exclusive_group="update_source",
        ),
    )
    refresh_wfs: bool = Field(
        False,
        description=(
            "Refresh data from WFS source (for WFS layers without a link to a "
            "saved connection)"
        ),
        json_schema_extra=ui_field(
            section="input",
            field_order=3,
            mutually_exclusive_group="update_source",
        ),
    )
    run_id: str | None = Field(
        None,
        description=(
            "The refresh run of a kept-updated copy this job reads and finishes "
            "(set by processes)"
        ),
        json_schema_extra=ui_field(section="input", field_order=4, hidden=True),
    )

    @model_validator(mode="after")
    def validate_update_source(self: Self) -> Self:
        """Ensure exactly one update source is specified."""
        given = [
            name
            for name, value in (
                ("s3_key", self.s3_key),
                ("run_id", self.run_id),
                ("refresh_wfs", self.refresh_wfs),
            )
            if value
        ]
        if not given:
            raise ValueError("Either s3_key, run_id or refresh_wfs must be specified")
        if len(given) > 1:
            raise ValueError(f"Cannot specify both {given[0]} and {given[1]}")
        return self


class LayerUpdateOutput(ToolInputBase):
    """Output schema for LayerUpdate tool."""

    layer_id: str
    updated: bool = False
    feature_count: int | None = None
    size: int | None = None
    geometry_type: str | None = None
    error: str | None = None
    #: A refresh run's outcome, reason and id (None for other updates);
    #: compute_rollup does not charge an unchanged or skipped run.
    outcome: str | None = None
    reason: str | None = None
    run_id: str | None = None


class LayerUpdateRunner(LayerReplaceMixin, SimpleToolRunner):
    """Runner for LayerUpdate tool.

    Extends SimpleToolRunner for shared infrastructure (DuckDB, settings, logging).
    Reuses import logic from layer_import for S3 and WFS data loading.
    Reuses in-place replacement helpers from LayerReplaceMixin.
    """

    def __init__(self: Self) -> None:
        """Initialize runner."""
        super().__init__()
        self._converter: IOConverter | None = None

    @property
    def converter(self: Self) -> IOConverter:
        """Lazy-load IOConverter."""
        if self._converter is None:
            self._converter = IOConverter()
        return self._converter

    def _get_s3_client(self: Self) -> Any:
        """Get or create S3 client."""
        if self.settings is None:
            raise RuntimeError("Settings not initialized")
        return self.settings.get_s3_client()

    def _import_from_s3(
        self: Self, s3_key: str, temp_dir: Path, output_path: Path
    ) -> DatasetMetadata:
        """Import file from S3 and convert to GeoParquet.

        Args:
            s3_key: S3 object key
            temp_dir: Temporary directory for downloaded file
            output_path: Path for output parquet file

        Returns:
            Dataset metadata from conversion
        """
        if self.settings is None:
            raise RuntimeError("Settings not initialized")
        refuse_unsupported_format(s3_key)

        logger.info(
            "S3 Settings: provider=%s, endpoint=%s, bucket=%s, region=%s",
            self.settings.s3_provider,
            self.settings.s3_endpoint_url,
            self.settings.s3_bucket_name,
            self.settings.s3_region_name,
        )
        logger.info("S3 Key: %s", s3_key)

        # Download file directly using boto3
        client = self._get_s3_client()
        filename = Path(s3_key).name
        local_file = temp_dir / filename

        logger.info(
            "Downloading s3://%s/%s to %s",
            self.settings.s3_bucket_name,
            s3_key,
            local_file,
        )
        self.download_uploaded_object(s3_key, local_file, client=client)

        # Convert to GeoParquet using IOConverter
        metadata = self.converter.to_parquet(
            src_path=str(local_file),
            out_path=str(output_path),
            target_crs="EPSG:4326",
        )

        logger.info(
            "S3 import complete: %d features, format=%s",
            metadata.feature_count or 0,
            metadata.format,
        )
        return metadata

    def _import_from_wfs(
        self: Self,
        wfs_url: str,
        layer_name: str | None,
        temp_dir: Path,
        output_path: Path,
    ) -> DatasetMetadata:
        """Copy a feature type again from an address, without a sign-in.

        Args:
            wfs_url: WFS service URL
            layer_name: Feature type to copy (None = the service's first)
            temp_dir: Temporary directory for intermediate files
            output_path: Path for output parquet file

        Returns:
            Dataset metadata of the copy
        """
        from goatlib.connections import source as wfs_source

        if self.settings is None:
            raise RuntimeError("Settings not initialized")
        source = wfs_source.source_from_address(wfs_url, self.settings)
        logger.info(
            "Importing from WFS: %s (layer=%s)",
            redact_url(source.address, source.secrets),
            layer_name,
        )
        return self._copy(source, layer_name, temp_dir, output_path)

    def _copy(
        self: Self,
        source: "ConnectionSource",
        type_name: str | None,
        temp_dir: Path,
        output_path: Path,
    ) -> DatasetMetadata:
        """Run the copy pipeline and put its parquet at `output_path`."""
        from goatlib.connections import source as wfs_source

        copied = asyncio.get_event_loop().run_until_complete(
            wfs_source.run_wfs_copy(source, type_name, temp_dir)
        )
        shutil.move(str(copied.parquet), str(output_path))
        logger.info(
            "WFS import complete: %d features",
            copied.metadata.feature_count or 0,
        )
        return copied.metadata

    async def _linked(self: Self, layer_id: str) -> bool:
        """Whether the layer has a `connection_layer` row (a copy from a
        saved connection)."""
        if self.settings is None:
            raise RuntimeError("Settings not initialized")
        pool = await self.get_postgres_pool()
        try:
            return bool(
                await pool.fetchval(
                    f"SELECT EXISTS (SELECT 1 FROM "
                    f"{self.settings.customer_schema}.connection_layer "
                    "WHERE layer_id = $1)",
                    uuid.UUID(layer_id),
                )
            )
        finally:
            await pool.close()

    def _refresh_output(
        self: Self,
        params: LayerUpdateParams,
        result: "RunResult",
        *,
        table_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from goatlib.tools.db import normalize_geometry_type

        info = table_info or {}
        return LayerUpdateOutput(
            user_id=params.user_id,
            layer_id=params.layer_id,
            updated=table_info is not None,
            feature_count=info.get("feature_count"),
            size=info.get("size"),
            geometry_type=normalize_geometry_type(info.get("geometry_type")),
            error=result.message if result.outcome == "failed" else None,
            outcome=result.outcome,
            reason=result.reason,
            run_id=params.run_id,
        ).model_dump()

    def _run_refresh(self: Self, params: LayerUpdateParams) -> dict[str, Any]:
        """A refresh run of a kept-updated copy (spec 12.5)."""
        from goatlib.utils.credentials import redact_secrets

        self._refresh_secrets: list[str] = []
        try:
            return asyncio.get_event_loop().run_until_complete(self._refresh(params))
        except Exception as e:
            # The run stays running; recover_stale ends it. The error and its
            # chained traceback may quote the sign-in.
            def clean(text: str) -> str:
                return text_without_keys(redact_secrets(text, self._refresh_secrets))

            error = clean(str(e))
            logger.error(
                "Refresh run %s failed: %s\n%s",
                params.run_id,
                error,
                clean(traceback.format_exc()),
            )
            return LayerUpdateOutput(
                user_id=params.user_id,
                layer_id=params.layer_id,
                updated=False,
                error=error,
                run_id=params.run_id,
            ).model_dump()

    async def _refresh(self: Self, params: LayerUpdateParams) -> dict[str, Any]:
        """Reads the copy's connection, validates the read and only then
        replaces the copy; every outcome is written with `finish_run`.

        The run must be running for this layer (the dispatcher or the
        refresh route started it). A copy whose entry is gone (trashed,
        deleted, no connection) is skipped (`source_trashed`) before
        anything is read; an owner who may no longer write the layer holds
        the run (`owner_missing`). A failure of the read, the checks or the
        swap ends the run failed with `classify_failure`; the swap is one
        DuckLake transaction, so the copy stays as it was. Right before the
        swap the run and the layer are checked once more. A crash between
        the swap and `finish_run` leaves the run running for `recover_stale`.
        """
        from goatlib.connections import refresh_job, refresh_store
        from goatlib.connections import source as wfs_source
        from goatlib.connections.copy import CopyEmpty
        from goatlib.connections.refresh import (
            MESSAGES,
            RunResult,
            classify_failure,
        )

        if self.settings is None:
            raise RuntimeError("Settings not initialized")
        started = time.monotonic()
        schema = self.settings.customer_schema
        layer_id = uuid.UUID(params.layer_id)
        run_id = uuid.UUID(str(params.run_id))
        # An empty TZ counts as unset (UTC).
        default_tz = os.environ.get("TZ") or None
        pool: Any = await self.get_postgres_pool()
        try:

            async def finish(result: RunResult) -> None:
                async with pool.acquire() as conn:
                    # The database's clock, as layer.updated_at's: the
                    # run's last_success_at is compared with it.
                    now = await conn.fetchval("SELECT now()")
                    await refresh_store.finish_run(
                        conn, schema, run_id, result, now=now, default_tz=default_tz
                    )
                logger.info(
                    "Refresh run %s: %s %s", run_id, result.outcome, result.reason or ""
                )

            if not await refresh_job.running_run(pool, schema, run_id, layer_id):
                logger.warning("Refresh run %s is not running for this layer", run_id)
                return LayerUpdateOutput(
                    user_id=params.user_id,
                    layer_id=params.layer_id,
                    updated=False,
                    error="The refresh run is not running",
                    run_id=params.run_id,
                ).model_dump()

            state = await refresh_job.copy_state(pool, schema, layer_id)
            if state is None or state.entry_gone:
                result = RunResult(
                    outcome="skipped",
                    reason="source_trashed",
                    message=UNLINKED_MESSAGE if state is None else SOURCE_GONE_MESSAGE,
                )
                await finish(result)
                return self._refresh_output(params, result)

            try:
                layer_info = await self._get_layer_full_info(
                    params.layer_id, params.user_id
                )
            except PermissionError:
                result = RunResult(
                    outcome="held",
                    reason="owner_missing",
                    message=MESSAGES["owner_missing"],
                )
                await finish(result)
                return self._refresh_output(params, result)

            with tempfile.TemporaryDirectory(prefix="layer_update_") as temp_dir:
                try:
                    linked = await wfs_source.load_layer_source(
                        pool, schema, params.layer_id, self.settings
                    )
                    if linked is None:
                        raise ValueError(
                            "The layer is no longer linked to a connection"
                        )
                    source, type_name = linked
                    self._refresh_secrets = list(source.secrets)
                    table = self.resolve_layer_table_path(params.layer_id)
                    try:
                        copied = await wfs_source.run_wfs_copy(
                            source, type_name, Path(temp_dir)
                        )
                        parquet = copied.parquet
                    except CopyEmpty:
                        # No features: a read of no rows with the copy's
                        # columns, held as zero rows unless waived.
                        parquet = refresh_job.empty_read(
                            self.duckdb_con, table, Path(temp_dir) / "empty.parquet"
                        )
                    validation, fingerprint, rows = await self._validate(
                        pool, schema, layer_id, layer_info, table, state, parquet
                    )
                    if validation.result is not None:
                        await finish(validation.result)
                        return self._refresh_output(params, validation.result)
                    if not await refresh_job.may_swap(pool, schema, run_id, layer_id):
                        result = RunResult(
                            outcome="skipped", message=LAYER_GONE_MESSAGE
                        )
                        await finish(result)
                        return self._refresh_output(params, result)
                    table_info = await self._swap(params, layer_info, parquet)
                except Exception as e:
                    failed = classify_failure(e, self._refresh_secrets)
                    # An address in a reader's error may hold a key by name.
                    result = dataclasses.replace(
                        failed, message=text_without_keys(failed.message or "")
                    )
                    logger.warning("Refresh run %s failed: %s", run_id, result.message)
                    await finish(result)
                    return self._refresh_output(params, result)

            result = RunResult(
                outcome="ok",
                rows=rows,
                bytes=table_info.get("size"),
                source_version=fingerprint,
                message=refresh_job.ok_message(
                    layer_info["name"], rows, time.monotonic() - started, validation
                ),
            )
            await finish(result)
            return self._refresh_output(params, result, table_info=table_info)
        finally:
            await pool.close()

    async def _validate(
        self: Self,
        pool: Any,
        schema: str,
        layer_id: uuid.UUID,
        layer_info: dict[str, Any],
        table: str,
        state: Any,
        parquet: Path,
    ) -> "tuple[Any, str, int]":
        """`validate_refresh` on the read at `parquet` against the copy:
        its DuckLake `table`, its layer row and its `connection_layer` row,
        read again now (`state`, read before the download, stands in if the
        row is gone), so an edit made in GOAT while the source was read still
        counts. A copy edited since its last good read is never Unchanged.
        Returns the validation, the read's fingerprint and its rows."""
        from goatlib.connections import columns_in_use as in_use
        from goatlib.connections import refresh_job

        state = await refresh_job.copy_state(pool, schema, layer_id) or state
        con = self.duckdb_con
        shape = refresh_job.read_shape(con, parquet)
        fingerprint = refresh_job.content_fingerprint(con, parquet)
        old_columns = refresh_job.attribute_columns(
            con.execute(f"DESCRIBE {table}").fetchall()
        )
        removed = [name for name in old_columns if name not in shape.columns]
        used: dict[str, list] = {}
        if removed:
            async with pool.acquire() as conn:
                used = await in_use.columns_in_use(conn, schema, layer_id, removed)
        validation = refresh_job.validate_refresh(
            rows=shape.rows,
            new_geometry=shape.geometry,
            old_geometry=layer_info.get("geometry_type"),
            old_type="table" if layer_info.get("type") == "table" else "feature",
            new_columns=shape.columns,
            old_columns=old_columns,
            used=used,
            fingerprint=fingerprint,
            source_version=None if state.edited else state.source_version,
            waive=state.waive,
            new_bytes=parquet.stat().st_size,
            old_bytes=state.size,
            storage_used_mb=state.storage_used_mb,
            storage_total_mb=state.storage_total_mb,
        )
        return validation, fingerprint, shape.rows

    async def _swap(
        self: Self,
        params: LayerUpdateParams,
        layer_info: dict[str, Any],
        parquet: Path,
    ) -> dict[str, Any]:
        """The replace of a validated read: the table (one DuckLake
        transaction), its PMTiles, the layer's metadata."""
        table_info = self._replace_ducklake_table(
            layer_id=params.layer_id,
            owner_id=layer_info["user_id"],
            parquet_path=parquet,
        )
        self._delete_old_pmtiles(
            user_id=layer_info["user_id"], layer_id=params.layer_id
        )
        self._regenerate_pmtiles(
            user_id=layer_info["user_id"],
            layer_id=params.layer_id,
            table_info=table_info,
        )
        await self._update_layer_metadata(
            layer_id=params.layer_id,
            feature_count=table_info.get("feature_count", 0),
            extent_wkt=table_info.get("extent_wkt"),
            size=table_info.get("size", 0),
            geometry_type=table_info.get("geometry_type"),
        )
        return table_info

    def run(self: Self, params: LayerUpdateParams) -> dict[str, Any]:
        """Run the layer update.

        1. Verify ownership and get layer info
        2. Import new data from S3 or WFS
        3. Replace DuckLake table
        4. Update PostgreSQL metadata

        Args:
            params: Update parameters

        Returns:
            Dict with update results
        """
        logger.info(
            "Starting layer update: layer_id=%s, user_id=%s, s3_key=%s, "
            "refresh_wfs=%s, run_id=%s",
            params.layer_id,
            params.user_id,
            params.s3_key,
            params.refresh_wfs,
            params.run_id,
        )
        if params.run_id is not None:
            return self._run_refresh(params)

        try:
            # Step 1: Get layer info and verify ownership
            layer_info = asyncio.get_event_loop().run_until_complete(
                self._get_layer_full_info(params.layer_id, params.user_id)
            )
            logger.info(
                "Layer info: name=%s, type=%s, data_type=%s",
                layer_info["name"],
                layer_info["type"],
                layer_info.get("data_type"),
            )

            with tempfile.TemporaryDirectory(prefix="layer_update_") as temp_dir:
                temp_path = Path(temp_dir)
                output_parquet = temp_path / "output.parquet"

                # Step 2: Import new data
                if params.refresh_wfs and asyncio.get_event_loop().run_until_complete(
                    self._linked(params.layer_id)
                ):
                    # A copy from a saved connection is validated before it
                    # is replaced: only its refresh route starts that run.
                    raise ValueError(REFRESH_ROUTE_ERROR)
                if params.refresh_wfs:
                    # A layer without a link: the address its other_properties
                    # keep (jsonb comes back as text from the tools' pools).
                    other_props = (
                        _decode_jsonb(layer_info.get("other_properties")) or {}
                    )
                    wfs_url = other_props.get("url")
                    wfs_layers = other_props.get("layers", [])

                    if not wfs_url:
                        raise ValueError(
                            f"Layer {params.layer_id} is not a WFS layer or missing URL"
                        )

                    # Get first layer name if list
                    wfs_layer_name = (
                        wfs_layers[0]
                        if isinstance(wfs_layers, list) and wfs_layers
                        else wfs_layers
                        if isinstance(wfs_layers, str)
                        else None
                    )

                    self._import_from_wfs(
                        wfs_url=wfs_url,
                        layer_name=wfs_layer_name,
                        temp_dir=temp_path,
                        output_path=output_parquet,
                    )
                else:
                    # Import from S3
                    self._import_from_s3(
                        s3_key=params.s3_key,  # type: ignore
                        temp_dir=temp_path,
                        output_path=output_parquet,
                    )

                # Step 3: Replace DuckLake table
                table_info = self._replace_ducklake_table(
                    layer_id=params.layer_id,
                    owner_id=layer_info["user_id"],
                    parquet_path=output_parquet,
                )
                logger.info(
                    "DuckLake table replaced: %s (%d features)",
                    table_info["table_name"],
                    table_info.get("feature_count", 0),
                )

                # Step 3.5: Regenerate PMTiles (delete old + create new)
                # First delete any existing PMTiles for this layer
                self._delete_old_pmtiles(
                    user_id=layer_info["user_id"],
                    layer_id=params.layer_id,
                )

                # Then generate new PMTiles from updated data
                self._regenerate_pmtiles(
                    user_id=layer_info["user_id"],
                    layer_id=params.layer_id,
                    table_info=table_info,
                )

                # Step 4: Update PostgreSQL metadata
                asyncio.get_event_loop().run_until_complete(
                    self._update_layer_metadata(
                        layer_id=params.layer_id,
                        feature_count=table_info.get("feature_count", 0),
                        extent_wkt=table_info.get("extent_wkt"),
                        size=table_info.get("size", 0),
                        geometry_type=table_info.get("geometry_type"),
                    )
                )

            # Build output
            from goatlib.tools.db import normalize_geometry_type

            output = LayerUpdateOutput(
                user_id=params.user_id,
                layer_id=params.layer_id,
                updated=True,
                feature_count=table_info.get("feature_count"),
                size=table_info.get("size"),
                geometry_type=normalize_geometry_type(table_info.get("geometry_type")),
            )

            logger.info("Layer update completed: %s", params.layer_id)
            return output.model_dump()

        except PermissionError as e:
            logger.error("Permission denied: %s", e)
            return LayerUpdateOutput(
                user_id=params.user_id,
                layer_id=params.layer_id,
                updated=False,
                error=str(e),
            ).model_dump()
        except Exception as e:
            # The error may quote an address a reader's library gave it.
            error = text_without_keys(str(e))
            # The traceback quotes the error too: logged as cleaned text.
            logger.error(
                "Layer update failed: %s\n%s",
                error,
                text_without_keys(traceback.format_exc()),
            )
            return LayerUpdateOutput(
                user_id=params.user_id,
                layer_id=params.layer_id,
                updated=False,
                error=error,
            ).model_dump()

    def cleanup(self: Self) -> None:
        """Clean up resources."""
        if self._duckdb_con:
            try:
                self._duckdb_con.close()
            except Exception:
                pass
            self._duckdb_con = None


def main(params: LayerUpdateParams) -> dict[str, Any]:
    """Windmill entry point for layer update tool."""
    runner = LayerUpdateRunner()
    runner.init_from_env()

    try:
        return runner.run(params)
    finally:
        runner.cleanup()
