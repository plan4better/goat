"""The bounds every adapter applies while it builds a description.

A capabilities document is capped in size before it is parsed, but what it
describes is not: text the document holds once (a tile matrix set's CRS, a
GetTile address, a dimension's default) can be copied into every layer, or
into every placeholder of a template. Adapters therefore bound each field as
they build it, never building first and measuring later. Each field caps only
one copy, so they also charge what every layer holds to a
``DescriptionBudget`` while building it: a shared string copied into N
layers is charged N times, and the build stops once the copies add up past
``DESCRIPTION_MAX_BYTES``. The finished description then passes
``check_description_size`` once, which measures it exactly.

Pydantic and goatlib.connections only, so core can import it on the slim image.
"""

from collections.abc import Mapping

from goatlib.connections.documents import DocumentRefused
from goatlib.connections.model import FetchedDocument, ServiceDescription

# The most layer or feature type elements a document may hold, named or not;
# more refuse the document as too large.
MAX_LAYERS = 10_000
# The most CRS codes a layer keeps. GOAT draws in Web Mercator only, so its
# codes are kept first and the rest is for reading.
CRS_LIST_MAX = 32
# Longer CRS codes are dropped.
CRS_CODE_MAX_CHARS = 128
# Layer and style names, identifiers and the titles copied into a layer: an
# item whose name is longer is skipped, a longer title is cut. The bound core
# checks a layer's offered styles against (``resources.STYLE_TEXT_MAX``), so a
# style an adapter keeps never makes adding its layer fail.
NAME_MAX_CHARS = 255
# Tile templates once filled, legend URLs, request bases and namespace URIs,
# the length worked out before anything is substituted. A longer template
# refuses its layer ("format"), a longer legend URL or namespace is dropped and
# a longer request base is not used.
URL_MAX_CHARS = 4096
# The most placeholders a template may hold; more refuse its layer ("format").
PLACEHOLDERS_MAX = 16
# The most styles a layer keeps, the first of each name, in the layer's order.
STYLES_MAX = 32
# The most fields a vector tile source layer keeps, the first ones its schema
# or metadata lists.
FIELDS_MAX = 256
# What a ``DescriptionBudget`` charges for one entry (a layer, a style, a grid)
# besides its text: the keys and punctuation its JSON object holds.
ENTRY_COST = 64
# The most bytes a finished description's JSON may hold, in UTF-8.
DESCRIPTION_MAX_BYTES = 10 * 1024 * 1024
# The most bytes of documents one inspection reads, every body of every round
# counted. Without it a GeoServer's OGC services entry (8 documents in round 1,
# then a tilesets list and a tileset metadata per tiled collection, up to
# ``ogcapi_tiles.TILESET_LISTS_MAX``) could hold about 90 documents of
# ``DOCUMENT_MAX_BYTES``, near 1.8 GiB, in one inspection. goatlib's own fetch
# loop (``source.load_description``) stops mid-round once the budget is passed,
# so it holds at most the budget plus one document (84 MiB). geoapi's fetch
# loops, the browser courier's included, still meet it only between rounds
# (``inspect_step`` asks nothing more past it): there the bound is the budget
# plus one whole round.
INSPECT_MAX_BYTES = 64 * 2**20


def fetched_bytes(documents: Mapping[str, FetchedDocument]) -> int:
    """The bytes of every body fetched so far, counted against
    ``INSPECT_MAX_BYTES``."""
    return sum(len(document.body or b"") for document in documents.values())


def check_description_size(description: ServiceDescription) -> None:
    """``DocumentRefused("too_large")`` when the description's JSON (as
    ``model_dump_json`` writes it) is longer than ``DESCRIPTION_MAX_BYTES``.

    The size is summed layer by layer and the check stops at the first layer
    past the limit, so a description far over it is never serialised whole.
    """
    limit = DESCRIPTION_MAX_BYTES
    # Everything but the layers, then each layer and the commas between them.
    size = len(description.model_copy(update={"layers": []}).model_dump_json().encode())
    size += max(len(description.layers) - 1, 0)
    if size > limit:
        raise DocumentRefused("too_large")
    for layer in description.layers:
        size += len(layer.model_dump_json().encode())
        if size > limit:
            raise DocumentRefused("too_large")


class DescriptionBudget:
    """What the layers built so far hold, charged as each one is built.

    An estimate of the description's JSON, not its exact size:
    ``check_description_size`` measures the finished description.
    """

    def __init__(self) -> None:
        self.used = 0

    def charge(self, *texts: str | None, entries: int = 1) -> None:
        """Adds the texts' lengths and ``ENTRY_COST`` per entry;
        ``DocumentRefused("too_large")`` once the total is past
        ``DESCRIPTION_MAX_BYTES``."""
        self.used += sum(len(text) for text in texts if text) + entries * ENTRY_COST
        if self.used > DESCRIPTION_MAX_BYTES:
            raise DocumentRefused("too_large")

    def charge_size(self, chars: int, entries: int = 0) -> None:
        """Adds ``chars`` and ``ENTRY_COST`` per entry, for text worked out
        before it is built (a rewritten URL, a template), and refuses as
        ``charge`` does."""
        self.used += chars + entries * ENTRY_COST
        if self.used > DESCRIPTION_MAX_BYTES:
            raise DocumentRefused("too_large")
