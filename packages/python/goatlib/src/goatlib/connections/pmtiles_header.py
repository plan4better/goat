"""The header of a PMTiles v3 file, read with the standard library.

The header is the file's first 127 bytes; the adapter reads the first
``PMTILES_HEADER_BYTES`` (one range read, which usually holds the root
directory and the metadata as well), then the metadata by a second range read
of at most ``PMTILES_METADATA_MAX`` bytes. Directories and tiles are geoapi's
business (its gateway reads them with the ``pmtiles`` package), so nothing
here reads past the header. Layout: the PMTiles v3 specification, all
numbers little-endian.
"""

import math
import struct
from dataclasses import dataclass

from goatlib.connections.model import ServiceRefused
from goatlib.connections.ogc import Bbox

# The first range read of a PMTiles file, and the most bytes its metadata may
# hold (the second range read).
PMTILES_HEADER_BYTES = 16384
PMTILES_METADATA_MAX = 2**20

HEADER_LENGTH = 127
MAGIC = b"PMTiles"
SPEC_VERSION = 3

# Compression codes (internal and tile compression) and tile types.
COMPRESSION_UNKNOWN = 0
COMPRESSION_NONE = 1
COMPRESSION_GZIP = 2
TILE_TYPE_MVT = 1

# Magic, version, root, metadata, leaf directories and tile data (offset and
# length each), three counts, clustered, internal and tile compression, tile
# type, min and max zoom, bounds (E7), centre zoom, centre (E7).
_HEADER = struct.Struct("<7sB11Q6B4iB2i")


@dataclass(frozen=True)
class PmtilesHeader:
    spec_version: int
    root_offset: int
    root_length: int
    metadata_offset: int
    metadata_length: int
    leaf_offset: int
    leaf_length: int
    tile_data_offset: int
    tile_data_length: int
    internal_compression: int
    tile_compression: int
    tile_type: int
    min_zoom: int
    max_zoom: int
    # WGS84 west, south, east, north; None when the header names no area.
    bounds: Bbox | None
    # Longitude, latitude; None when outside WGS84.
    center: tuple[float, float] | None
    center_zoom: int

    @property
    def is_mvt(self) -> bool:
        """Whether the tiles are Mapbox Vector Tiles."""
        return self.tile_type == TILE_TYPE_MVT


def _point(lon_e7: int, lat_e7: int) -> tuple[float, float] | None:
    lon, lat = lon_e7 / 1e7, lat_e7 / 1e7
    if not (math.isfinite(lon) and math.isfinite(lat)):
        return None
    if abs(lon) > 180 or abs(lat) > 90:
        return None
    return lon, lat


def bbox_or_none(west: float, south: float, east: float, north: float) -> Bbox | None:
    """West, south, east and north as a box when finite, inside the WGS84
    ranges, south below north and west not equal to east (west may lie east
    of east, across the antimeridian); else None. The one rule for the
    bounds of a PMTiles header and a TileJSON."""
    values = (west, south, east, north)
    if not all(math.isfinite(value) for value in values):
        return None
    if max(abs(west), abs(east)) > 180 or max(abs(south), abs(north)) > 90:
        return None
    if south >= north or west == east:
        return None
    return values


def _bounds(values: tuple[int, int, int, int]) -> Bbox | None:
    west, south, east, north = (value / 1e7 for value in values)
    return bbox_or_none(west, south, east, north)


def read_pmtiles_header(data: bytes) -> PmtilesHeader:
    """The header of the PMTiles file whose first bytes are ``data``; only the
    first ``HEADER_LENGTH`` are read, so a body holding more (a server that
    answers a range read with the whole file) reads the same.

    ``ServiceRefused("unrecognised")`` for fewer bytes, another magic number
    or a spec version other than 3. A tile type other than MVT is read, not
    refused: the adapter lists the file refused (``format``)."""
    if len(data) < HEADER_LENGTH or data[: len(MAGIC)] != MAGIC:
        raise ServiceRefused("unrecognised")
    fields = _HEADER.unpack_from(data)
    if fields[1] != SPEC_VERSION:
        raise ServiceRefused("unrecognised")
    (
        root_offset,
        root_length,
        metadata_offset,
        metadata_length,
        leaf_offset,
        leaf_length,
        tile_data_offset,
        tile_data_length,
    ) = fields[2:10]
    _clustered, internal, tile_compression, tile_type, min_zoom, max_zoom = fields[
        13:19
    ]
    return PmtilesHeader(
        spec_version=fields[1],
        root_offset=root_offset,
        root_length=root_length,
        metadata_offset=metadata_offset,
        metadata_length=metadata_length,
        leaf_offset=leaf_offset,
        leaf_length=leaf_length,
        tile_data_offset=tile_data_offset,
        tile_data_length=tile_data_length,
        internal_compression=internal,
        tile_compression=tile_compression,
        tile_type=tile_type,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        bounds=_bounds(fields[19:23]),
        center=_point(fields[24], fields[25]),
        center_zoom=fields[23],
    )
