"""The minimal MVT reader: layer names and the first feature's geometry type,
read by hand from the protobuf wire format, every length bounded."""

import gzip
import tracemalloc
from pathlib import Path

import pytest
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.limits import MAX_LAYERS
from goatlib.connections.model import ServiceRefused
from goatlib.connections.mvt import SAMPLE_TILE_MAX, gunzip, mvt_layers

pytestmark = pytest.mark.unit

SAMPLE = (
    Path(__file__).parents[2]
    / "fixtures"
    / "connections"
    / "vector_tiles"
    / "sample-z14.mvt"
)


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def field(number: int, wire: int, payload: bytes | int) -> bytes:
    key = varint(number << 3 | wire)
    if wire == 0:
        assert isinstance(payload, int)
        return key + varint(payload)
    assert isinstance(payload, bytes)
    if wire == 2:
        return key + varint(len(payload)) + payload
    return key + payload


def feature(geometry_type: int) -> bytes:
    # id, tags, type, geometry (one MoveTo)
    return (
        field(1, 0, 7)
        + field(2, 2, b"\x00\x00")
        + field(3, 0, geometry_type)
        + field(4, 2, b"\x09\x02\x02")
    )


def layer(name: bytes, *features: bytes, extra: bytes = b"") -> bytes:
    body = field(15, 0, 2) + field(1, 2, name)
    for one in features:
        body += field(2, 2, one)
    body += field(3, 2, b"key") + field(4, 2, field(1, 2, b"value"))
    body += field(5, 0, 4096) + extra
    return field(3, 2, body)


def test_sample_tile() -> None:
    found = mvt_layers(SAMPLE.read_bytes())
    assert sorted(found) == [
        ("buildings", "polygon"),
        ("pois", "point"),
        ("roads", "line"),
    ]


def test_sample_tile_uncompressed() -> None:
    body = SAMPLE.read_bytes()
    assert body[:2] == b"\x1f\x8b"
    assert mvt_layers(gzip.decompress(body)) == mvt_layers(body)


def test_hand_built_tile() -> None:
    tile = (
        layer(b"a", feature(1), feature(3))
        + layer(b"b", feature(2))
        + layer(b"c", feature(3))
        + layer(b"empty")
        + layer(b"unknown", feature(0))
    )
    assert mvt_layers(tile) == [
        ("a", "point"),
        ("b", "line"),
        ("c", "polygon"),
        ("empty", None),
        ("unknown", None),
    ]


def test_field_order_and_unknown_fields() -> None:
    # The name after the features, a fixed64 and a fixed32 field anywhere,
    # an unknown field in the tile: skipped by their wire type.
    body = (
        field(2, 2, feature(2))
        + field(9, 1, bytes(8))
        + field(10, 5, bytes(4))
        + field(1, 2, b"late")
    )
    tile = field(7, 2, b"ignored") + field(3, 2, body) + field(8, 0, 1)
    assert mvt_layers(tile) == [("late", "line")]


def test_first_of_each_name_and_bad_names_skipped() -> None:
    tile = (
        layer(b"a", feature(1))
        + layer(b"a", feature(3))
        + layer(b"\xff\xfe", feature(1))
        + layer(b"", feature(1))
        + layer(b"x" * 256, feature(1))
        + field(3, 2, field(2, 2, feature(1)))
    )
    assert mvt_layers(tile) == [("a", "point")]


def test_empty_tile() -> None:
    assert mvt_layers(b"") == []
    assert mvt_layers(gzip.compress(b"")) == []


@pytest.mark.parametrize(
    "tile",
    [
        b"\x1a",  # a key, no length
        b"\x1a\x05ab",  # a length past the end
        b"\x1a" + b"\xff" * 11 + b"\x01",  # a varint longer than ten bytes
        b"\x1a\x80",  # a varint cut short
        field(3, 2, b"\x0a\x05a"),  # a name past the layer
        field(3, 2, field(1, 0, 5)),  # a name as a varint
        field(3, 2, field(2, 2, field(3, 2, b"x"))),  # a type as bytes
        field(9, 1, bytes(7)),  # a fixed64 past the end
        field(9, 5, bytes(3)),  # a fixed32 past the end
        varint(3 << 3 | 3) + b"\x00",  # a group start
        varint(3 << 3 | 4),  # a group end
        varint(3 << 3 | 6) + b"\x00",  # no wire type
        varint(0 << 3 | 2) + b"\x00",  # field number 0
        b"\x89PNG\r\n\x1a\n" + bytes(32),  # an image
    ],
)
def test_malformed_refused(tile: bytes) -> None:
    with pytest.raises(ServiceRefused) as refused:
        mvt_layers(tile)
    assert refused.value.reason == "unrecognised"


def test_mvt_layers_cap() -> None:
    bomb = gzip.compress(bytes(3 * 2**20))
    assert len(bomb) < SAMPLE_TILE_MAX
    with pytest.raises(DocumentRefused) as refused:
        mvt_layers(bomb)
    assert refused.value.reason == "too_large"


def test_raw_body_cap() -> None:
    assert SAMPLE_TILE_MAX == 2 * 2**20
    with pytest.raises(DocumentRefused):
        mvt_layers(bytes(SAMPLE_TILE_MAX + 1))
    # Exactly the cap decompressed is still read (an unknown varint field
    # filling the body).
    body = field(9, 2, bytes(SAMPLE_TILE_MAX - 4))
    assert len(body) == SAMPLE_TILE_MAX
    assert mvt_layers(gzip.compress(body)) == []


def test_layer_count_cap() -> None:
    tile = b"".join(layer(b"l%d" % n) for n in range(MAX_LAYERS + 1))
    with pytest.raises(DocumentRefused) as refused:
        mvt_layers(tile)
    assert refused.value.reason == "too_large"


def test_broken_gzip_refused() -> None:
    body = gzip.compress(SAMPLE.read_bytes())
    with pytest.raises(ServiceRefused):
        mvt_layers(body[:20])
    with pytest.raises(ServiceRefused):
        mvt_layers(b"\x1f\x8b" + bytes(40))


def test_gunzip_cap() -> None:
    assert gunzip(gzip.compress(b"abc"), 3) == b"abc"
    with pytest.raises(DocumentRefused):
        gunzip(gzip.compress(b"abcd"), 3)


def test_gunzip_stops_at_the_cap() -> None:
    # A bomb is never expanded whole: decompression stops just past the cap.
    bomb = gzip.compress(bytes(32 * 2**20))
    tracemalloc.start()
    try:
        with pytest.raises(DocumentRefused):
            gunzip(bomb, 2**20)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * 2**20
