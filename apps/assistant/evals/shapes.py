"""Shapes for the fixture layers.

A fixture feature has a representative point (``"_at"``: lon, lat), which the
geoapi, statistics and graders stand-ins read. ``shape_features`` adds the real
shape beside it as WKT (``"_geom"``), deterministic per layer: districts tile
the area, so each point lies in exactly one; zones, parks, parcels and
buildings are small polygons around their point; line layers are polylines
that start at it. Points keep ``_at`` alone. Where a layer's shape is drawn
from a grid or by hand, ``_at`` is moved to a point of the shape, so the point
stays inside what it represents. Nothing here draws from the generators that
make the layers, so attributes, counts and values stay as they are.
"""

import math
import random
from collections.abc import Callable, Mapping, Sequence
from typing import Any

#: The area every layer's points lie in (Leipzig).
WEST, EAST, SOUTH, NORTH = 12.25, 12.55, 51.25, 51.45
_M_PER_LAT = 111_190.0
_M_PER_LON = 111_320.0 * math.cos(math.radians(51.35))

Feature = dict[str, Any]
Ring = list[tuple[float, float]]


def _wkt_polygon(ring: Ring) -> str:
    closed = [*ring, ring[0]] if ring[0] != ring[-1] else ring
    return "POLYGON((" + ", ".join(f"{x:.6f} {y:.6f}" for x, y in closed) + "))"


def _wkt_line(points: Ring) -> str:
    return "LINESTRING(" + ", ".join(f"{x:.6f} {y:.6f}" for x, y in points) + ")"


def _grid(count: int) -> tuple[int, int]:
    """Columns and rows of the grid that holds ``count`` cells, as square as
    the area's shape allows."""
    best = (count, 1)
    for rows in range(1, count + 1):
        if count % rows == 0:
            cols = count // rows
            if abs(cols / rows - 1.5) < abs(best[0] / best[1] - 1.5):
                best = (cols, rows)
    return best


def _tile(features: Sequence[Feature], rng: random.Random) -> list[Feature]:
    cols, rows = _grid(len(features))
    xs = [round(WEST + (EAST - WEST) * c / cols, 6) for c in range(cols + 1)]
    ys = [round(SOUTH + (NORTH - SOUTH) * r / rows, 6) for r in range(rows + 1)]
    made = []
    for n, feature in enumerate(features):
        row, col = divmod(n, cols)
        west, east, south, north = xs[col], xs[col + 1], ys[row], ys[row + 1]
        ring = [(west, south), (east, south), (east, north), (west, north)]
        made.append(
            {
                **feature,
                "_at": (round((west + east) / 2, 5), round((south + north) / 2, 5)),
                "_geom": _wkt_polygon(ring),
            }
        )
    return made


def _blob_ring(
    center: tuple[float, float], area_m2: float, rng: random.Random, sides: int = 10
) -> Ring:
    """An irregular, convex polygon of about ``area_m2`` around ``center``."""
    radii = [rng.uniform(0.8, 1.2) for _ in range(sides)]
    # The area of a polygon with these radii is sum(r_i r_j sin(step)) / 2.
    step = 2 * math.pi / sides
    unit = (
        sum(radii[i] * radii[(i + 1) % sides] for i in range(sides))
        * math.sin(step)
        / 2
    )
    scale = math.sqrt(area_m2 / unit)
    lon, lat = center
    return [
        (
            lon + scale * r * math.cos(step * i) / _M_PER_LON,
            lat + scale * r * math.sin(step * i) / _M_PER_LAT,
        )
        for i, r in enumerate(radii)
    ]


def _blobs(
    area_of: Callable[[Feature], float],
) -> Callable[[Sequence[Feature], random.Random], list[Feature]]:
    def shape(features: Sequence[Feature], rng: random.Random) -> list[Feature]:
        return [
            {
                **feature,
                "_geom": _wkt_polygon(
                    _blob_ring(feature["_at"], area_of(feature), rng)
                ),
            }
            for feature in features
        ]

    return shape


def _rectangles(
    area_of: Callable[[Feature], float], aspect: float
) -> Callable[[Sequence[Feature], random.Random], list[Feature]]:
    """Rectangles of a given area, each turned by its own angle."""

    def shape(features: Sequence[Feature], rng: random.Random) -> list[Feature]:
        made = []
        for feature in features:
            area = area_of(feature)
            width = math.sqrt(area * aspect)
            height = area / width
            angle = rng.uniform(0, math.pi)
            lon, lat = feature["_at"]
            ring = []
            for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                x, y = dx * width / 2, dy * height / 2
                ring.append(
                    (
                        lon + (x * math.cos(angle) - y * math.sin(angle)) / _M_PER_LON,
                        lat + (x * math.sin(angle) + y * math.cos(angle)) / _M_PER_LAT,
                    )
                )
            made.append({**feature, "_geom": _wkt_polygon(ring)})
        return made

    return shape


def _zones(
    radius_m: float,
) -> Callable[[Sequence[Feature], random.Random], list[Feature]]:
    area = math.pi * radius_m**2
    return _blobs(lambda feature: area)


def _lines(
    length_of: Callable[[Feature], float],
) -> Callable[[Sequence[Feature], random.Random], list[Feature]]:
    """Polylines of four vertices from ``_at``, wandering around one heading."""

    def shape(features: Sequence[Feature], rng: random.Random) -> list[Feature]:
        made = []
        for feature in features:
            length = length_of(feature)
            heading = rng.uniform(0, 2 * math.pi)
            lon, lat = feature["_at"]
            points = [(lon, lat)]
            for _ in range(3):
                heading += rng.uniform(-0.5, 0.5)
                lon += length / 3 * math.cos(heading) / _M_PER_LON
                lat += length / 3 * math.sin(heading) / _M_PER_LAT
                points.append((lon, lat))
            made.append({**feature, "_geom": _wkt_line(points)})
        return made

    return shape


def _flood(features: Sequence[Feature], rng: random.Random) -> list[Feature]:
    """The flood zone: a band along a river across the middle of the area, so
    it covers some of the points of any layer and not all."""
    ring = [
        (12.25, 51.285),
        (12.36, 51.315),
        (12.47, 51.355),
        (12.55, 51.335),
        (12.55, 51.375),
        (12.46, 51.395),
        (12.35, 51.355),
        (12.25, 51.325),
    ]
    centroid = (
        round(sum(x for x, _ in ring) / len(ring), 5),
        round(sum(y for _, y in ring) / len(ring), 5),
    )
    return [
        {**feature, "_at": centroid, "_geom": _wkt_polygon(ring)}
        for feature in features[:1]
    ]


def _area(feature: Feature) -> float:
    return float(feature["flaeche_m2"])


#: How each layer (by ``layer_project_id``) is shaped. A polygon layer that is
#: not listed keeps the square around its point that the stand-ins drew before.
SHAPERS: Mapping[int, Callable[[Sequence[Feature], random.Random], list[Feature]]] = {
    # the project layers: cycle paths (lengths as their field), districts,
    # internal planning areas
    21: _lines(lambda feature: float(feature["laenge_m"])),
    22: _tile,
    24: _zones(1500),
    # the workflow layers
    33: _tile,  # residents grid
    35: _tile,  # districts
    53: _blobs(_area),  # parks
    57: _tile,  # children grid
    59: _rectangles(lambda feature: 90.0 + 2.0 * float(feature["waermebedarf"]), 1.4),
    60: _zones(4500),  # district heating areas
    61: _zones(2500),  # nature reserves
    62: _zones(3000),  # protected areas
    63: _zones(3500),  # HQ100 flood areas
    64: _blobs(_area),  # open spaces
    66: _rectangles(_area, 1.6),  # parcels
    70: _tile,  # seniors grid
    71: _lines(lambda feature: 800.0 + 120.0 * (hash_free(feature["name"]) % 15)),
    72: _flood,
    73: _tile,  # land use
    75: _tile,  # statistical districts
}


def hash_free(text: str) -> int:
    """A number from a text that does not change between runs (``hash`` does)."""
    return sum(ord(char) * (n + 1) for n, char in enumerate(text))


def shape_features(number: int, features: Sequence[Feature]) -> tuple[Feature, ...]:
    """``features`` of layer ``number`` with their shapes (``"_geom"``); as
    they are when the layer is not shaped."""
    shaper = SHAPERS.get(number)
    if shaper is None:
        return tuple(features)
    return tuple(shaper(features, random.Random(f"shapes-{number}")))
