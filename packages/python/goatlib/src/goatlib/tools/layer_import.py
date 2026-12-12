"""Layer import tool for Windmill.

Imports geospatial data from S3 or WFS into DuckLake storage.
Supports all formats that goatlib IOConverter handles (GeoPackage, Shapefile, GeoJSON, etc).

A WFS import copies one feature type, from a saved connection (`connection_id`, its
sign-in decrypted here) or from an address an old client sends (`wfs_url`, no sign-in),
both through the same copy pipeline (`goatlib.connections.source.run_wfs_copy`). A copy
from a connection is linked to it by its `connection_layer` row alone, written with the
layer; the layer row itself is the one a `wfs_url` import writes.

An upload can hold more than one dataset — the layers of a GeoPackage, the files of an
archive, at any depth — and this imports all of them, as one job. One dataset failing does
not lose the others: the job reports which arrived and which were skipped.
"""

import logging
import os
import shutil
import tempfile
import uuid as uuid_module
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

import duckdb
from pydantic import ConfigDict, Field, field_validator, model_validator

from goatlib.analysis.schemas.ui import (
    SECTION_OUTPUT,
    UISection,
    ui_field,
    ui_sections,
)
from goatlib.connections.schedule import Schedule
from goatlib.io.converter import IOConverter
from goatlib.io.formats import RASTER_EXTS, refuse_unsupported_format
from goatlib.io.ingest import convert_all, first_line
from goatlib.models.io import ConversionReport, DatasetMetadata
from goatlib.tools.base import (
    BaseToolRunner,
    _get_or_create_event_loop,
    drops_unrecorded_tables,
)
from goatlib.tools.schemas import ToolInputBase, ToolOutputBase
from goatlib.utils.credentials import redact_url

if TYPE_CHECKING:
    from goatlib.connections.source import ConnectionSource, WfsCopy

logger = logging.getLogger(__name__)

# How many datasets one upload may import. A zip of shapefiles can hold hundreds, and
# every one of them becomes a layer — and, from a map, a layer on that map. Refused after
# discovery, which is the job's first step, so nothing is imported before the refusal.
MAX_DATASETS_PER_IMPORT = 25


class LayerImportParams(ToolInputBase):
    """Parameters for layer import tool.

    One source: s3_key, wfs_url, or connection_id (with type_name).
    """

    model_config = ConfigDict(
        json_schema_extra=ui_sections(
            UISection(id="source", order=1, icon="upload"),
            UISection(id="wfs_options", order=2, icon="globe"),
            UISection(id="metadata", order=3, icon="tag"),
            SECTION_OUTPUT,
        )
    )

    # Import source (one of these must be provided)
    s3_key: str | None = Field(
        None,
        description="S3 object key for file import",
        json_schema_extra=ui_field(
            section="source",
            field_order=1,
            mutually_exclusive_group="import_source",
        ),
    )
    wfs_url: str | None = Field(
        None,
        description="WFS service URL for external layer import",
        json_schema_extra=ui_field(
            section="source",
            field_order=2,
            mutually_exclusive_group="import_source",
        ),
    )
    wfs_layer_name: str | None = Field(
        None,
        description="Layer name within the WFS service",
        json_schema_extra=ui_field(
            section="wfs_options",
            field_order=1,
            visible_when={"wfs_url": {"$ne": None}},
        ),
    )
    connection_id: str | None = Field(
        None,
        description="Saved WFS connection to copy features from",
        json_schema_extra=ui_field(
            section="source",
            field_order=5,
            hidden=True,
        ),
    )
    type_name: str | None = Field(
        None,
        description="Feature type of the connection to copy (None = first)",
        json_schema_extra=ui_field(
            section="wfs_options",
            field_order=4,
            hidden=True,
        ),
    )

    offer: Literal["wfs"] | None = Field(
        None,
        description=(
            "With an OGC services entry as connection_id: copy from its WFS "
            "service, made on first use"
        ),
        json_schema_extra=ui_field(
            section="wfs_options",
            field_order=6,
            hidden=True,
        ),
    )
    schedule: dict[str, Any] | None = Field(
        None,
        description=(
            "Keep updated schedule of a copy from a connection "
            "(freq, time, weekday, monthday, tz); None leaves it Off"
        ),
        json_schema_extra=ui_field(
            section="wfs_options",
            field_order=5,
            hidden=True,
        ),
    )

    # External layer properties (for WFS/external services)
    data_type: str | None = Field(
        None,
        description="Data type (for WFS layers)",
        json_schema_extra=ui_field(
            section="wfs_options",
            field_order=2,
            visible_when={"wfs_url": {"$ne": None}},
        ),
    )
    other_properties: dict | None = Field(
        None,
        description="Additional properties for WFS layer",
        json_schema_extra=ui_field(
            section="wfs_options",
            field_order=3,
            hidden=True,
        ),
    )

    # Tabular import options (CSV/XLSX)
    has_header: bool | None = Field(
        None,
        description="Whether the first row contains column headers (True=yes, False=no, None=auto-detect)",
        json_schema_extra=ui_field(
            section="source",
            field_order=3,
            hidden=True,
        ),
    )
    sheet_name: str | None = Field(
        None,
        description="Worksheet name for XLSX files (None=first sheet)",
        json_schema_extra=ui_field(
            section="source",
            field_order=4,
            hidden=True,
        ),
    )

    # Layer metadata
    name: str | None = Field(
        None,
        description="Layer name (will use filename if not provided)",
        json_schema_extra=ui_field(section="metadata", field_order=1),
    )
    description: str | None = Field(
        None,
        description="Layer description",
        json_schema_extra=ui_field(section="metadata", field_order=2),
    )
    tags: list[str] | None = Field(
        None,
        description="Tags for categorizing the layer",
        json_schema_extra=ui_field(section="metadata", field_order=3, widget="tags"),
    )

    @field_validator("schedule")
    @classmethod
    def _a_schedule(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """Checked as strictly as a schedule a person sets: it comes from a
        stored row (Import as new layer keeps the old layer's), and a broken
        one fails here, before anything is read or written."""
        if value is None:
            return None
        return Schedule.model_validate(value).model_dump(mode="json")

    @model_validator(mode="after")
    def _schedule_of_a_copy(self) -> "LayerImportParams":
        if self.schedule is not None and not self.connection_id:
            raise ValueError("Only a copy from a saved connection has a schedule")
        if self.offer is not None and not self.connection_id:
            raise ValueError("An offer names a service of a saved connection")
        return self


@dataclass(frozen=True)
class _ConnectionLink:
    """The connection a WFS copy came from and what it copied of it: the
    new layer's `connection_layer` row."""

    connection_id: str
    resource: dict[str, Any]
    #: The copy's content fingerprint, the first refresh's Unchanged check.
    source_version: str | None = None


class LayerImportRunner(BaseToolRunner[LayerImportParams]):
    """Layer import tool runner for Windmill.

    Imports files from S3 or WFS services into DuckLake storage.
    Unlike analysis tools, this creates "standard" feature layers (not "tool" layers).
    """

    tool_class = None  # No analysis tool - we handle import directly
    output_geometry_type = None  # Detected from data
    default_output_name = "Imported Layer"

    def __init__(self: Self) -> None:
        """Initialize layer import runner."""
        super().__init__()
        self._s3_client = None
        self._converter = None
        #: The connection this run's WFS copy came from, written with its layer.
        self._connection_link: _ConnectionLink | None = None

    def get_feature_layer_type(self: Self, params: LayerImportParams) -> str:
        """Return 'standard' for imported layers (not 'tool').

        Args:
            params: Import parameters

        Returns:
            "standard" for user-imported data
        """
        return "standard"

    @property
    def converter(self: Self) -> IOConverter:
        """Lazy-load IOConverter."""
        if self._converter is None:
            self._converter = IOConverter()
        return self._converter

    def _get_s3_client(self: Self) -> Any:
        """Get or create S3 client (uses shared helper from ToolSettings)."""
        if self._s3_client is None:
            if self.settings is None:
                raise RuntimeError("Settings not initialized")
            self._s3_client = self.settings.get_s3_client()
        return self._s3_client

    def _import_from_s3(
        self: Self,
        s3_key: str,
        temp_dir: Path,
        output_path: Path,
        has_header: bool | None = None,
        sheet_name: str | None = None,
    ) -> DatasetMetadata:
        """Import file from S3 and convert to GeoParquet.

        Args:
            s3_key: S3 object key
            temp_dir: Temporary directory for downloaded file
            output_path: Path for output parquet file
            has_header: Whether first row contains column headers
            sheet_name: Worksheet name for XLSX files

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

        # Download file directly using boto3 (more reliable than presigned URLs)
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
            has_header=has_header,
            sheet_name=sheet_name,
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
        """Copy a feature type from an address, without a sign-in.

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
        return self._copy(source, layer_name, temp_dir, output_path).metadata

    def _import_from_connection(
        self: Self,
        connection_id: str,
        type_name: str | None,
        temp_dir: Path,
        output_path: Path,
        offer: str | None = None,
    ) -> DatasetMetadata:
        """Copy a feature type from a saved connection, with its sign-in; the
        new layer is linked to the connection when its record is written.
        With `offer` "wfs", `connection_id` is an OGC services entry: its
        WFS service is found or made first (`_service_of`), read with the
        entry's sign-in, and the layer is linked to the service.

        Args:
            connection_id: Saved WFS connection, or an OGC services entry
            type_name: Feature type to copy (None = the service's first)
            temp_dir: Temporary directory for intermediate files
            output_path: Path for output parquet file
            offer: "wfs" to copy from the entry's WFS service

        Returns:
            Dataset metadata of the copy
        """
        from goatlib.connections import source as wfs_source

        if self.settings is None:
            raise RuntimeError("Settings not initialized")
        loop = _get_or_create_event_loop()
        if self.db_service is None:
            loop.run_until_complete(self._init_db_service())
        if self.db_service is None:
            raise RuntimeError("Database service not initialized")
        if offer is not None:
            connection_id = loop.run_until_complete(
                self._service_of(connection_id, offer)
            )
        source = loop.run_until_complete(
            wfs_source.load_connection_source(
                self.db_service.pool,
                self.settings.customer_schema,
                connection_id,
                self.settings,
            )
        )
        # The id names the source; the connection's address stays out of the
        # job's log.
        logger.info(
            "Importing from WFS: connection %s (layer=%s)", connection_id, type_name
        )
        copied = self._copy(source, type_name, temp_dir, output_path)
        from goatlib.connections.refresh_job import content_fingerprint

        # A connection of its own: the file is read, nothing of the lake.
        with duckdb.connect() as con:
            source_version = content_fingerprint(con, output_path)
        self._connection_link = _ConnectionLink(
            connection_id=connection_id,
            resource=copied.resource.model_dump(mode="json", exclude_none=True),
            source_version=source_version,
        )
        return copied.metadata

    async def _service_of(self: Self, entry_id: str, offer: str) -> str:
        """The id of the `offer` service of the OGC services entry
        `entry_id`: the one it has, else one made now by core's
        `connection_child` at the address the entry's offers name (spec 7.2:
        the job makes it before it writes the layer). The function checks
        the address against the entry's host and offers, so the job never
        writes a service row itself. `ValueError` when the entry offers no
        such service or the connection is no entry, `ValueError("Connection
        not found")` when it is gone or trashed; the address stays out of
        the messages."""
        if self.db_service is None or self.settings is None:
            raise RuntimeError("Database service not initialized")
        schema = self.settings.customer_schema
        pool = self.db_service.pool
        try:
            key = uuid_module.UUID(str(entry_id))
        except ValueError:
            raise ValueError("Connection not found") from None
        is_entry = await pool.fetchval(
            "SELECT c.kind = 'ogc' AND c.parent_id IS NULL "
            f"FROM {schema}.connection c WHERE c.id = $1 AND c.deleted_at IS NULL",
            key,
        )
        if is_entry is None:
            raise ValueError("Connection not found")
        if not is_entry:
            raise ValueError("Only an OGC services entry has services to choose from")
        row = await pool.fetchrow(
            "SELECT o ->> 'url' AS url, "
            "COALESCE(o ->> 'protocol', 'wfs') AS protocol "
            f"FROM {schema}.connection c, jsonb_array_elements("
            "CASE WHEN jsonb_typeof(c.config -> 'offers') = 'array' "
            "THEN c.config -> 'offers' ELSE '[]'::jsonb END) AS o "
            "WHERE c.id = $1 AND o ->> 'kind' = $2",
            key,
            offer,
        )
        if row is None or row["url"] is None:
            raise ValueError("The server does not offer this service")
        if row["protocol"] != "wfs":
            raise ValueError("Only the server's WFS can be copied")
        service_id = await pool.fetchval(
            f"SELECT {schema}.connection_child($1, $2, $3, $4)",
            key,
            offer,
            row["url"],
            row["protocol"],
        )
        logger.info("Copying from service %s of entry %s", service_id, entry_id)
        return str(service_id)

    def _copy(
        self: Self,
        source: "ConnectionSource",
        type_name: str | None,
        temp_dir: Path,
        output_path: Path,
    ) -> "WfsCopy":
        """Run the copy pipeline and put its parquet at `output_path`."""
        from goatlib.connections import source as wfs_source

        copied = _get_or_create_event_loop().run_until_complete(
            wfs_source.run_wfs_copy(source, type_name, temp_dir)
        )
        shutil.move(str(copied.parquet), str(output_path))
        logger.info(
            "WFS import complete: %d features",
            copied.metadata.feature_count or 0,
        )
        return copied

    def layer_link_fields(self: Self, params: LayerImportParams) -> dict[str, Any]:
        """A copy from a saved connection writes its layer with its
        `connection_layer` row, in one transaction; only a run that copied
        from a connection (`connection_id`) links its layer, with the
        schedule it was given."""
        link = self._connection_link
        if link is None or not params.connection_id:
            return {}
        fields: dict[str, Any] = {
            "connection_id": link.connection_id,
            "resource": link.resource,
            "source_version": link.source_version,
        }
        if params.schedule is not None:
            fields["schedule"] = params.schedule
        return fields

    def process(
        self: Self, params: LayerImportParams, temp_dir: Path
    ) -> tuple[Path, DatasetMetadata]:
        """Import data from S3 or WFS and convert to GeoParquet.

        Args:
            params: Import parameters
            temp_dir: Temporary directory for intermediate files

        Returns:
            Tuple of (output_parquet_path, metadata)

        Raises:
            ValueError: If no source is provided
        """
        if not params.s3_key and not params.wfs_url and not params.connection_id:
            raise ValueError("One of s3_key, wfs_url or connection_id must be provided")

        output_path = temp_dir / "output.parquet"
        self._connection_link = None

        if params.connection_id:
            metadata = self._import_from_connection(
                connection_id=params.connection_id,
                type_name=params.type_name,
                temp_dir=temp_dir,
                output_path=output_path,
                offer=params.offer,
            )
            metadata.format = "wfs"
        elif params.wfs_url:
            # Get layer name from wfs_layer_name or other_properties.layers
            layer_name = params.wfs_layer_name
            if not layer_name and params.other_properties:
                layers = params.other_properties.get("layers", [])
                if layers:
                    layer_name = layers[0] if isinstance(layers, list) else layers
                    logger.info("Using layer from other_properties: %s", layer_name)

            metadata = self._import_from_wfs(
                wfs_url=params.wfs_url,
                layer_name=layer_name,
                temp_dir=temp_dir,
                output_path=output_path,
            )
            # Override source info
            metadata.format = "wfs"
        else:
            metadata = self._import_from_s3(
                s3_key=params.s3_key,  # type: ignore
                temp_dir=temp_dir,
                output_path=output_path,
                has_header=params.has_header,
                sheet_name=params.sheet_name,
            )
            # Extract original format from S3 key
            original_ext = os.path.splitext(params.s3_key)[1].lstrip(".")  # type: ignore
            if original_ext:
                metadata.format = original_ext.lower()

        return output_path, metadata

    @drops_unrecorded_tables
    def run(self: Self, params: LayerImportParams) -> dict:
        """Run layer import, importing every dataset the source contains.

        Args:
            params: Import parameters

        Returns:
            Dict with the first layer's metadata, plus `imported` and `skipped` listing
            every dataset the source held.
        """
        # Set default output name from filename if not provided
        if not params.output_name and not params.name:
            if params.s3_key:
                # Extract filename without extension
                filename = os.path.basename(params.s3_key)
                params.output_name = os.path.splitext(filename)[0]
            elif params.connection_id:
                params.output_name = params.type_name or "WFS Import"
            elif params.wfs_url:
                params.output_name = params.wfs_layer_name or "WFS Import"

        # Use name field if output_name not set
        if not params.output_name and params.name:
            params.output_name = params.name

        # A WFS import is one layer by definition, and a workflow preview writes to temp
        # storage rather than creating layers: both are the base's single-output path.
        if (
            params.connection_id
            or params.wfs_url
            or getattr(params, "temp_mode", False)
        ):
            return super().run(params)

        return self._run_multi(params)

    def _run_multi(self: Self, params: LayerImportParams) -> dict:
        """Import every dataset in an uploaded file, as one job.

        Mirrors `BaseToolRunner.run` — ingest, tiles, records — but per dataset, because
        the base assumes a tool produces exactly one layer and an upload does not.
        """
        if not params.s3_key:
            raise ValueError("s3_key is required")

        loop = _get_or_create_event_loop()
        loop.run_until_complete(self._init_db_service())

        imported: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        first_output: dict[str, Any] | None = None

        with tempfile.TemporaryDirectory(prefix="layerimport_") as temp_dir:
            temp_path = Path(temp_dir)
            report = self._convert_upload(params, temp_path)

            if not report.outputs and not report.failures:
                raise ValueError(f"No convertible datasets found in {params.s3_key}")

            # Only one dataset: the name the user typed is that layer's name. Several, and
            # it cannot be — each takes the name of the layer or file it came from.
            #
            # Counted over everything the source held, failures included: a file of five
            # datasets where four could not be read still held five, and naming the
            # survivor after the file would claim it was the whole upload.
            single = len(report.outputs) + len(report.failures) == 1

            for dataset in report.outputs:
                # A raster converts to a COG, not to parquet, and DuckLake ingestion takes
                # parquet — so it cannot go through this path. Reported rather than
                # ingested as if it were a table: an upload holding one is otherwise a
                # corrupt layer instead of a skipped one.
                if Path(dataset.path).suffix.lower() in RASTER_EXTS:
                    skipped.append(
                        {
                            "name": dataset.name,
                            "reason": "Raster datasets cannot be imported here yet",
                        }
                    )
                    continue

                name = (
                    params.output_name or self.default_output_name
                    if single
                    else dataset.name
                )
                try:
                    output = self._import_one(
                        params=params,
                        parquet=Path(dataset.path),
                        metadata=dataset.metadata,
                        name=name,
                        loop=loop,
                    )
                except Exception as e:  # noqa: BLE001 - one layer must not lose the others
                    logger.exception("Importing %s failed", name)
                    skipped.append({"name": name, "reason": first_line(e)})
                    continue

                imported.append(
                    {"layer_id": output["layer_id"], "name": output["name"]}
                )
                if first_output is None:
                    first_output = output

            for failure in report.failures:
                skipped.append({"name": failure.name, "reason": failure.reason})

        loop.run_until_complete(self._close_db_service())

        if first_output is None:
            reasons = "; ".join(f"{s['name']}: {s['reason']}" for s in skipped)
            raise ValueError(f"Nothing could be imported. {reasons}")

        logger.info(
            "Import complete: %d layers created, %d skipped",
            len(imported),
            len(skipped),
        )
        # The first layer's own output, so anything reading a single import still works,
        # with the full account beside it.
        return {**first_output, "imported": imported, "skipped": skipped}

    def _convert_upload(
        self: Self, params: LayerImportParams, temp_dir: Path
    ) -> ConversionReport:
        """Fetch the upload and convert every dataset in it."""
        if self.settings is None:
            raise RuntimeError("Settings not initialized")

        s3_key = params.s3_key or ""
        refuse_unsupported_format(s3_key)
        client = self._get_s3_client()
        local_file = temp_dir / Path(s3_key).name
        logger.info(
            "Downloading s3://%s/%s to %s",
            self.settings.s3_bucket_name,
            s3_key,
            local_file,
        )
        self.download_uploaded_object(s3_key, local_file, client=client)

        report = convert_all(
            str(local_file),
            temp_dir / "converted",
            target_crs="EPSG:4326",
            has_header=params.has_header,
            sheet_name=params.sheet_name,
        )

        total = len(report.outputs) + len(report.failures)
        if total > MAX_DATASETS_PER_IMPORT:
            raise ValueError(
                f"This file holds {total} datasets; at most "
                f"{MAX_DATASETS_PER_IMPORT} can be imported at once."
            )
        return report

    def _import_one(
        self: Self,
        params: LayerImportParams,
        parquet: Path,
        metadata: DatasetMetadata,
        name: str,
        loop: Any,
    ) -> dict[str, Any]:
        """Ingest one converted dataset and record it as a layer."""
        layer_id = str(uuid_module.uuid4())
        try:
            # The converter wrote the rows in Hilbert order (convert_all).
            table_info = self._ingest_to_ducklake(
                user_id=params.user_id,
                layer_id=layer_id,
                parquet_path=parquet,
                in_order=True,
            )
            if table_info.get("geometry_type"):
                pmtiles_path = self._generate_pmtiles(
                    user_id=params.user_id,
                    layer_id=layer_id,
                    table_name=table_info["table_name"],
                    geometry_column=table_info.get("geometry_column", "geometry"),
                )
                if pmtiles_path:
                    table_info["pmtiles_path"] = str(pmtiles_path)

            result_info = loop.run_until_complete(
                self._create_db_records(
                    output_layer_id=layer_id,
                    params=params,
                    output_name=name,
                    metadata=metadata,
                    table_info=table_info,
                )
            )
        except BaseException:
            # Dropped here rather than when the job ends: the job goes on with
            # the other datasets and succeeds.
            self._drop_new_tables([layer_id])
            raise

        geometry_type = table_info.get("geometry_type")
        return ToolOutputBase(
            layer_id=layer_id,
            name=name,
            folder_id=result_info["folder_id"],
            user_id=params.user_id,
            project_id=params.project_id,
            layer_project_id=result_info.get("layer_project_id"),
            type="feature" if geometry_type else "table",
            feature_layer_type=self.get_feature_layer_type(params)
            if geometry_type
            else None,
            geometry_type=geometry_type,
            feature_count=table_info.get("feature_count", 0),
            extent=table_info.get("extent"),
            table_name=table_info["table_name"],
        ).model_dump()


def main(params: LayerImportParams) -> dict:
    """Windmill entry point for layer import tool."""
    runner = LayerImportRunner()
    runner.init_from_env()

    try:
        return runner.run(params)
    finally:
        runner.cleanup()
