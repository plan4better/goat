"""Makes the vector tile fixtures from synthetic data with the repository's
own tiler (manby, goatlib's ``full`` extra) and the ``pmtiles`` package.

Three layers inside the zoom 14 tile around Marienplatz, Munich: ``buildings``
(a grid of small polygons, one ``height`` field), ``roads`` (lines, ``name``
and ``class``) and ``pois`` (points, ``name``), tiled from zoom 0 to 14 into
one PMTiles v3 file. From it:

- basiskarte.pmtiles.head: the file's first 16384 bytes, what the adapter's
  first range read (``#range=0-16383``) gets. The file is larger, so the cut
  holds the header, the root directory and the metadata but not all tiles.
- metadata.json.gz: the metadata as stored, the bytes at
  ``[metadata_offset, metadata_offset + metadata_length)``: what the second
  range read gets.
- sample-z14.mvt: the zoom 14 tile holding all three layers, gzip compressed
  as stored.
- tiles.json: a TileJSON 3.0.0 of the same tileset, its ``vector_layers`` and
  ``tilestats`` from the metadata, in the order buildings, roads, pois, its
  tiles at ``https://t.example.org/basiskarte/{z}/{x}/{y}.pbf``.

manby runs in a temporary directory under its bare name, so the metadata's
``generator_options`` names no local path. Run from the repository root:
    uv run --no-sync python packages/python/goatlib/tests/fixtures/connections/vector_tiles/make_fixtures.py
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
ZOOM = 14
HEAD_BYTES = 16384
CENTRE = (11.5761, 48.1374)


def tile_of(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2**z
    x = math.floor((lon + 180) / 360 * n)
    y = math.floor((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def tile_bounds(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    n = 2**z

    def lat(row: int) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return (x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y))


def collection(features: list[dict]) -> str:
    return json.dumps({"type": "FeatureCollection", "features": features})


def layers(bounds: tuple[float, float, float, float]) -> dict[str, str]:
    west, south, east, north = bounds
    # A margin inside the tile, so nothing is clipped onto a neighbour.
    west, east = west + (east - west) * 0.05, east - (east - west) * 0.05
    south, north = south + (north - south) * 0.05, north - (north - south) * 0.05
    step_x, step_y = (east - west) / 30, (north - south) / 30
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
        for i in range(30)
        for j in range(30)
    ]
    roads = [
        {
            "type": "Feature",
            "properties": {"name": f"Strasse {j}", "class": "primary"},
            "geometry": {
                "type": "LineString",
                "coordinates": [
                    [west, south + (j + 0.8) * step_y],
                    [east, south + (j + 0.8) * step_y],
                ],
            },
        }
        for j in range(30)
    ]
    pois = [
        {
            "type": "Feature",
            "properties": {"name": f"Ort {i}-{j}"},
            "geometry": {
                "type": "Point",
                "coordinates": [
                    west + (i + 0.8) * step_x,
                    south + (j + 0.3) * step_y,
                ],
            },
        }
        for i in range(0, 30, 2)
        for j in range(0, 30, 2)
    ]
    return {
        "buildings": collection(buildings),
        "roads": collection(roads),
        "pois": collection(pois),
    }


def build(work: Path, x: int, y: int) -> Path:
    for name, text in layers(tile_bounds(x, y, ZOOM)).items():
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
            f"-z{ZOOM}",
            "-L",
            "buildings:buildings.geojson",
            "-L",
            "roads:roads.geojson",
            "-L",
            "pois:pois.geojson",
            "--name=Basiskarte",
            "--attribution=Fixture data",
            "--no-tile-size-limit",
            "-q",
        ],
        cwd=work,
        env=env,
        check=True,
    )
    return work / "basiskarte.pmtiles"


def tilejson(metadata: dict) -> dict:
    order = ["buildings", "roads", "pois"]
    vector_layers = sorted(
        metadata["vector_layers"], key=lambda layer: order.index(layer["id"])
    )
    stats = metadata["tilestats"]
    stats["layers"] = sorted(
        stats["layers"], key=lambda layer: order.index(layer["layer"])
    )
    west, south, east, north = (
        float(value) for value in metadata["antimeridian_adjusted_bounds"].split(",")
    )
    return {
        "tilejson": "3.0.0",
        "name": "Basiskarte",
        "attribution": metadata["attribution"],
        "scheme": "xyz",
        "tiles": ["https://t.example.org/basiskarte/{z}/{x}/{y}.pbf"],
        "minzoom": 0,
        "maxzoom": ZOOM,
        "bounds": [west, south, east, north],
        "center": [round((west + east) / 2, 6), round((south + north) / 2, 6), ZOOM],
        "vector_layers": vector_layers,
        "tilestats": stats,
    }


def main() -> None:
    x, y = tile_of(*CENTRE, ZOOM)
    with tempfile.TemporaryDirectory() as directory:
        path = build(Path(directory), x, y)
        data = path.read_bytes()
        with path.open("rb") as file:
            reader = Reader(MmapSource(file))
            header = reader.header()
            metadata = reader.metadata()
            tile = reader.get(ZOOM, x, y)
    start = header["metadata_offset"]
    end = start + header["metadata_length"]
    if len(data) <= HEAD_BYTES or end > HEAD_BYTES:
        raise SystemExit(f"{len(data)} bytes, metadata ends at {end}: adjust the data")
    if tile is None:
        raise SystemExit("no tile at the centre")
    (HERE / "basiskarte.pmtiles.head").write_bytes(data[:HEAD_BYTES])
    (HERE / "metadata.json.gz").write_bytes(data[start:end])
    (HERE / "sample-z14.mvt").write_bytes(tile)
    (HERE / "tiles.json").write_text(json.dumps(tilejson(metadata), indent=2) + "\n")
    print(f"file {len(data)} bytes, metadata {start}-{end - 1}, tile {ZOOM}/{x}/{y}")


if __name__ == "__main__":
    main()
