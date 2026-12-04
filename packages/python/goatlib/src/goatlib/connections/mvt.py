"""A minimal Mapbox Vector Tile reader: the layers a tile holds and the
geometry type of each layer's first feature, nothing else.

A template without metadata is described from one sample tile, which comes
from an address a user typed, so the reader assumes hostile input. It reads
the protobuf wire format by hand with the standard library (vector tile
specification 2.1: ``Tile.layers`` is field 3, ``Layer.name`` field 1,
``Layer.features`` field 2, ``Feature.type`` field 3): varints of at most
ten bytes, every length checked against what is left of its message, three
fixed levels of loops and no recursion. Attributes and geometries are never
decoded. A body is at most ``SAMPLE_TILE_MAX`` bytes, and a gzip body (a
tile stored compressed, sent without ``Content-Encoding``) is decompressed
in one bounded step to at most ``SAMPLE_TILE_MAX`` bytes as well.
"""

import zlib
from collections.abc import Iterator

from goatlib.connections.documents import DocumentRefused
from goatlib.connections.limits import MAX_LAYERS, NAME_MAX_CHARS
from goatlib.connections.model import GeometryType, ServiceRefused

# The most bytes a sample tile may hold, before and after decompression.
SAMPLE_TILE_MAX = 2 * 2**20

GZIP_MAGIC = b"\x1f\x8b"

_VARINT_MAX_BYTES = 10
_VARINT, _FIXED64, _BYTES, _FIXED32 = 0, 1, 2, 5
_TILE_LAYERS = 3
_LAYER_NAME = 1
_LAYER_FEATURES = 2
_FEATURE_TYPE = 3
_GEOMETRY: dict[int, GeometryType] = {1: "point", 2: "line", 3: "polygon"}


class _MalformedError(Exception):
    """The bytes break the wire format."""


def gunzip(data: bytes, max_bytes: int) -> bytes:
    """The gzip ``data`` decompressed, in one step that stops past
    ``max_bytes`` of output, so a small body cannot expand without bound.
    ``DocumentRefused("too_large")`` for more than ``max_bytes``,
    ``ServiceRefused("unrecognised")`` for data that is no complete gzip
    stream. Bytes after the first member are ignored."""
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = decompressor.decompress(data, max_bytes + 1)
    except zlib.error as exc:
        raise ServiceRefused("unrecognised") from exc
    if len(out) > max_bytes:
        raise DocumentRefused("too_large")
    if not decompressor.eof:
        raise ServiceRefused("unrecognised")
    return out


def _varint(buf: memoryview, pos: int, end: int) -> tuple[int, int]:
    """The varint at ``pos`` and the position after it."""
    value = 0
    for shift in range(0, 7 * _VARINT_MAX_BYTES, 7):
        if pos >= end:
            raise _MalformedError
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
    raise _MalformedError


def _fields(
    buf: memoryview, start: int, end: int
) -> Iterator[tuple[int, int, int, int]]:
    """Each field of the message in ``buf[start:end]`` as (number, wire type,
    value, field end): a varint's value, a length-delimited field's start
    with its end, 0 for the fixed-size ones. Group wire types and field
    number 0 are malformed."""
    pos = start
    while pos < end:
        key, pos = _varint(buf, pos, end)
        number, wire = key >> 3, key & 7
        if number == 0:
            raise _MalformedError
        if wire == _VARINT:
            value, pos = _varint(buf, pos, end)
            yield number, wire, value, pos
        elif wire == _BYTES:
            length, pos = _varint(buf, pos, end)
            if length > end - pos:
                raise _MalformedError
            yield number, wire, pos, pos + length
            pos += length
        elif wire in (_FIXED64, _FIXED32):
            pos += 8 if wire == _FIXED64 else 4
            if pos > end:
                raise _MalformedError
            yield number, wire, 0, pos
        else:
            raise _MalformedError


def _geometry_type(buf: memoryview, start: int, end: int) -> GeometryType | None:
    """The type a feature names; None for UNKNOWN, another value or none."""
    found: GeometryType | None = None
    for number, wire, value, _end in _fields(buf, start, end):
        if number == _FEATURE_TYPE:
            if wire != _VARINT:
                raise _MalformedError
            found = _GEOMETRY.get(value)
    return found


def _layer(
    buf: memoryview, start: int, end: int
) -> tuple[str | None, GeometryType | None]:
    """The layer's name (None when it has none or one that cannot be kept)
    and its first feature's geometry type."""
    name: str | None = None
    geometry: GeometryType | None = None
    first_feature = True
    for number, wire, value, field_end in _fields(buf, start, end):
        if number == _LAYER_NAME:
            if wire != _BYTES:
                raise _MalformedError
            raw = bytes(buf[value:field_end])
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = ""
            name = text if 0 < len(text) <= NAME_MAX_CHARS else None
        elif number == _LAYER_FEATURES:
            if wire != _BYTES:
                raise _MalformedError
            if first_feature:
                geometry = _geometry_type(buf, value, field_end)
                first_feature = False
    return name, geometry


def mvt_layers(tile: bytes) -> list[tuple[str, GeometryType | None]]:
    """Each layer of the tile, in tile order, with its first feature's
    geometry type (None for a layer without features or of an unknown type).
    A layer without a name, with one that is no UTF-8 or longer than
    ``NAME_MAX_CHARS``, and every layer after the first of its name, is
    left out.

    ``DocumentRefused("too_large")`` for a body over ``SAMPLE_TILE_MAX``,
    a gzip body decompressing past it, or more than ``MAX_LAYERS`` layers;
    ``ServiceRefused("unrecognised")`` for bytes that break the wire format
    or a broken gzip stream."""
    if len(tile) > SAMPLE_TILE_MAX:
        raise DocumentRefused("too_large")
    if tile[: len(GZIP_MAGIC)] == GZIP_MAGIC:
        tile = gunzip(tile, SAMPLE_TILE_MAX)
    buf = memoryview(tile)
    found: dict[str, GeometryType | None] = {}
    count = 0
    try:
        for number, wire, value, field_end in _fields(buf, 0, len(buf)):
            if number != _TILE_LAYERS:
                continue
            if wire != _BYTES:
                raise _MalformedError
            count += 1
            if count > MAX_LAYERS:
                raise DocumentRefused("too_large")
            name, geometry = _layer(buf, value, field_end)
            if name is not None and name not in found:
                found[name] = geometry
    except _MalformedError:
        raise ServiceRefused("unrecognised") from None
    return list(found.items())
