"""GTFS exporter: a GTFS bundle's member layers written back out as a feed.

One writer for every way a feed leaves its layers: the GTFS download, and the
timetable rebuild, which compiles the feed it writes. So a feed that downloads
is exactly the feed the bundle routes on.
"""

import logging
import os
from typing import Dict, List

from goatlib.bundles.exporters.base import BundleExporter, register_exporter
from goatlib.io.bbox_columns import is_bbox_struct
from goatlib.models.bundle import BundleTypeName, get_spec

logger = logging.getLogger(__name__)

#: Columns the import adds to a member that has a geometry, dropped when the
#: feed is written back out. `geometry` is derived from columns that are still
#: there; `OGC_FID` and `bbox` were added by the GeoJSON path older imports took,
#: and renamed copies of `bbox` (`bbox_1`, ...) go the same way whatever their
#: name. A layer without a geometry is written with every column it holds.
_IMPORT_COLUMNS = frozenset({"geometry", "OGC_FID", "bbox"})


def write_gtfs_feed(layer_paths: Dict[str, str], feed_dir: str) -> List[str]:
    """Write the member layers back out as a GTFS feed. Returns the files made.

    The import kept the feed's own columns, typed where the GTFS reference
    types them (``gtfs_schema``), so writing them back is a round trip of the
    values: dates go back to ``YYYYMMDD`` and times to ``HH:MM:SS`` (see
    ``gtfs_text``), and a column still stored as text — a bundle imported
    before typing — goes back as it is. What is left out is only what the
    import added: the geometry next to a stop's own coordinates, and the shape
    lines, which are a drawing of the shape points rather than a file. Members
    the spec does not name are files the feed brought beyond it and go back
    under their own name.

    A GTFS file whose layer lacks a column that file requires is not written:
    a bundle imported before shapes were kept point by point holds only lines,
    and a `shapes.txt` of bare ids would be a broken file rather than a missing
    one.
    """
    import duckdb

    from goatlib.bundles.importers.pt_network.gtfs import (
        _GTFS_FILE,
        _REQUIRED_COLUMNS,
    )
    from goatlib.bundles.importers.pt_network.gtfs_schema import gtfs_text

    spec = get_spec(BundleTypeName.pt_network_gtfs)
    written: List[str] = []
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial")
        for role, path in sorted(layer_paths.items()):
            role_spec = spec.role(role)
            if role_spec is not None and role_spec.derived_from:
                continue
            filename = _GTFS_FILE.get(role) or (
                os.path.basename(role) if role and role.endswith(".txt") else None
            )
            if not filename:
                # A member that is not a file of the feed. Nothing to write.
                continue
            described = con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{path}')"
            ).fetchall()
            has_geometry = any("GEOMETRY" in str(row[1]).upper() for row in described)
            kept = [
                (row[0], str(row[1]))
                for row in described
                if not (
                    has_geometry
                    and (row[0] in _IMPORT_COLUMNS or is_bbox_struct(str(row[1])))
                )
            ]
            columns = [name for name, _ in kept]
            if not columns:
                continue
            absent = _REQUIRED_COLUMNS.get(role, set()) - set(columns)
            if absent:
                logger.warning(
                    "Not writing %s: its layer lacks %s (imported before the "
                    "file was kept whole); re-import the feed to restore it",
                    filename,
                    ", ".join(sorted(absent)),
                )
                continue
            select = ", ".join(gtfs_text(name, sql_type) for name, sql_type in kept)
            out = os.path.join(feed_dir, filename)
            con.execute(
                f"COPY (SELECT {select} FROM read_parquet('{path}')) "
                f"TO '{out}' (FORMAT CSV, HEADER, QUOTE '\"')"
            )
            written.append(filename)
    finally:
        con.close()
    return written


class GtfsExporter(BundleExporter):
    """Writes a ``pt_network_gtfs`` bundle as a GTFS feed."""

    bundle_type = BundleTypeName.pt_network_gtfs
    format = "gtfs"

    def write(self, layer_paths: Dict[str, str], out_dir: str) -> List[str]:
        return write_gtfs_feed(layer_paths, out_dir)


register_exporter(GtfsExporter())
