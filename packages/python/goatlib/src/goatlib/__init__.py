"""
goatlib — Core geospatial analytics and I/O library used in the GOAT platform.
"""

import os
from importlib.metadata import version

# DuckDB's spatial extension reads a file through GDAL's Arrow stream. The
# GeoPackage driver's own stream, in the GDAL the extension bundles, crashes
# the process now and then when several processes read GeoPackages at the
# same time; GDAL's generic stream reads the same rows. GDAL reads this from
# the environment at each read, so it holds for every DuckDB connection of the
# process.
os.environ.setdefault("OGR_GPKG_STREAM_BASE_IMPL", "YES")

try:
    __version__ = version("goatlib")
except Exception:
    __version__ = "0.0.0-dev"
