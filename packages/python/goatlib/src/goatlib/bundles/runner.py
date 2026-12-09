"""Dataset-bundle import runner.

Validates an uploaded source, ingests it into DuckLake as member layers, and
creates the bundle + membership rows. Reuses ``SimpleToolRunner``'s ingest
primitives (DuckLake connection, ``_ingest_to_ducklake``, postgres pool) and the
per-type importer plugin — so it stays type-agnostic and runs wherever the tools
run (Windmill, or any env with DuckLake + Postgres configured).

Boundary: this is the *mechanical* side (produce layers, write rows). Policy —
who may import, quota, the HTTP surface — stays in core, which triggers this.
"""

import logging
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Self
from uuid import uuid4

from pydantic import BaseModel

from goatlib.bundles.artifacts.build_mixin import BundleArtifactBuildMixin
from goatlib.bundles.artifacts.storage import delete_bundle_artifacts
from goatlib.bundles.importers import get_importer
from goatlib.bundles.importers.base import (
    ExtractedLayer,
    ValidationResult,
    bound_duckdb,
)
from goatlib.io.converter import IOConverter
from goatlib.io.sql import sql_identifier
from goatlib.models.bundle import (
    BundleArtifactBuildStatus,
    BundleStatus,
    BundleTypeName,
    get_spec,
    member_draw_rank,
    role_computed_columns,
    role_field_config,
)
from goatlib.models.io import DatasetMetadata
from goatlib.tools.authz import authorize_bundle_ingest
from goatlib.tools.base import BaseToolRunner
from goatlib.tools.db import ToolDatabaseService, normalize_geometry_type
from goatlib.tools.style import bundle_role_style

logger = logging.getLogger(__name__)

#: Layers ingested between two recycles of the DuckLake connection.
RECYCLE_EVERY_LAYERS = 25

#: The job that builds a bundle's artifacts from its member layers.
ARTIFACT_BUILD_SCRIPT = "f/goat/tools/bundle_artifact_rebuild"


def _queue_artifact_build(*, bundle_id: str, user_id: str) -> str:
    """Start the build of a bundle's artifacts as a job of its own; return its id.

    Through processes, which submits it with its grant (`child_jobs`). A
    top-level job rather than this one's child, as the processes service
    starts one: the jobs list shows only top-level jobs, and this build is what
    a person waits for before routing on the bundle."""
    from goatlib.tools.child_jobs import submit_child_job

    return submit_child_job(
        ARTIFACT_BUILD_SCRIPT,
        {"user_id": user_id, "bundle_id": bundle_id},
        top_level=True,
    )


def _memory_mb() -> "tuple[float, float]":
    """Resident and peak resident memory in MB, or ``(0.0, 0.0)`` where the
    kernel does not report it.

    Two numbers because they answer different questions: the live figure says
    what this stage is holding, the peak says how close the job came to the
    limit — which is what an import killed outright (OOM/SIGKILL, the case that
    leaves a bundle stuck at `processing`) is judged on, and it is only ever
    visible after the fact.
    """
    current = 0.0
    try:
        with open("/proc/self/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    current = float(line.split()[1]) / 1024.0
                    break
    except OSError:
        pass
    try:
        import resource

        peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports kB, macOS bytes; the workers are Linux and the
        # difference only matters to someone reading this on a laptop.
        peak = peak_kb / 1024.0 if sys.platform != "darwin" else peak_kb / 1048576.0
    except Exception:
        peak = 0.0
    return current, peak


class _Stages:
    """Successive stage timings for one import, logged like the routing
    pipeline's ``[Pipeline]`` lines.

    An import is the longest thing a user waits on and the one most likely to be
    killed for memory, and until it finishes the only thing the job log says is
    that it started. Each stage reports what it did, how long it took, and what
    memory looked like afterwards, so a failed or slow import can be read rather
    than guessed at.
    """

    def __init__(self: Self, label: str) -> None:
        self.label = label
        self.started = time.perf_counter()
        self._last = self.started

    def done(self: Self, stage: str, detail: str = "") -> None:
        now = time.perf_counter()
        elapsed_ms = (now - self._last) * 1000.0
        self._last = now
        rss, peak = _memory_mb()
        logger.info(
            "[%s] %s%s: %.0f ms | rss %.0f MB (peak %.0f MB)",
            self.label,
            stage,
            f" ({detail})" if detail else "",
            elapsed_ms,
            rss,
            peak,
        )

    def total(self: Self, stage: str = "total") -> None:
        rss, peak = _memory_mb()
        logger.info(
            "[%s] %s: %.0f ms | rss %.0f MB (peak %.0f MB)",
            self.label,
            stage,
            (time.perf_counter() - self.started) * 1000.0,
            rss,
            peak,
        )


class BundleValidationError(Exception):
    """Raised when the uploaded source fails validation against the type spec."""

    def __init__(self, validation: ValidationResult) -> None:
        self.validation = validation
        detail = "; ".join(validation.errors) or "Source failed validation"
        super().__init__(detail)


class ImportedLayer(BaseModel):
    role: str
    layer_id: str
    name: str
    layer_type: str
    geometry_type: Optional[str] = None
    feature_count: int = 0


class BundleImportResult(BaseModel):
    bundle_id: str
    bundle_type: str
    layers: List[ImportedLayer]
    #: The job building the bundle's artifacts, when the import queued one.
    artifact_build_job_id: Optional[str] = None


def _as_members(imported: List["ImportedLayer"]) -> List[Dict[str, Any]]:
    """Freshly imported layers in the shape the artifact build expects."""
    return [{"role": layer.role, "layer_id": layer.layer_id} for layer in imported]


class BundleImportRunner(BundleArtifactBuildMixin, BaseToolRunner):
    """Multi-output ingest: source → member layers in DuckLake + bundle rows.

    Subclasses ``BaseToolRunner`` to reuse its ingest primitives
    (``_ingest_to_ducklake`` etc.), but drives them directly from
    ``ingest_into_bundle`` — the single-output ``run()``/``process()``
    lifecycle is not used.
    """

    def process(self, params: Any, temp_dir: Path) -> "tuple[Path, DatasetMetadata]":
        raise NotImplementedError(
            "BundleImportRunner uses ingest_into_bundle(), not the "
            "single-output run()/process() lifecycle."
        )

    async def _cleanup_layers(
        self, db: ToolDatabaseService, user_id: str, layer_ids: List[str]
    ) -> None:
        """Best-effort removal of member layers created before a failure — their
        DuckLake tables, Postgres rows (which cascade the membership links) and
        PMTiles — so a partial import never leaves orphaned data behind."""
        if not layer_ids:
            return
        self.recycle_duckdb_connection()  # start from a clean connection for drops
        for layer_id in layer_ids:
            try:
                self.duckdb_con.execute(
                    f"DROP TABLE IF EXISTS {self.get_layer_table_path(layer_id)}"
                )
            except Exception as e:  # pragma: no cover - best-effort cleanup
                logger.warning(
                    "Cleanup: could not drop DuckLake table %s: %s", layer_id, e
                )
            try:
                await db.delete_layer(layer_id)
            except Exception as e:  # pragma: no cover - best-effort cleanup
                logger.warning(
                    "Cleanup: could not delete layer row %s: %s", layer_id, e
                )
            self._delete_new_pmtiles(layer_id)
        logger.info("Rolled back %d partially-imported layer(s)", len(layer_ids))

    async def _rollback_bundle(
        self,
        db: ToolDatabaseService,
        *,
        user_id: str,
        bundle_id: str,
        imported: List[ImportedLayer],
    ) -> None:
        """Undo everything a failed bundle job created.

        A bundle that failed part-way leaves nothing that can be completed:
        there is no retry that fills in half an ingest, and the only action such
        a bundle offers — rebuild its artifacts — needs the member layers this
        removes. So the whole thing goes and the job carries the failure.

        Three things in order, because each is a different store: the member
        layers (DuckLake tables and their Postgres rows), any artifact file
        already written to the data volume, and the bundle row last, since the
        others reference it. Shared by the import and the filtered copy rather
        than spelled out in each — they had already drifted, and the copy was
        the one leaving artifact files behind.
        """
        assert self.settings is not None
        await self._cleanup_layers(db, user_id, [layer.layer_id for layer in imported])
        delete_bundle_artifacts(self.settings.bundles_data_dir, str(bundle_id))
        await db.delete_bundle(bundle_id)

    async def _ingest_layers(
        self,
        db: ToolDatabaseService,
        *,
        source_path: str,
        bundle_type: "BundleTypeName | str",
        user_id: str,
        folder_id: str,
        bundle_id: str,
        layers: Optional[List[ExtractedLayer]] = None,
    ) -> List[ImportedLayer]:
        """Extract, ingest to DuckLake, and link each member layer. Assumes the
        bundle row already exists (FK target for the membership links).

        ``layers`` are members a job has already written itself (a cut of GOAT's
        own network); then nothing is extracted from ``source_path``.

        Member creation isn't a single transaction (DuckLake tables + separate
        Postgres rows), so on any failure we roll back the layers created so far
        to avoid orphaned tables/rows, then re-raise."""
        converter = IOConverter()
        imported: List[ImportedLayer] = []
        created_layer_ids: List[str] = []
        # Prefix member-layer names with the bundle name (e.g. "gtfs_fr Stops") so
        # they read cleanly and stay unique across bundles whose members share
        # standard names (stops, calendar, …).
        bundle_name = await db.get_bundle_name(bundle_id)
        stages = _Stages("Import")
        with tempfile.TemporaryDirectory() as workdir:
            # The converter's DuckDB shares the worker with everything else the
            # import holds, so it is bounded and spills into the workdir. Not
            # the lake connection: it outlives the workdir (the artifact build
            # reads the layers back on it), and a connection that spilled into
            # a directory since removed fails its next spill. It keeps the
            # runner's bound and DuckDB's spill location in the job's folder.
            bound_duckdb(converter.con, workdir)
            if layers is None:
                layers = get_importer(bundle_type).extract_layers(source_path, workdir)
            stages.done("Extract", f"{len(layers)} layer(s)")
            try:
                for i, extracted in enumerate(layers):
                    layer_id = str(uuid4())
                    # Tracked before ingest so a table created by a failing step
                    # is still dropped during cleanup.
                    created_layer_ids.append(layer_id)

                    # Importers may emit ready-to-ingest parquet (e.g. GTFS
                    # attribute tables) or a source file (GeoJSON/CSV) that needs
                    # conversion.
                    if extracted.file_path.endswith(".parquet"):
                        parquet_path = Path(extracted.file_path)
                    else:
                        parquet_path = Path(workdir) / f"out_{i}.parquet"
                        converter.to_parquet(
                            src_path=extracted.file_path,
                            out_path=str(parquet_path),
                            target_crs="EPSG:4326",
                        )
                    info = self._ingest_to_ducklake(
                        user_id=user_id,
                        layer_id=layer_id,
                        parquet_path=parquet_path,
                        sized_row_groups=True,
                    )
                    # Read from the data, so an empty layer has none: a feed's
                    # header-only shapes.txt gives shape lines without a line.
                    # The importer's own word stands in.
                    geometry_type = info.get("geometry_type") or extracted.geometry_type
                    # Prebuilt tiles, as any imported layer gets: simplified
                    # and thinned at low zoom. Cut on the fly instead, a
                    # region's worth of a city's shape lines runs to several
                    # MB a tile, which the map holds in memory and on the GPU.
                    if extracted.layer_type == "feature" and info.get("geometry_type"):
                        self._generate_pmtiles(
                            user_id=user_id,
                            layer_id=layer_id,
                            table_name=info["table_name"],
                            geometry_column=info.get("geometry_column", "geometry"),
                        )

                    # The role's contract as per-column metadata: which columns
                    # are computed and by what formula, which the bundle owns,
                    # which take a vocabulary, and what a blank one defaults to.
                    # Projected from the spec by `role_field_config`, so a
                    # filtered copy and a backfill produce the same blob.
                    role_spec = get_spec(bundle_type).role(extracted.role)
                    field_config = role_field_config(role_spec)

                    # The DDL half of the same contract: a computed column has
                    # to exist on the table and hold a value, filled from the
                    # kind's own SQL so it matches what a later recompute
                    # produces.
                    #
                    # An importer's writer may already declare the column (to
                    # place it sensibly and fix its width) and fill it with the
                    # same expression. Where it has, nothing is recomputed: a
                    # DuckLake UPDATE rewrites every row of the table, which on
                    # a city-scale edges layer costs more than the whole import.
                    computed = role_computed_columns(role_spec)
                    if computed:
                        table = self.get_layer_table_path(layer_id)
                        existing = {
                            row[0]
                            for row in self.duckdb_con.execute(
                                f"SELECT column_name FROM (DESCRIBE {table})"
                            ).fetchall()
                        }
                        for column, kind in computed.items():
                            if column not in existing:
                                self.duckdb_con.execute(
                                    f"ALTER TABLE {table} ADD COLUMN "
                                    f"{sql_identifier(column)} {kind.duckdb_type}"
                                )
                                unfilled = True
                            else:
                                # Declared but possibly not filled. One null is
                                # enough to decide, so stop at the first.
                                unfilled = bool(
                                    self.duckdb_con.execute(
                                        f"SELECT 1 FROM {table} "
                                        f"WHERE {sql_identifier(column)} IS NULL LIMIT 1"
                                    ).fetchone()
                                )
                            if unfilled:
                                self.duckdb_con.execute(
                                    f"UPDATE {table} SET {sql_identifier(column)} = "
                                    f"{kind.compute_sql()}"
                                )

                    layer_name = (
                        f"{bundle_name} {extracted.name}"
                        if bundle_name
                        else extracted.name
                    )
                    await db.create_layer(
                        layer_id=layer_id,
                        user_id=user_id,
                        folder_id=folder_id,
                        name=layer_name,
                        layer_type=extracted.layer_type,
                        feature_layer_type=(
                            "standard" if extracted.layer_type == "feature" else None
                        ),
                        geometry_type=geometry_type,
                        extent_wkt=info.get("extent_wkt"),
                        feature_count=info.get("feature_count", 0),
                        size=info.get("size", 0),
                        # Stated rather than left to `create_layer`, which
                        # gives each layer its own colour: a bundle's members
                        # are one dataset and should not arrive in two
                        # unrelated colours.
                        style=bundle_role_style(
                            bundle_type,
                            extracted.role,
                            normalize_geometry_type(geometry_type),
                            seed=layer_id,
                        ),
                    )
                    if field_config:
                        await db.set_layer_field_config(layer_id, field_config)
                    await db.add_layer_to_bundle(
                        bundle_id=bundle_id, layer_id=layer_id, role=extracted.role
                    )

                    stages.done(
                        f"Layer {i + 1}/{len(layers)} '{extracted.role}'",
                        f"{info.get('feature_count', 0)} features",
                    )
                    imported.append(
                        ImportedLayer(
                            role=extracted.role,
                            layer_id=layer_id,
                            name=layer_name,
                            layer_type=extracted.layer_type,
                            geometry_type=geometry_type,
                            feature_count=info.get("feature_count", 0),
                        )
                    )
                    # Each CREATE TABLE is its own DuckLake commit, and the
                    # catalog cache grows with them; recycling every few dozen
                    # layers bounds it. Not after each: a reopened connection
                    # loads DuckDB's extensions again, about a second, which a
                    # GTFS bundle's sixteen layers paid in full for a cache that
                    # grows by little over them.
                    if (i + 1) % RECYCLE_EVERY_LAYERS == 0:
                        self.recycle_duckdb_connection()
            except Exception:
                await self._cleanup_layers(db, user_id, created_layer_ids)
                raise
        return imported

    async def _add_bundle_to_project(
        self,
        db: ToolDatabaseService,
        *,
        project_id: str,
        bundle_id: str,
        bundle_type: "BundleTypeName | str",
        imported: List[ImportedLayer],
    ) -> None:
        """Place the freshly-imported member layers into a locked bundle-backed
        group in the given project (the upload-from-within-a-project flow).

        The group goes on top of what the project already holds, with its
        members directly beneath it, so the bundle arrives as one block instead
        of scattering through the panel — and in the same place a bundle added
        to a project by hand arrives.

        Each project layer gets the same default style the member layer was
        created with, so it matches adding the bundle to a project manually."""
        bundle_name = await db.get_bundle_name(bundle_id) or "Bundle"
        group_id, group_order = await db.create_bundle_project_group(
            project_id=project_id,
            bundle_id=bundle_id,
            name=bundle_name,
            # Room for the header plus every member, made before any of them
            # is written.
            member_count=len(imported),
        )
        # Points before lines before polygons, so a node is not buried under
        # the edges it joins. Stable, so members of one geometry keep the
        # order the spec lists their roles in.
        placed = sorted(
            imported,
            key=lambda layer: member_draw_rank(
                normalize_geometry_type(layer.geometry_type)
            ),
        )
        try:
            for position, layer in enumerate(placed):
                await db.add_to_project(
                    layer_id=layer.layer_id,
                    project_id=project_id,
                    name=layer.name,
                    group_id=group_id,
                    # Directly below the group header, in import order. Without an
                    # explicit position every member lands on 0 and they tie.
                    order=group_order + 1 + position,
                )
        except Exception:
            # Roll back the partially-populated group (cascades its links) so a
            # failure never leaves a half-filled locked bundle group behind.
            await db.delete_layer_project_group(group_id)
            raise
        logger.info(
            "Added bundle %s to project %s (%d member layers)",
            bundle_id,
            project_id,
            len(imported),
        )

    async def _ready_with_build_pending(
        self, db: ToolDatabaseService, *, bundle_id: str, spec: Any
    ) -> None:
        """Mark the bundle ready, its artifacts building.

        Building first, so the bundle never reads as one to route on, nor as
        one with nothing to build: the artifacts' state is what keeps the
        routing tools off it until the build job has published them.
        """
        for kind in spec.artifacts:
            await db.create_artifact(
                bundle_id=bundle_id,
                kind=kind,
                build_status=BundleArtifactBuildStatus.building,
            )
        await db.update_bundle_status(bundle_id=bundle_id, status=BundleStatus.ready)

    async def _start_artifact_build(
        self, db: ToolDatabaseService, *, bundle_id: str, spec: Any, user_id: str
    ) -> Optional[str]:
        """Queue the build of the bundle's artifacts as a job of its own.

        Its own job, so it starts from a fresh process: nothing the ingest
        held (memory, its DuckDB connection) carries into the build, and a
        failed build is retried with the bundle's Update instead of a new
        import. Returns the job's id, or None when there is nothing to build
        or the job could not be queued.
        """
        if not spec.artifacts:
            return None
        try:
            return _queue_artifact_build(bundle_id=bundle_id, user_id=user_id)
        except Exception as e:  # noqa: BLE001 - the layers are there
            # Failed, not building: a build nobody started would otherwise
            # be promised for good, and failed is what offers the rebuild.
            logger.warning(
                "Bundle %s created but its build not started: %s", bundle_id, e
            )
            await db.mark_bundle_artifacts_failed(bundle_id)
            return None

    async def create_bundle_from_layers(
        self,
        db: ToolDatabaseService,
        *,
        bundle_type: "BundleTypeName | str",
        name: str,
        dataset_metadata: Dict[str, Any],
        layers: List[ExtractedLayer],
        user_id: str,
        folder_id: str,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """A bundle from member layers a job wrote itself (a cut of GOAT's own
        networks): created and ingested as an import is, added to
        ``project_id``, and its artifacts left to a build job of their own. The
        layers' files must exist until this returns.

        The bundle is ready, and in the project, once its layers are: the
        artifacts' build (a timetable, a graph, the stops' links to the streets)
        takes as long again, and nothing about the layers waits on it. Until it
        is done the artifacts read as building, which is what keeps the routing
        tools off the bundle; a failed build leaves them failed, and the bundle
        offers a rebuild.

        A failed ingest rolls the bundle back. Adding it to the project is
        best-effort: the bundle is complete without it."""
        spec = get_spec(bundle_type)
        if spec.artifacts and not spec.artifacts_build_from_layers:
            raise ValueError(
                f"A '{spec.type.value}' bundle's artifacts are built from its "
                "source, not its layers."
            )
        bundle_id = str(uuid4())
        await db.create_bundle(
            bundle_id=bundle_id,
            user_id=user_id,
            folder_id=folder_id,
            name=name,
            bundle_type=bundle_type,
            status=BundleStatus.processing,
            dataset_metadata=dataset_metadata,
        )
        imported: List[ImportedLayer] = []
        try:
            # The import's own ingestion: it drops what a failing layer
            # created, bounds DuckDB and fills computed columns.
            imported = await self._ingest_layers(
                db,
                source_path="",
                bundle_type=bundle_type,
                user_id=user_id,
                folder_id=folder_id,
                bundle_id=bundle_id,
                layers=layers,
            )
            await self._ready_with_build_pending(db, bundle_id=bundle_id, spec=spec)
        except Exception:
            await self._rollback_bundle(
                db, user_id=user_id, bundle_id=bundle_id, imported=imported
            )
            raise

        type_value = getattr(bundle_type, "value", bundle_type)
        if project_id:
            try:
                await self._add_bundle_to_project(
                    db,
                    project_id=project_id,
                    bundle_id=bundle_id,
                    bundle_type=type_value,
                    imported=imported,
                )
            except Exception as e:  # noqa: BLE001 - the bundle matters more
                logger.warning(
                    "Bundle %s created but not added to project %s: %s",
                    bundle_id,
                    project_id,
                    e,
                )
        build_job_id = await self._start_artifact_build(
            db, bundle_id=bundle_id, spec=spec, user_id=user_id
        )
        return {
            "bundle_id": bundle_id,
            "bundle_type": type_value,
            "layers": [layer.model_dump() for layer in imported],
            "artifact_build_job_id": build_job_id,
        }

    async def ingest_into_bundle(
        self,
        *,
        bundle_id: str,
        source_path: str,
        bundle_type: "BundleTypeName | str",
        user_id: str,
        folder_id: str,
        project_id: Optional[str] = None,
    ) -> BundleImportResult:
        """Validate the source, ingest it into an ALREADY-CREATED bundle (member
        layers), then flip the bundle's terminal status.

        Two steps, as a network cut is: this job ingests and marks the bundle
        ready, its artifacts building, and queues their build as a job of its
        own (`_start_artifact_build`). A failed build leaves the bundle with
        failed artifacts, which the bundle offers to rebuild, rather than
        deleting an import whose layers are fine. Only a type whose artifacts
        are built from the uploaded source, which is not kept, builds here.

        When ``project_id`` is given (upload from within a project), the bundle
        is also added to that project as a locked bundle-backed group.

        This runs as the Windmill job kicked off by core's import endpoint (core
        created the shell as ``processing``). Because the job completes
        disconnected from any core request, the terminal status transition
        (``ready``/``failed``) is written here."""
        assert self.settings is not None, "init_from_env()/init() must run first"

        type_value = BundleTypeName(bundle_type).value
        spec = get_spec(bundle_type)
        build_here = bool(spec.artifacts) and not spec.artifacts_build_from_layers
        pool = await self.get_postgres_pool()
        db = ToolDatabaseService(pool, schema=self.settings.customer_schema)
        imported: List[ImportedLayer] = []
        try:
            # Both ids arrive as tool inputs and the processes service
            # authorizes no id before dispatch, so core being the only caller
            # today is not a guarantee. Outside the inner try on purpose: a
            # refused job must not reach the rollback below, which deletes the
            # bundle — removing one the caller was just told they may not touch
            # would be worse than the unchecked ingest.
            await authorize_bundle_ingest(
                db, user_id=user_id, bundle_id=bundle_id, folder_id=folder_id
            )
            try:
                # Validated here rather than by core: an upload's problems have
                # to reach the person who uploaded it, and only a job's failure
                # is reported back — an error raised in the request that created
                # the shell is never shown. Inside the inner try, so a refusal
                # rolls the shell back like any other failed import rather than
                # leaving a bundle holding nothing.
                run = _Stages("Import")
                validation = get_importer(bundle_type).validate(source_path)
                if not validation.valid:
                    raise BundleValidationError(validation)
                run.done("Validate", type_value)
                imported = await self._ingest_layers(
                    db,
                    source_path=source_path,
                    bundle_type=bundle_type,
                    user_id=user_id,
                    folder_id=folder_id,
                    bundle_id=bundle_id,
                )
                run.done("Ingest", f"{len(imported)} member layer(s)")
                await db.update_bundle_metadata(
                    bundle_id=bundle_id,
                    metadata=get_importer(bundle_type)
                    .extract_metadata(source_path)
                    .stated(),
                )
                run.done("Metadata")
                if build_here:
                    # The source is gone once this job ends, so the build
                    # cannot wait for a job of its own.
                    await self.build_and_store_artifacts(
                        db,
                        bundle_id=bundle_id,
                        bundle_type=bundle_type,
                        source_path=source_path,
                        user_id=user_id,
                        members=_as_members(imported),
                    )
                    run.done("Artifacts")
                    await db.update_bundle_status(
                        bundle_id=bundle_id, status=BundleStatus.ready
                    )
                else:
                    await self._ready_with_build_pending(
                        db, bundle_id=bundle_id, spec=spec
                    )
            except Exception:
                await self._rollback_bundle(
                    db, user_id=user_id, bundle_id=bundle_id, imported=imported
                )
                raise
            # Add to the originating project (best-effort: the bundle is a valid,
            # ready import even if the project association fails).
            if project_id:
                try:
                    await self._add_bundle_to_project(
                        db,
                        project_id=project_id,
                        bundle_id=bundle_id,
                        bundle_type=type_value,
                        imported=imported,
                    )
                except Exception:
                    logger.exception(
                        "Bundle %s imported but could not be added to project %s",
                        bundle_id,
                        project_id,
                    )
                else:
                    run.done("Project attach")
            build_job_id = None
            if not build_here:
                build_job_id = await self._start_artifact_build(
                    db, bundle_id=bundle_id, spec=spec, user_id=user_id
                )
                run.done("Build queued", build_job_id or "not started")
            # The peak is the number that matters on the way out: an import that
            # survived but came close is the one the next slightly larger upload
            # gets killed for.
            run.total()
            return BundleImportResult(
                bundle_id=bundle_id,
                bundle_type=type_value,
                layers=imported,
                artifact_build_job_id=build_job_id,
            )
        finally:
            await pool.close()
            self.cleanup()
