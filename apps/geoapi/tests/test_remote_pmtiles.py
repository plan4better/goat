"""geoapi's reader of a connection's PMTiles file by byte range.

The file is served by a double behind the gateway's real client (an
``httpx.MockTransport``): it answers ``Range`` requests with slices of a
real PMTiles file, the one ``fixtures/vector_tiles/make_fixtures.py`` builds
with the repository's tiler, or one built here with the ``pmtiles`` package
(leaf directories, other compressions), with an ``ETag``.
"""

import asyncio
import gzip
import json
import random
import time
import tracemalloc
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.fetch import UpstreamClient, UpstreamError
from pmtiles.reader import MemorySource, Reader
from pmtiles.tile import (
    Compression,
    Entry,
    TileType,
    serialize_directory,
    serialize_header,
    zxy_to_tileid,
)
from pmtiles.writer import build_roots_leaves

from geoapi.services import gateway_state, remote_pmtiles
from geoapi.services.connection_store import ConnectionRecord
from geoapi.services.remote_pmtiles import (
    PMTILES_READERS_MAX,
    PMTilesRefused,
    RemotePMTiles,
)

FIXTURE = Path(__file__).parent / "fixtures/vector_tiles/basiskarte.pmtiles"
URL = "https://t.example.org/basiskarte.pmtiles"
CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a21")
TILE = (14, 8530, 5539)


def _record(*, version: int = 1, url: str = URL) -> ConnectionRecord:
    return ConnectionRecord(
        id=CONN,
        kind="vector_tiles",
        url=url,
        delivery="server",
        allow_public=False,
        status="ok",
        organization_id=None,
        deleted=False,
        auth=UpstreamAuth(kind="none", host="t.example.org"),
        config={},
        version=version,
    )


def archive(
    tiles: dict[tuple[int, int, int], bytes],
    *,
    tile_compression: Compression = Compression.GZIP,
    internal: Compression = Compression.GZIP,
    tile_type: TileType = TileType.MVT,
    leaf_size: int | None = None,
    padding: int = 0,
) -> bytes:
    """A PMTiles v3 file of the tiles, with leaf directories of ``leaf_size``
    entries when given; ``internal`` NONE stores a single directory
    uncompressed. ``padding`` bytes of text that does not compress go into
    the metadata (leaves past the header read)."""
    entries: list[Entry] = []
    data = b""
    for tile_id, body in sorted((zxy_to_tileid(*k), v) for k, v in tiles.items()):
        entries.append(Entry(tile_id, len(data), len(body), 1))
        data += body
    if leaf_size:
        root, leaves, _ = build_roots_leaves(entries, leaf_size)
    else:
        root, leaves = serialize_directory(entries), b""
    layers = [{"id": name, "fields": {}} for name in ("buildings", "roads")]
    text = random.Random(0).randbytes(padding).hex()[:padding]
    metadata = json.dumps({"vector_layers": layers, "description": text}).encode()
    if internal == Compression.GZIP:
        metadata = gzip.compress(metadata)
    else:
        assert not leaves
        root = gzip.decompress(root)
    zooms = [z for z, _, _ in tiles]
    header = {
        "root_offset": 127,
        "root_length": len(root),
        "metadata_offset": 127 + len(root),
        "metadata_length": len(metadata),
        "leaf_directory_offset": 127 + len(root) + len(metadata),
        "leaf_directory_length": len(leaves),
        "tile_data_offset": 127 + len(root) + len(metadata) + len(leaves),
        "tile_data_length": len(data),
        "clustered": True,
        "internal_compression": internal,
        "tile_compression": tile_compression,
        "tile_type": tile_type,
        "min_zoom": min(zooms),
        "max_zoom": max(zooms),
    }
    return serialize_header(header) + root + metadata + leaves + data


class RangeServer:
    """A file host answering ``Range`` requests (206) from ``data`` with
    ``etag``, 416 for a range starting past its end; with ``ignore_range``
    the whole file (200). Every request recorded."""

    def __init__(self, data: bytes, etag: str | None = '"v1"') -> None:
        self.data = data
        self.etag = etag
        self.ignore_range = False
        self.short = False
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        headers = {"Content-Type": "application/octet-stream"}
        if self.etag is not None:
            headers["ETag"] = self.etag
        if self.ignore_range:
            return httpx.Response(200, headers=headers, content=self.data)
        start, _, end = request.headers["range"].removeprefix("bytes=").partition("-")
        if int(start) >= len(self.data):
            return httpx.Response(416, headers=headers)
        body = self.data[int(start) : int(end) + 1]
        if self.short:
            body = body[:-1]
        return httpx.Response(206, headers=headers, content=body)

    def ranges(self) -> list[str]:
        return [request.headers["range"] for request in self.requests]


def _expected(data: bytes, z: int, x: int, y: int) -> bytes | None:
    return Reader(MemorySource(data)).get(z, x, y)


@pytest.fixture
def server() -> RangeServer:
    return RangeServer(FIXTURE.read_bytes())


@pytest.fixture(autouse=True)
async def upstream_client(
    server: RangeServer, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[UpstreamClient]:
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(server)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", client)
    monkeypatch.setattr(remote_pmtiles, "_readers", remote_pmtiles.OrderedDict())
    yield client
    await client.aclose()


async def test_a_cold_tile_reads_the_header_then_the_tile(server: RangeServer) -> None:
    reader = RemotePMTiles(_record(), URL)
    found = await reader.tile(*TILE)
    assert found is not None
    data, encoding = found
    # The bytes as stored (gzip), named so for the browser.
    assert data == _expected(server.data, *TILE)
    assert data[:2] == b"\x1f\x8b"
    assert encoding == "gzip"
    # The header range holds the root directory; then the tile.
    assert len(server.requests) == 2
    assert server.ranges()[0] == "bytes=0-16383"
    for request in server.requests:
        assert request.headers["accept-encoding"] == "identity"
        assert str(request.url) == URL
    # Warm: the tile alone.
    assert await reader.tile(*TILE) == found
    assert len(server.requests) == 3


async def test_a_tile_the_file_lacks_is_none(server: RangeServer) -> None:
    reader = RemotePMTiles(_record(), URL)
    assert await reader.tile(14, 0, 0) is None
    # Outside the file's zooms: nothing more is read than the header.
    assert await reader.tile(15, 0, 0) is None
    assert len(server.requests) == 1


async def test_leaf_directories_are_read_by_range_and_kept() -> None:
    tiles = {
        (8, x, y): f"tile {x}/{y}".encode() for x in range(0, 256, 2) for y in range(64)
    }
    data = archive(tiles, leaf_size=512, padding=40000)
    header = Reader(MemorySource(data)).header()
    assert header["leaf_directory_length"] > 0
    # The leaves lie past the header read: each is a range read of its own.
    assert header["leaf_directory_offset"] > 16384
    server = RangeServer(data)
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(server)
    )
    gateway_state.upstream_client = client
    try:
        reader = RemotePMTiles(_record(), URL)
        assert await reader.tile(8, 200, 40) == (b"tile 200/40", "gzip")
        # Header, one leaf, the tile: at most three for a cold tile.
        assert len(server.requests) <= 3
        cold = len(server.requests)
        # A neighbour in the same leaf: the tile alone.
        assert await reader.tile(8, 200, 41) == (b"tile 200/41", "gzip")
        assert len(server.requests) == cold + 1
        assert await reader.tile(8, 201, 40) is None
        # Past the file's zooms: the header alone, no leaf is read for it.
        before = len(server.requests)
        assert await RemotePMTiles(_record(), URL).tile(9, 511, 511) is None
        assert len(server.requests) == before + 1
        for z, x, y in ((8, 0, 0), (8, 254, 63), (8, 100, 10)):
            assert await reader.tile(z, x, y) == (_expected(data, z, x, y), "gzip")
    finally:
        await client.aclose()


def _leafy() -> bytes:
    """A file of 8192 tiles in leaves of 512 entries, past the header read."""
    tiles = {
        (8, x, y): f"tile {x}/{y}".encode() for x in range(0, 256, 2) for y in range(64)
    }
    return archive(tiles, leaf_size=512, padding=40000)


async def test_leaves_beyond_the_directory_budget_are_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _leafy()
    server = RangeServer(data)
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(server)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", client)
    # Room for the root and two leaves of 512 entries.
    budget = (16 + 2 * 512) * remote_pmtiles.ENTRY_BYTES
    monkeypatch.setattr(remote_pmtiles, "DIRECTORY_CACHE_MAX", budget)
    try:
        reader = RemotePMTiles(_record(), URL)
        tiles = [(8, x, y) for x in range(0, 256, 2) for y in range(64)]
        firsts = tiles[::512]
        for tile in firsts:
            assert await reader.tile(*tile) == (_expected(data, *tile), "gzip")
            head = reader._head
            assert head is not None
            assert head.cached <= budget
            assert len(head.leaves) <= 2
            assert head.cached == remote_pmtiles.ENTRY_BYTES * (
                len(head.root) + sum(map(len, head.leaves.values()))
            )
        # The first leaf was dropped: its tile reads the leaf again.
        before = len(server.requests)
        assert await reader.tile(*firsts[0]) is not None
        assert len(server.requests) == before + 2
    finally:
        await client.aclose()


async def test_a_directory_past_the_entry_limit_is_refused(
    server: RangeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote_pmtiles, "DIRECTORY_ENTRIES_MAX", 5)
    with pytest.raises(PMTilesRefused):
        await RemotePMTiles(_record(), URL).tile(*TILE)


async def test_concurrent_misses_share_a_leaf_and_keep_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A map asks for many tiles at once: tiles of one cold leaf share one
    read, and what the reader counts is what it holds."""
    data = _leafy()
    server = RangeServer(data)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.01)
        return server(request)

    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(slow)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", client)
    budget = (16 + 2 * 512) * remote_pmtiles.ENTRY_BYTES
    monkeypatch.setattr(remote_pmtiles, "DIRECTORY_CACHE_MAX", budget)
    try:
        reader = RemotePMTiles(_record(), URL)
        await reader.tile(8, 0, 0)
        head = reader._head
        assert head is not None
        server.requests.clear()
        # Twenty tiles of one cold leaf, then tiles of four leaves, at once.
        await asyncio.gather(*(reader.tile(8, 200, y) for y in range(20)))
        assert len(server.requests) == 1 + 20
        tiles = [(8, x, y) for x in range(0, 256, 2) for y in range(64)][::512]
        found = await asyncio.gather(*(reader.tile(*t) for t in tiles[:4] * 5))
        assert found == [(_expected(data, *t), "gzip") for t in tiles[:4] * 5]
        assert head.cached == remote_pmtiles.ENTRY_BYTES * (
            len(head.root) + sum(map(len, head.leaves.values()))
        )
        assert head.cached <= budget and len(head.leaves) <= 2
        assert head.loading == {}
    finally:
        await client.aclose()


def test_entry_bytes_covers_the_largest_entries() -> None:
    """What ``ENTRY_BYTES`` claims an entry holds, measured: every value
    near 2**64 (the largest the decoder takes), and a planet-sized file's."""
    shapes = (
        # Entry(tile_id, offset, length, run_length): four distinct ints each,
        # length and run_length as large as a 10-byte varint reads.
        lambda i: Entry(
            2**64 - 10**9 + i * 7, 2**64 - 10**12 + i, 2**70 - 1 - i, 2**70 - 2 - i
        ),
        lambda i: Entry(300_000_000 + i * 7, 50_000_000_000 + i * 3000, 4000 + i, 1),
    )
    for shape in shapes:
        tracemalloc.start()
        try:
            held = [shape(i) for i in range(20_000)]
            size = tracemalloc.get_traced_memory()[0]
        finally:
            tracemalloc.stop()
        assert len(held) == 20_000
        assert size / 20_000 <= remote_pmtiles.ENTRY_BYTES


async def test_real_files_stay_well_under_the_directory_budget() -> None:
    for data in (FIXTURE.read_bytes(), _leafy()):
        server = RangeServer(data)
        client = UpstreamClient(
            private_hosts=frozenset(), _transport=httpx.MockTransport(server)
        )
        gateway_state.upstream_client = client
        try:
            reader = RemotePMTiles(_record(), URL)
            for z, x, y in [
                TILE,
                *((8, x, y) for x in range(0, 256, 16) for y in (0, 63)),
            ]:
                await reader.tile(z, x, y)
            head = reader._head
            assert head is not None
            assert 0 < head.cached < remote_pmtiles.DIRECTORY_CACHE_MAX // 10
        finally:
            await client.aclose()


def _uvarint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _crowded_root_file(n: int) -> bytes:
    """A file whose root lists ``n`` one-byte tiles: a few hundred gzip bytes
    inside the header read."""
    raw = (
        _uvarint(n)
        + b"\x00"
        + b"\x01" * (n - 1)
        + b"\x01" * n
        + b"\x01" * n
        + b"\x01"
        + b"\x00" * (n - 1)
    )
    root = gzip.compress(raw, mtime=0)
    header = {
        "root_offset": 127,
        "root_length": len(root),
        "metadata_offset": 127 + len(root),
        "metadata_length": 0,
        "leaf_directory_offset": 127 + len(root),
        "leaf_directory_length": 0,
        "tile_data_offset": 127 + len(root),
        "tile_data_length": n,
        "clustered": True,
        "internal_compression": Compression.GZIP,
        "tile_compression": Compression.NONE,
        "tile_type": TileType.MVT,
        "min_zoom": 0,
        "max_zoom": 9,
    }
    return serialize_header(header) + root + bytes(n)


async def test_a_directory_of_many_entries_is_decoded_on_a_thread(
    server: RangeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry count decides, not the bytes on the wire: the most entries
    a directory may hold fit in a few hundred gzip bytes."""
    threaded: list[int] = []
    real = asyncio.to_thread

    async def to_thread(function, raw, *args):  # type: ignore[no-untyped-def]
        threaded.append(remote_pmtiles._count(raw))
        return await real(function, raw, *args)

    monkeypatch.setattr(remote_pmtiles.asyncio, "to_thread", to_thread)
    server.data = _leafy()
    # The root and leaves of 512 entries are decoded at once.
    await RemotePMTiles(_record(), URL).tile(8, 0, 0)
    assert threaded == []
    n = remote_pmtiles.DIRECTORY_ENTRIES_MAX
    server.data = _crowded_root_file(n)
    assert len(server.data) - n < 1000
    assert await RemotePMTiles(_record(), URL).tile(0, 0, 0) == (b"\x00", None)
    assert threaded == [n]


class ChurningServer(RangeServer):
    """A host that names another ETag on every answer."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.etag = f'"v{len(self.requests)}"'
        return super().__call__(request)


async def test_a_file_that_keeps_changing_is_refused_for_a_minute() -> None:
    server = ChurningServer(FIXTURE.read_bytes())
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(server)
    )
    gateway_state.upstream_client = client
    now = [0.0]
    try:
        reader = RemotePMTiles(_record(), URL, clock=lambda: now[0])
        with pytest.raises(PMTilesRefused, match="keeps changing"):
            await reader.tile(*TILE)
        # Two header reads and two tile reads.
        assert len(server.requests) == 4
        for _ in range(5):
            with pytest.raises(PMTilesRefused, match="keeps changing"):
                await reader.tile(*TILE)
        assert len(server.requests) == 4
        # A file really replaced is served again after the minute.
        now[0] = remote_pmtiles.KEEPS_CHANGING_SECONDS + 1
        server.__class__ = RangeServer
        assert await reader.tile(*TILE) is not None
    finally:
        await client.aclose()


async def test_a_refused_leaf_is_not_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = RangeServer(_leafy())
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(server)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", client)
    try:
        reader = RemotePMTiles(_record(), URL)
        await reader.tile(8, 0, 0)
        # Every range is now answered a byte short: the next leaf is refused.
        server.short = True
        with pytest.raises(PMTilesRefused, match="other bytes"):
            await reader.tile(8, 200, 40)
        reads = len(server.requests)
        with pytest.raises(PMTilesRefused, match="other bytes"):
            await reader.tile(8, 200, 41)
        assert len(server.requests) == reads
    finally:
        await client.aclose()


async def test_refused_leaves_are_remembered_within_a_bound(
    server: RangeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A root whose leaves all lie outside the file: each is refused
    without a read, and at most ``REFUSED_LEAVES_MAX`` are remembered."""
    monkeypatch.setattr(remote_pmtiles, "REFUSED_LEAVES_MAX", 2)
    root = serialize_directory(
        [Entry(tile_id, 10_000 + tile_id, 10, 0) for tile_id in (0, 1, 5, 21)]
    )
    server.data = _with_root(root, Compression.GZIP, max_zoom=3)
    reader = RemotePMTiles(_record(), URL)
    for tile in ((0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0, 0)):
        with pytest.raises(PMTilesRefused, match="outside"):
            await reader.tile(*tile)
    head = reader._head
    assert head is not None
    assert len(head.refused) == 2
    assert list(head.refused) == [(10_005, 10), (10_021, 10)]
    assert len(server.requests) == 1


async def test_directories_nest_no_deeper_than_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = RangeServer(_leafy())
    client = UpstreamClient(
        private_hosts=frozenset(), _transport=httpx.MockTransport(server)
    )
    monkeypatch.setattr(gateway_state, "upstream_client", client)
    # Only the root: a leaf the tile needs is one level too deep, never read.
    monkeypatch.setattr(remote_pmtiles, "DIRECTORY_DEPTH_MAX", 1)
    try:
        with pytest.raises(PMTilesRefused, match="deeper"):
            await RemotePMTiles(_record(), URL).tile(8, 0, 0)
        assert len(server.requests) == 1
    finally:
        await client.aclose()


async def test_a_changed_file_is_read_again(server: RangeServer) -> None:
    reader = RemotePMTiles(_record(), URL)
    assert await reader.tile(*TILE) is not None
    # Larger than the old file: the old tile's range is still answered, only
    # its ETag tells.
    replaced = archive(
        {TILE: b"new tile"}, tile_compression=Compression.NONE, padding=20000
    )
    assert len(replaced) > len(server.data)
    server.data = replaced
    server.etag = '"v2"'
    server.requests.clear()
    # The tile read answers another ETag: the header is read again.
    assert await reader.tile(*TILE) == (b"new tile", None)
    assert server.ranges()[1] == "bytes=0-16383"
    assert len(server.requests) == 3


async def test_a_smaller_file_is_read_again(server: RangeServer) -> None:
    """A replaced file shorter than the old tile's offset: the host answers
    416, without any ETag to compare."""
    server.etag = None
    reader = RemotePMTiles(_record(), URL)
    assert await reader.tile(*TILE) is not None
    server.data = archive({TILE: b"tiny"}, tile_compression=Compression.NONE)
    server.requests.clear()
    assert await reader.tile(*TILE) == (b"tiny", None)
    assert server.ranges()[1] == "bytes=0-16383"


async def test_a_host_without_etag_reads_the_header_after_a_while(
    server: RangeServer,
) -> None:
    server.etag = None
    now = [0.0]
    reader = RemotePMTiles(_record(), URL, clock=lambda: now[0])
    await reader.tile(*TILE)
    await reader.tile(*TILE)
    assert len(server.requests) == 3
    now[0] = remote_pmtiles.READER_MAX_AGE_SECONDS + 1
    await reader.tile(*TILE)
    assert server.ranges()[3] == "bytes=0-16383"


async def test_a_small_file_on_a_host_that_ignores_ranges_is_served(
    server: RangeServer,
) -> None:
    server.ignore_range = True
    reader = RemotePMTiles(_record(), URL)
    assert await reader.tile(*TILE) == (_expected(server.data, *TILE), "gzip")
    # A file past the header read's size is not taken whole.
    server.data = _leafy()
    with pytest.raises(UpstreamError):
        await RemotePMTiles(_record(), URL).tile(8, 0, 0)


async def test_a_range_answered_short_is_refused(server: RangeServer) -> None:
    reader = RemotePMTiles(_record(), URL)
    await reader.tile(*TILE)
    server.short = True
    with pytest.raises(PMTilesRefused):
        await reader.tile(*TILE)


@pytest.mark.parametrize(
    "data",
    [
        b"<html>not a file</html>" * 20,
        b"PMTiles\x02" + bytes(200),
        archive({(0, 0, 0): b"png"}, tile_type=TileType.PNG),
    ],
    ids=["html", "v2", "png"],
)
async def test_files_that_are_no_vector_pmtiles_are_refused(
    server: RangeServer, data: bytes
) -> None:
    server.data = data
    with pytest.raises(PMTilesRefused):
        await RemotePMTiles(_record(), URL).tile(0, 0, 0)


async def test_a_directory_bomb_is_refused(server: RangeServer) -> None:
    good = archive({(0, 0, 0): b"x"})
    bomb = gzip.compress(bytes(64 * 2**20))
    header = Reader(MemorySource(good)).header()
    header = {**header, "root_length": len(bomb), "metadata_offset": 127 + len(bomb)}
    server.data = serialize_header(header) + bomb
    started = time.monotonic()
    with pytest.raises(PMTilesRefused, match=remote_pmtiles.TOO_LARGE):
        await RemotePMTiles(_record(), URL).tile(0, 0, 0)
    assert time.monotonic() - started < 1


def _with_root(root: bytes, internal: Compression, max_zoom: int = 0) -> bytes:
    """A file whose root directory is ``root``, right after the header."""
    header = Reader(MemorySource(archive({(0, 0, 0): b"x"}))).header()
    header = {
        **header,
        "internal_compression": internal,
        "root_length": len(root),
        "metadata_offset": 127 + len(root),
        "metadata_length": 0,
        "max_zoom": max_zoom,
    }
    return serialize_header(header) + root


@pytest.mark.parametrize(
    ("root", "internal"),
    [
        (b"\xff" * 4000, Compression.NONE),
        # 4 KiB on the wire, 4 MiB of continuation bytes decoded.
        (gzip.compress(b"\xff" * (4 * 2**20 - 16)), Compression.GZIP),
        # Ten-byte varints whose values pass 64 bits.
        (
            b"\x01" + b"\x00" + b"\x01" + b"\x01" + b"\xff" * 9 + b"\x7f",
            Compression.NONE,
        ),
    ],
    ids=["raw", "gzip", "past 64 bits"],
)
async def test_a_long_varint_is_refused_at_once_and_remembered(
    server: RangeServer, root: bytes, internal: Compression
) -> None:
    server.data = _with_root(root, internal)
    assert len(server.data) <= 16384
    reader = RemotePMTiles(_record(), URL)
    started = time.monotonic()
    with pytest.raises(PMTilesRefused, match=remote_pmtiles.UNREADABLE):
        await reader.tile(0, 0, 0)
    assert time.monotonic() - started < 0.5
    # The refusal is answered again without reading the file.
    for _ in range(3):
        with pytest.raises(PMTilesRefused, match=remote_pmtiles.UNREADABLE):
            await reader.tile(0, 0, 0)
    assert len(server.requests) == 1


def test_the_varint_cap_holds_against_the_reviewers_worst_case() -> None:
    started = time.monotonic()
    with pytest.raises(PMTilesRefused):
        remote_pmtiles._entries(b"\xff" * 400_000 + b"\x00", Compression.NONE)
    assert time.monotonic() - started < 0.1


async def test_a_tile_past_the_limit_is_refused_unread(
    server: RangeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote_pmtiles, "TILE_MAX", 100)
    with pytest.raises(PMTilesRefused):
        await RemotePMTiles(_record(), URL).tile(*TILE)
    assert len(server.requests) == 1


async def test_an_entry_outside_the_tile_data_is_refused_unread(
    server: RangeServer,
) -> None:
    data = archive({(0, 0, 0): b"tile"})
    header = Reader(MemorySource(data)).header()
    # The tile data part says it is shorter than the tile.
    header = {**header, "tile_data_length": 2}
    server.data = serialize_header(header) + data[127:]
    with pytest.raises(PMTilesRefused):
        await RemotePMTiles(_record(), URL).tile(0, 0, 0)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("compression", "encoding"),
    [
        (Compression.NONE, None),
        (Compression.BROTLI, "br"),
        (Compression.ZSTD, "zstd"),
    ],
)
async def test_tile_bytes_go_as_stored_with_their_coding(
    server: RangeServer, compression: Compression, encoding: str | None
) -> None:
    server.data = archive({(0, 0, 0): b"stored bytes"}, tile_compression=compression)
    assert await RemotePMTiles(_record(), URL).tile(0, 0, 0) == (
        b"stored bytes",
        encoding,
    )


async def test_unknown_tile_compression_reads_the_gzip_magic(
    server: RangeServer,
) -> None:
    zipped = gzip.compress(b"mvt")
    server.data = archive(
        {(0, 0, 0): zipped, (1, 0, 0): b"mvt"}, tile_compression=Compression.UNKNOWN
    )
    reader = RemotePMTiles(_record(), URL)
    assert await reader.tile(0, 0, 0) == (zipped, "gzip")
    assert await reader.tile(1, 0, 0) == (b"mvt", None)


async def test_uncompressed_directories_are_read(server: RangeServer) -> None:
    server.data = archive({(0, 0, 0): b"a", (1, 1, 0): b"b"}, internal=Compression.NONE)
    reader = RemotePMTiles(_record(), URL)
    assert await reader.tile(1, 1, 0) == (b"b", "gzip")


async def test_concurrent_cold_tiles_share_one_header_read(server: RangeServer) -> None:
    import asyncio

    reader = RemotePMTiles(_record(), URL)
    await asyncio.gather(*(reader.tile(*TILE) for _ in range(5)))
    assert server.ranges().count("bytes=0-16383") == 1


def test_readers_are_kept_per_connection_and_version() -> None:
    first = remote_pmtiles.remote_pmtiles(_record(), URL)
    assert remote_pmtiles.remote_pmtiles(_record(), URL) is first
    newer = remote_pmtiles.remote_pmtiles(_record(version=2), URL)
    assert newer is not first
    # The older version's reader is gone.
    assert list(remote_pmtiles._readers) == [(CONN, 2)]
    for n in range(PMTILES_READERS_MAX + 5):
        record = _record()
        other = ConnectionRecord(**{**record.__dict__, "id": UUID(int=n)})
        remote_pmtiles.remote_pmtiles(other, URL)
    assert len(remote_pmtiles._readers) == PMTILES_READERS_MAX
