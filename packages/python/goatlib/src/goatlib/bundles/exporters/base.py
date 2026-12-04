"""Generic bundle export framework.

The way back out of a bundle: an exporter turns a bundle's member layers into
the files of its source format, the mirror of an importer turning that format
into layers. The layers are the bundle, edits included, and the upload is not
kept, so an export is written from them rather than handed back.

Register one exporter per ``BundleTypeName`` and the export tool stays
type-agnostic: it reads the member layers, asks the type's exporter for the
files and packages them. A type with no exporter has no download.
"""

import os
import zipfile
from abc import ABC, abstractmethod
from typing import Dict, List, Optional

from goatlib.models.bundle import BundleTypeName, BundleTypeSpec, get_spec


class BundleExporter(ABC):
    """Base class for per-type exporters."""

    #: The bundle type this exporter handles.
    bundle_type: BundleTypeName
    #: Short name of the format written, used in the file name ("gtfs").
    format: str

    @property
    def spec(self) -> BundleTypeSpec:
        return get_spec(self.bundle_type)

    @abstractmethod
    def write(self, layer_paths: Dict[str, str], out_dir: str) -> List[str]:
        """Write the format's files into ``out_dir`` from the member layers
        (role -> local parquet). Returns the names of the files written."""

    def package(self, out_dir: str, files: List[str], archive_path: str) -> None:
        """Pack the written files into the download.

        A zip with the files at its root by default: what the formats GOAT
        imports expect, so a download can be imported again as it is.
        """
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in files:
                archive.write(os.path.join(out_dir, name), name)


_REGISTRY: Dict[BundleTypeName, BundleExporter] = {}


def register_exporter(exporter: BundleExporter) -> BundleExporter:
    _REGISTRY[exporter.bundle_type] = exporter
    return exporter


def get_exporter(bundle_type: "BundleTypeName | str") -> Optional[BundleExporter]:
    """The exporter for a bundle type, or None when the type has no download."""
    try:
        key = BundleTypeName(bundle_type)
    except ValueError:
        return None
    return _REGISTRY.get(key)
