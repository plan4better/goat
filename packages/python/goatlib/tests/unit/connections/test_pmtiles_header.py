"""The PMTiles v3 header, read with the standard library only."""

import struct
from pathlib import Path

import pytest
from goatlib.connections.model import ServiceRefused
from goatlib.connections.pmtiles_header import (
    COMPRESSION_GZIP,
    HEADER_LENGTH,
    PMTILES_HEADER_BYTES,
    PMTILES_METADATA_MAX,
    TILE_TYPE_MVT,
    read_pmtiles_header,
)

pytestmark = pytest.mark.unit

HEAD = (
    Path(__file__).parents[2]
    / "fixtures"
    / "connections"
    / "vector_tiles"
    / "basiskarte.pmtiles.head"
)


def head() -> bytes:
    return HEAD.read_bytes()


def with_byte(data: bytes, offset: int, value: int) -> bytes:
    changed = bytearray(data)
    changed[offset] = value
    return bytes(changed)


def test_constants() -> None:
    assert PMTILES_HEADER_BYTES == 16384
    assert PMTILES_METADATA_MAX == 2**20
    assert HEADER_LENGTH == 127


def test_fixture_header() -> None:
    header = read_pmtiles_header(head())
    assert header.spec_version == 3
    assert header.root_offset == HEADER_LENGTH
    assert header.metadata_offset + header.metadata_length <= PMTILES_HEADER_BYTES
    assert header.tile_type == TILE_TYPE_MVT and header.is_mvt
    assert header.internal_compression == COMPRESSION_GZIP
    assert header.tile_compression == COMPRESSION_GZIP
    assert (header.min_zoom, header.max_zoom) == (0, 14)
    assert header.bounds is not None
    west, south, east, north = header.bounds
    assert 11.55 < west < east < 11.58 and 48.13 < south < north < 48.16
    assert header.center is not None and header.center_zoom == 14


def test_matches_the_pmtiles_package() -> None:
    tile = pytest.importorskip("pmtiles.tile")
    expected = tile.deserialize_header(head())
    header = read_pmtiles_header(head())
    assert header.metadata_offset == expected["metadata_offset"]
    assert header.metadata_length == expected["metadata_length"]
    assert header.root_offset == expected["root_offset"]
    assert header.root_length == expected["root_length"]
    assert header.tile_data_offset == expected["tile_data_offset"]
    assert header.tile_type == expected["tile_type"].value
    assert header.tile_compression == expected["tile_compression"].value
    assert header.internal_compression == expected["internal_compression"].value
    assert header.min_zoom == expected["min_zoom"]
    assert header.max_zoom == expected["max_zoom"]
    assert header.bounds == (
        expected["min_lon_e7"] / 1e7,
        expected["min_lat_e7"] / 1e7,
        expected["max_lon_e7"] / 1e7,
        expected["max_lat_e7"] / 1e7,
    )
    assert header.center == (
        expected["center_lon_e7"] / 1e7,
        expected["center_lat_e7"] / 1e7,
    )


def test_pmtiles_v2_refused() -> None:
    with pytest.raises(ServiceRefused) as refused:
        read_pmtiles_header(b"PMTiles\x02" + bytes(119))
    assert refused.value.reason == "unrecognised"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"PMTiles\x03",
        head()[:126],
        b"NOTILES\x03" + bytes(119),
        b'{"tilejson": "3.0.0"}' + bytes(127),
        with_byte(head(), 7, 4),
    ],
)
def test_not_a_v3_header(data: bytes) -> None:
    with pytest.raises(ServiceRefused) as refused:
        read_pmtiles_header(data)
    assert refused.value.reason == "unrecognised"


def test_reads_only_the_first_127_bytes() -> None:
    # A server that ignores Range sends the whole file: the rest is not read.
    assert read_pmtiles_header(head() + bytes(1000)) == read_pmtiles_header(head())


def test_raster_tiles_are_read_not_refused() -> None:
    # The adapter refuses the layer ("format"); the header itself reads.
    header = read_pmtiles_header(with_byte(head(), 99, 2))
    assert header.tile_type == 2 and not header.is_mvt


def test_bounds_outside_wgs84_are_none() -> None:
    data = bytearray(head())
    struct.pack_into("<iiii", data, 102, -1_900_000_000, 0, 10, 10)
    struct.pack_into("<ii", data, 119, 1_900_000_000, 0)
    header = read_pmtiles_header(bytes(data))
    assert header.bounds is None
    assert header.center is None


def test_empty_bounds_are_none() -> None:
    data = bytearray(head())
    struct.pack_into("<iiii", data, 102, 10, 10, 10, 10)
    assert read_pmtiles_header(bytes(data)).bounds is None


def test_bounds_across_the_antimeridian() -> None:
    data = bytearray(head())
    struct.pack_into(
        "<iiii", data, 102, 1_700_000_000, -100_000_000, -1_700_000_000, 100_000_000
    )
    assert read_pmtiles_header(bytes(data)).bounds == (170.0, -10.0, -170.0, 10.0)
