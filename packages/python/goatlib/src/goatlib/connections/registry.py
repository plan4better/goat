"""Which adapter reads which kind of service.

Each kind's module is imported the first time its adapter is asked for, so
importing the registry loads no adapter. Every module listed in
``ADAPTER_MODULES`` names its adapter instance ``ADAPTER``.
"""

import importlib
from typing import cast, get_args
from urllib.parse import urlsplit

from goatlib.connections.base import Adapter
from goatlib.connections.model import Kind, ServiceDescription

KINDS: tuple[Kind, ...] = get_args(Kind)

ADAPTER_MODULES: dict[Kind, str] = {
    "xyz": "goatlib.connections.xyz",
    "cog": "goatlib.connections.cog",
    "wmts": "goatlib.connections.wmts",
    "wms": "goatlib.connections.wms",
    "wfs": "goatlib.connections.wfs",
    "ogc": "goatlib.connections.ogc_server",
    "ogcapi_tiles": "goatlib.connections.ogcapi_tiles",
    "vector_tiles": "goatlib.connections.vector_tiles",
}

# The order direct addresses are tried in, as the web tries them: a tile
# template wins over a COG link.
DIRECT_ORDER: tuple[Kind, ...] = ("xyz", "wmts", "cog")


def adapter_for(kind: str) -> Adapter:
    """The adapter of this kind; ``KeyError`` for an unknown kind or one that
    has no adapter yet."""
    if kind not in ADAPTER_MODULES:
        raise KeyError(kind)
    module = importlib.import_module(ADAPTER_MODULES[cast(Kind, kind)])
    return cast(Adapter, module.ADAPTER)


def kind_of_address(address: str) -> Kind | None:
    """The kind an address names by its shape alone, asked before
    ``detect_direct`` when no kind is given; None for any other address.

    ``vector_tiles`` for an http or https address whose path ends in
    ``.pmtiles``, whose file name ends in ``.json`` and holds ``tile``
    (``tiles.json``, ``tilejson.json``), or that holds ``{z}``, ``{x}`` and
    ``{y}`` (or the TMS ``{-y}``, as the XYZ adapter reads it) with a path
    ending in ``.pbf`` or ``.mvt``; the path is matched in any case. A
    ``{z}/{x}/{y}.png`` template is none of these and stays an XYZ address.
    Reads the text only: no adapter is loaded.
    """
    try:
        split = urlsplit(address.strip())
    except ValueError:
        return None
    if split.scheme.lower() not in ("http", "https") or not split.netloc:
        return None
    path = split.path.lower()
    name = path.rpartition("/")[2]
    if path.endswith(".pmtiles"):
        return "vector_tiles"
    if name.endswith(".json") and "tile" in name:
        return "vector_tiles"
    placeholders = (
        "{z}" in address
        and "{x}" in address
        and ("{y}" in address or "{-y}" in address)
    )
    if placeholders and path.endswith((".pbf", ".mvt")):
        return "vector_tiles"
    return None


def detect_direct(address: str, kind: Kind | None = None) -> ServiceDescription | None:
    """The description of an address that is itself the layer (a tile
    template, a COG link), or None when documents must be read.

    The kinds are tried in ``DIRECT_ORDER``, or only ``kind`` when it is
    given; a kind without an adapter yet is skipped.
    """
    for candidate in DIRECT_ORDER if kind is None else (kind,):
        if candidate not in ADAPTER_MODULES:
            continue
        description = adapter_for(candidate).detect(address)
        if description is not None:
            return description
    return None
