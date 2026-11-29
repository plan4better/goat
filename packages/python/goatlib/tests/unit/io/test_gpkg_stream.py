"""A GeoPackage is read through GDAL's generic Arrow stream.

DuckDB's spatial extension reads a file through GDAL's Arrow stream. The
GeoPackage driver's own stream, in the GDAL the extension bundles, crashes the
process now and then when several processes read GeoPackages at the same time
(as the goatlib CI job's xdist workers do). goatlib sets GDAL's
`OGR_GPKG_STREAM_BASE_IMPL` on import, so every read takes the generic stream,
unless the environment already names a value.
"""

import os
import subprocess
import sys

import pytest

READ_IT = "import os, goatlib; print(os.environ.get('OGR_GPKG_STREAM_BASE_IMPL'))"


def _import_goatlib(env: dict[str, str]) -> str:
    return subprocess.run(
        [sys.executable, "-c", READ_IT],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_importing_goatlib_sets_the_generic_stream_option() -> None:
    env = {k: v for k, v in os.environ.items() if k != "OGR_GPKG_STREAM_BASE_IMPL"}
    assert _import_goatlib(env) == "YES"


@pytest.mark.parametrize("value", ["NO", "YES"])
def test_a_value_the_environment_names_is_kept(value: str) -> None:
    assert _import_goatlib({**os.environ, "OGR_GPKG_STREAM_BASE_IMPL": value}) == value
