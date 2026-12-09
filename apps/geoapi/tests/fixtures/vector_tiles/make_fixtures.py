"""Makes the PMTiles file the gateway's vector tile tests serve by byte
range, with the repository's own tiler (manby, goatlib's ``full`` extra) and
the ``pmtiles`` package.

Two layers inside the zoom 14 tile 14/8530/5539: ``buildings`` (a grid of
small polygons, one ``height`` field) and ``roads`` (lines, ``name``), tiled
from zoom 0 to 14 into one PMTiles v3 file, ``basiskarte.pmtiles``. The whole
file is kept (a few KiB): the tests answer range reads from it as a file
server does. Its header, root directory and metadata lie inside the first
16384 bytes, the first range the gateway reads.

manby runs in a temporary directory under its bare name, so the metadata's
``generator_options`` names no local path. Run from the repository root:
    uv run --no-sync python apps/geoapi/tests/fixtures/vector_tiles/make_fixtures.py
"""

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pmtiles.reader import MmapSource, Reader

HERE = Path(__file__).parent
TILE = (14, 8530, 5539)
HEAD_BYTES = 16384


def tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = 2**z

    def lat(row: int) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return (x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y))


def collection(features: list[dict]) -> str:
    return json.dumps({"type": "FeatureCollection", "features": features})


def layers(bounds: tuple[float, float, float, float]) -> dict[str, str]:
    west, south, east, north = bounds
    # A margin inside the tile, so nothing is clipped onto a neighbour.
    west, east = west + (east - west) * 0.1, east - (east - west) * 0.1
    south, north = south + (north - south) * 0.1, north - (north - south) * 0.1
    step_x, step_y = (east - west) / 8, (north - south) / 8
    buildings = [
        {
            "type": "Feature",
            "properties": {"height": 3 + (i * 7 + j * 3) % 40},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [west + i * step_x, south + j * step_y],
                        [west + (i + 0.6) * step_x, south + j * step_y],
                        [west + (i + 0.6) * step_x, south + (j + 0.6) * step_y],
                        [west + i * step_x, south + (j + 0.6) * step_y],
                        [west + i * step_x, south + j * step_y],
                    ]
                ],
            },
        }
        for i in range(8)
        for j in range(8)
    ]
    roads = [
        {
            "type": "Feature",
            "properties": {"name": f"Strasse {j}"},
            "geometry": {
                "type": "LineString",
                "coordinates": [
                    [west, south + (j + 0.8) * step_y],
                    [east, south + (j + 0.8) * step_y],
                ],
            },
        }
        for j in range(8)
    ]
    return {"buildings": collection(buildings), "roads": collection(roads)}


def build(work: Path) -> Path:
    for name, text in layers(tile_bounds(*TILE)).items():
        (work / f"{name}.geojson").write_text(text)
    manby = shutil.which("manby", path=str(Path(sys.executable).parent))
    if manby is None:
        raise SystemExit("manby not found next to this Python (goatlib's full extra)")
    env = {
        **os.environ,
        "PATH": f"{Path(manby).parent}{os.pathsep}{os.environ['PATH']}",
    }
    subprocess.run(
        [
            "manby",
            "-o",
            "basiskarte.pmtiles",
            "--force",
            "-Z0",
            f"-z{TILE[0]}",
            "-L",
            "buildings:buildings.geojson",
            "-L",
            "roads:roads.geojson",
            "--name=Basiskarte",
            "--attribution=Fixture data",
            "-q",
        ],
        cwd=work,
        env=env,
        check=True,
    )
    return work / "basiskarte.pmtiles"


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = build(Path(directory))
        data = path.read_bytes()
        with path.open("rb") as file:
            reader = Reader(MmapSource(file))
            header = reader.header()
            tile = reader.get(*TILE)
    ends = (
        header["root_offset"] + header["root_length"],
        header["metadata_offset"] + header["metadata_length"],
    )
    if max(ends) > HEAD_BYTES:
        raise SystemExit(f"root or metadata end at {max(ends)}: adjust the data")
    if tile is None:
        raise SystemExit(f"no tile at {TILE}")
    (HERE / "basiskarte.pmtiles").write_bytes(data)
    print(
        f"file {len(data)} bytes, tile compression {header['tile_compression']}, "
        f"tile {TILE} {len(tile)} bytes"
    )


if __name__ == "__main__":
    main()
