"""BundleExport Tool - download a bundle in its source format.

A bundle keeps no copy of the file it was imported from: its member layers are
the data, and editors change them in place. So a download is written from those
layers by the bundle type's exporter (``goatlib.bundles.exporters``), and what
comes out is the bundle as it is saved now, edits included, rather than what
was once uploaded. This tool is the type-agnostic part: who may download, one
consistent read of the layers, packaging, upload. A type with no exporter has
no download.

The archive is uploaded to S3 and a presigned download URL is returned.

Usage:
    from goatlib.tools.bundle_export import BundleExportParams, main

    result = main(BundleExportParams(
        user_id="...",
        source_bundle_id="...",
    ))
"""

import asyncio
import logging
import os
import re
import shutil
import tempfile
import unicodedata
from datetime import datetime
from typing import Dict, List, Self
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from goatlib.analysis.schemas.ui import SECTION_INPUT, ui_field, ui_sections
from goatlib.bundles.artifacts.build_mixin import BundleArtifactBuildMixin
from goatlib.bundles.exporters import get_exporter
from goatlib.tools.authz import authorize_bundle_export
from goatlib.tools.base import SimpleToolRunner
from goatlib.tools.db import ToolDatabaseService
from goatlib.tools.schemas import ToolInputBase

logger = logging.getLogger(__name__)

# The download link is valid for a day, like every other export's.
_URL_EXPIRY_SECONDS = 86400


def export_file_name(bundle_name: str, export_format: str) -> str:
    """The archive's name, from the bundle's and the format's.

    The bundle's name is the user's text and goes into a file name and an S3
    key, so everything a file system or a URL reads as structure is replaced.
    Letters of any script stay: a feed called "München" downloads as that.
    """
    name = unicodedata.normalize("NFC", bundle_name or "")
    name = re.sub(r"[^\w.\- ]+", "_", name).strip(" ._")
    name = re.sub(r"\s+", "_", name)[:100]
    return f"{name or 'bundle'}_{export_format}.zip"


def _ascii(file_name: str) -> str:
    """``file_name`` in plain ASCII, for the places that take nothing else."""
    folded = unicodedata.normalize("NFKD", file_name)
    return folded.encode("ascii", "ignore").decode("ascii") or "bundle.zip"


class BundleExportParams(ToolInputBase):
    """Parameters for BundleExport tool."""

    model_config = ConfigDict(json_schema_extra=ui_sections(SECTION_INPUT))

    # `source_bundle_id`, not `bundle_id`: the processes service checks a
    # field by its name, and this one is a bundle that is only read.
    source_bundle_id: str = Field(
        ...,
        description="Bundle to download in its source format",
        json_schema_extra=ui_field(
            section="input",
            field_order=1,
        ),
    )
    # user_id inherited from ToolInputBase


class BundleExportOutput(BaseModel):
    """Output schema for BundleExport tool.

    Does not inherit from ToolOutputBase: this tool produces no layer.
    """

    bundle_id: str
    s3_key: str | None = None
    download_url: str | None = None
    file_name: str | None = None
    file_size_bytes: int | None = None
    files: list[str] = Field(default_factory=list)
    format: str | None = None
    error: str | None = None
    # Windmill job labels - returned at runtime for job tracking
    wm_labels: list[str] = Field(default_factory=list)


class BundleExportRunner(BundleArtifactBuildMixin, SimpleToolRunner):
    """Runner for BundleExport tool."""

    def run(self: Self, params: BundleExportParams) -> dict:
        """Write the bundle's member layers out in its source format."""
        if self.settings is None:
            raise RuntimeError("Settings not initialized. Call init_from_env() first.")
        return asyncio.get_event_loop().run_until_complete(self._run(params))

    def _export_snapshot(
        self: Self, *, user_id: str, members: List[Dict], workdir: str
    ) -> Dict[str, str]:
        """The member layers as they stand at one moment.

        A save in an editor rewrites several layers in one transaction (the
        Explorer's trips and stop times, a street network's edges and nodes).
        Reading them inside one transaction here gives every file the same
        side of such a save, so a download can never hold half of one.
        """
        con = self.duckdb_con
        con.execute("BEGIN")
        try:
            return self.export_member_layers(
                user_id=user_id, members=members, workdir=workdir
            )
        finally:
            con.execute("ROLLBACK")

    def _upload_to_s3(self: Self, zip_path: str, user_id: str, file_name: str) -> str:
        """Upload the archive to the user's exports and return its S3 key."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        stem = _ascii(file_name).removesuffix(".zip")
        s3_key = f"users/{user_id}/exports/{stem}_{timestamp}.zip"
        with open(zip_path, "rb") as f:
            self.s3_client.upload_fileobj(
                f,
                self.settings.s3_bucket_name,
                s3_key,
                ExtraArgs={"ContentType": "application/zip"},
            )
        return s3_key

    def _generate_presigned_url(self: Self, s3_key: str, file_name: str) -> str:
        """Presigned download URL that saves under ``file_name``.

        Signed by the public client: the URL is opened by a browser, outside
        the cluster. The name is given twice, as HTTP asks for one outside
        ASCII: plain for a client that reads only that, and encoded for the
        rest.
        """
        disposition = (
            f'attachment; filename="{_ascii(file_name)}"; '
            f"filename*=UTF-8''{quote(file_name)}"
        )
        return self.s3_public_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.settings.s3_bucket_name,
                "Key": s3_key,
                "ResponseContentDisposition": disposition,
            },
            ExpiresIn=_URL_EXPIRY_SECONDS,
        )

    async def _run(self: Self, params: BundleExportParams) -> dict:
        wm_labels: list[str] = []
        if params.triggered_by_email:
            wm_labels.append(params.triggered_by_email)

        bundle_id = params.source_bundle_id
        output = BundleExportOutput(bundle_id=bundle_id, wm_labels=wm_labels)

        # SimpleToolRunner carries no database service, so build one the way
        # the import runner does.
        pool = await self.get_postgres_pool()
        db = ToolDatabaseService(pool, schema=self.settings.customer_schema)

        export_dir = None
        try:
            # Before anything is read: the id arrives as a tool input, and a
            # download hands the whole bundle to whoever asked.
            await authorize_bundle_export(
                db, user_id=params.user_id, bundle_id=bundle_id
            )

            bundle = await db.get_bundle(bundle_id)
            exporter = get_exporter(bundle["bundle_type"])
            if exporter is None:
                raise ValueError(
                    f"A '{bundle['bundle_type']}' bundle cannot be downloaded "
                    "yet: there is no format to write it in."
                )
            output.format = exporter.format
            members = await db.list_bundle_layers(bundle_id)
            if not members:
                raise ValueError(
                    "This bundle holds no member layers, so there is nothing to "
                    "download. Import the source again."
                )
            file_name = export_file_name(
                await db.get_bundle_name(bundle_id), exporter.format
            )

            export_dir = tempfile.mkdtemp(prefix="goat_bundle_export_")
            layers_dir = os.path.join(export_dir, "layers")
            out_dir = os.path.join(export_dir, "out")
            os.makedirs(layers_dir)
            os.makedirs(out_dir)

            layer_paths = self._export_snapshot(
                user_id=str(bundle["user_id"]), members=members, workdir=layers_dir
            )
            files = exporter.write(layer_paths, out_dir)
            if not files:
                raise ValueError(
                    "None of this bundle's member layers is a file of its "
                    "format, so there is nothing to download."
                )
            # The data is on disk twice now; a large bundle should not be there
            # a third time while it is packed.
            shutil.rmtree(layers_dir, ignore_errors=True)

            zip_path = os.path.join(export_dir, "export.zip")
            exporter.package(out_dir, files, zip_path)
            output.files = files
            output.file_size_bytes = os.path.getsize(zip_path)

            output.s3_key = self._upload_to_s3(zip_path, params.user_id, file_name)
            output.download_url = self._generate_presigned_url(output.s3_key, file_name)
            output.file_name = file_name

            logger.info(
                "Bundle %s exported as %s: %d file(s), %d bytes, s3_key=%s",
                bundle_id,
                exporter.format,
                len(files),
                output.file_size_bytes,
                output.s3_key,
            )
        except Exception as e:
            output.error = str(e)
            logger.error("Bundle export failed for %s: %s", bundle_id, e)
            raise
        finally:
            if export_dir:
                shutil.rmtree(export_dir, ignore_errors=True)
            self.cleanup()

        return output.model_dump()


def main(params: BundleExportParams) -> dict:
    """Windmill entry point for BundleExport."""
    runner = BundleExportRunner()
    runner.init_from_env()
    return runner.run(params)
