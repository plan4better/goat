"""The upstream request of one tile, from a layer's tile template.

A map request (``goatlib.connections.model.MapRequest``) holds one template
for every tile of a layer: z/x/y placeholders for tile services (``{-y}`` for
a TMS row counted from the bottom), and ``{bbox-epsg-3857}`` for a WMS GetMap,
which asks for the tile's Web Mercator box. The gateway fills it for the tile
a map asks for; nothing else in the template changes.
"""

# Half the width of the Web Mercator square, in metres.
HALF = 20037508.342789244


def tile_bbox_3857(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """The Web Mercator box (min x, min y, max x, max y) of tile z/x/y, rows
    counted from the top."""
    size = 2 * HALF / 2**z
    minx, maxy = -HALF + x * size, HALF - y * size
    return (minx, maxy - size, minx + size, maxy)


def fill_template(template: str, z: int, x: int, y: int) -> str:
    """The template with the tile's values in its placeholders."""
    out = (
        template.replace("{z}", str(z))
        .replace("{x}", str(x))
        .replace("{-y}", str(2**z - 1 - y))
        .replace("{y}", str(y))
    )
    if "{bbox-epsg-3857}" in out:
        out = out.replace(
            "{bbox-epsg-3857}", ",".join(repr(v) for v in tile_bbox_3857(z, x, y))
        )
    return out
