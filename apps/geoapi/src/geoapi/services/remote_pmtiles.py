"""PMTiles files of saved connections, read by byte range.

A PMTiles connection is always delivered through GOAT: the gateway reads the
file's header and directories by range and answers ``{z}/{x}/{y}`` with the
tile's bytes as stored, with the ``Content-Encoding`` the header names for
them. Every read goes through the gateway's ``UpstreamClient`` (the address
guard on every hop, the pinned address, the sign-in signed for the
connection's host alone, the limits), as a range built by
``description_cache.range_request``, the rule the description reads use too.

Decoding follows the ``pmtiles`` package, as ``tile_service``'s
``CachedPMTilesReader`` does for GOAT's own files: its header reader, tile ids
and directory search. The package's entry layout is read here: its own
``deserialize_directory`` inflates without a bound and only gzip, and its
varints have no length limit, while the file belongs to someone else. A
directory is decompressed within ``DIRECTORY_DECODED_MAX``, its varints are
read 10 bytes at most, and a large one is decoded off the event loop.

A reader keeps the file's first ``PMTILES_HEADER_BYTES`` (header and, as the
format places it, the root directory) and its leaf directories, within
``DIRECTORY_CACHE_MAX``, while the file stays the same. Every range answer's
``ETag`` is compared with the one the header read gave: another one, or a
range past the end of the file (416), means the file was replaced, and the
reader reads the header again. Whatever the host sends, the header is read
again after ``READER_MAX_AGE_SECONDS``. A file that cannot be served is
answered so for ``REFUSED_SECONDS`` without reading it again, one that keeps
changing for ``KEEPS_CHANGING_SECONDS``. Readers are
kept per pod, at most ``PMTILES_READERS_MAX``, per connection and version (an
address or sign-in change is a new version).
"""

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from goatlib.connections.documents import DocumentRefused
from goatlib.connections.fetch import (
    RANGE_LIMITS,
    Limits,
    UpstreamError,
    UpstreamResponse,
)
from goatlib.connections.model import ServiceRefused
from goatlib.connections.mvt import GZIP_MAGIC, gunzip
from goatlib.connections.vector_tiles import (
    PMTILES_HEADER_BYTES,
    RANGE_FRAGMENT,
    TILE_MAX,
)
from pmtiles.tile import (
    Compression,
    Entry,
    MagicNumberNotFound,
    SpecVersionUnsupported,
    TileType,
    deserialize_header,
    find_tile,
    zxy_to_tileid,
)

from geoapi.services import gateway_state
from geoapi.services.connection_store import ConnectionRecord
from geoapi.services.description_cache import range_request

logger = logging.getLogger(__name__)

PMTILES_READERS_MAX = 64
# A directory decompressed, at most; a leaf of a planet-sized file is well
# below it.
DIRECTORY_DECODED_MAX = 4 * 2**20
# What one decoded directory entry holds in memory, at most: a ``pmtiles``
# ``Entry`` (four ints in slots) and its list slot, every int its own and as
# large as the decoder takes (tile id and offset below 2**64, length and run
# length up to 2**70): tracemalloc over 20,000 entries gives 225 bytes; a
# planet-sized file's values give 172.
ENTRY_BYTES = 232
# The decoded directories one reader keeps, root and leaves, counted at
# ``ENTRY_BYTES`` each; leaves beyond it go least recently used first. The
# file belongs to someone else, so its directories get a budget, as a read of
# a service does (goatlib's ``INSPECT_MAX_BYTES``): ``PMTILES_READERS_MAX``
# readers hold 1.5 GiB at most. A large file's leaf holds tens of thousands
# of entries, a few MiB.
DIRECTORY_CACHE_MAX = 24 * 2**20
# The entries one directory may hold (about 108,000), so every directory fits
# the budget.
DIRECTORY_ENTRIES_MAX = DIRECTORY_CACHE_MAX // ENTRY_BYTES
# A directory of more entries than this is decoded on a thread, whatever
# its size on the wire (a few hundred gzip bytes can hold the most entries):
# decoding takes about 1.4 microseconds an entry (measured: 4096 entries
# 5.6 ms, 8192 entries 11.6 ms, 112,347 entries 217 ms), so what is decoded
# at once stays under 10 ms. Its gunzip is bounded and runs at once.
DECODE_INLINE_ENTRIES = 4096
READER_MAX_AGE_SECONDS = 3600
# How long a file that cannot be served is answered so without a read.
REFUSED_SECONDS = 300
# How long a file that keeps changing while it is read (an ETag that differs
# on every answer) is answered so: one set of reads a minute, and a file
# really replaced is served again within a minute.
KEEPS_CHANGING_SECONDS = 60
# Leaves a reader remembers as refused (about 100 bytes each), the oldest
# forgotten first.
REFUSED_LEAVES_MAX = 1024
# The root directory and at most three levels of leaves (the format's limit).
DIRECTORY_DEPTH_MAX = 4
HEADER_LENGTH = 127
# The header read: the header and, as the format places it, the root.
HEADER_LIMITS = Limits(PMTILES_HEADER_BYTES, 20, (), accept="*/*")
# A tile's bytes: any content type, at most a tile's size.
TILE_RANGE_LIMITS = Limits(TILE_MAX, 20, (), accept="*/*")
# The tile codings a browser is told about: the bytes stay as stored.
_ENCODINGS: dict[Compression, str] = {
    Compression.GZIP: "gzip",
    Compression.BROTLI: "br",
    Compression.ZSTD: "zstd",
}
# Directories the reader can decompress.
_INTERNAL = frozenset({Compression.UNKNOWN, Compression.NONE, Compression.GZIP})


class PMTilesRefused(Exception):
    """The file cannot be served: no PMTiles v3 of vector tiles, a directory
    or tile outside the parts the header names, a range answered with other
    bytes, a tile past ``TILE_MAX``. The message is fixed and names no
    address."""


class _Changed(Exception):
    """A range answered with another ``ETag`` than the header read."""


@dataclass
class _Head:
    """What one read of the header gives, for one version of the file."""

    header: dict[str, Any]
    etag: str | None
    # The first bytes of the file, as read.
    data: bytes
    root: list[Entry]
    loaded_at: float
    leaves: OrderedDict[tuple[int, int], list[Entry]] = field(
        default_factory=OrderedDict
    )
    # A leaf being read, shared by the tiles that need it.
    loading: dict[tuple[int, int], "asyncio.Task[list[Entry]]"] = field(
        default_factory=dict
    )
    # What the root and the leaves kept hold, at ``ENTRY_BYTES`` an entry.
    cached: int = 0
    # Leaves that could not be served, with the refusal: not read again.
    # At most ``REFUSED_LEAVES_MAX``, the oldest forgotten first.
    refused: OrderedDict[tuple[int, int], str] = field(default_factory=OrderedDict)


# A varint of a PMTiles directory: at most 10 bytes (64 bits).
_VARINT_MAX_BYTES = 10
_U64 = 2**64
UNREADABLE = "A directory cannot be read"
TOO_LARGE = "A directory is larger than allowed"


class _Malformed(Exception):
    pass


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    """The varint at ``pos`` and the position after it, as goatlib's
    ``connections.mvt._varint`` reads a tile's (the two worlds share no
    code). ``pmtiles.tile.read_varint`` reads any length, in time growing with
    the square of it."""
    value = 0
    end = len(buf)
    for shift in range(0, 7 * _VARINT_MAX_BYTES, 7):
        if pos >= end:
            raise _Malformed
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
    raise _Malformed


def _inflated(raw: bytes, compression: Compression) -> bytes:
    """A directory's bytes decompressed within ``DIRECTORY_DECODED_MAX``."""
    if compression == Compression.GZIP or (
        compression == Compression.UNKNOWN and raw[: len(GZIP_MAGIC)] == GZIP_MAGIC
    ):
        try:
            return bytes(gunzip(raw, DIRECTORY_DECODED_MAX))
        except DocumentRefused:
            raise PMTilesRefused(TOO_LARGE) from None
        except ServiceRefused:
            raise PMTilesRefused(UNREADABLE) from None
    return raw


def _count(raw: bytes) -> int:
    """The number of entries a decompressed directory names, at most
    ``DIRECTORY_ENTRIES_MAX``."""
    try:
        count, _ = _varint(raw, 0)
    except _Malformed:
        raise PMTilesRefused(UNREADABLE) from None
    if count > DIRECTORY_ENTRIES_MAX:
        raise PMTilesRefused(TOO_LARGE)
    return count


def _entries(raw: bytes, compression: Compression) -> list[Entry]:
    """A directory's entries, the layout of ``pmtiles.tile.deserialize_directory``
    read from bytes decompressed within ``DIRECTORY_DECODED_MAX``: at most
    ``DIRECTORY_ENTRIES_MAX`` of them, every varint and value within 64
    bits."""
    return _parsed(_inflated(raw, compression))


def _parsed(raw: bytes) -> list[Entry]:
    """``_entries`` of a decompressed directory."""
    count = _count(raw)
    try:
        _, pos = _varint(raw, 0)
        # Four varints of a byte at least per entry.
        if count * 4 > len(raw) - pos:
            raise PMTilesRefused(UNREADABLE)
        entries: list[Entry] = []
        last_id = 0
        for _ in range(count):
            delta, pos = _varint(raw, pos)
            last_id += delta
            entries.append(Entry(last_id, 0, 0, 0))
        for entry in entries:
            entry.run_length, pos = _varint(raw, pos)
        for entry in entries:
            entry.length, pos = _varint(raw, pos)
        for index, entry in enumerate(entries):
            value, pos = _varint(raw, pos)
            if index > 0 and value == 0:
                before = entries[index - 1]
                entry.offset = before.offset + before.length
            else:
                entry.offset = value - 1
            if entry.offset >= _U64 or entry.tile_id >= _U64:
                raise _Malformed
    except _Malformed:
        raise PMTilesRefused(UNREADABLE) from None
    return entries


async def _decoded(raw: bytes, compression: Compression) -> list[Entry]:
    """``_entries``: decompressed at once, its entries read on a thread when
    the directory names more than ``DECODE_INLINE_ENTRIES``."""
    inflated = _inflated(raw, compression)
    if _count(inflated) > DECODE_INLINE_ENTRIES:
        return await asyncio.to_thread(_parsed, inflated)
    return _parsed(inflated)


def _encoding(compression: Compression, data: bytes) -> str | None:
    """The ``Content-Encoding`` of a tile's bytes as stored: the header's
    tile compression; for an unknown one, gzip when the bytes say so."""
    if compression == Compression.UNKNOWN:
        return "gzip" if data[: len(GZIP_MAGIC)] == GZIP_MAGIC else None
    return _ENCODINGS.get(compression)


def _within(offset: int, length: int, size: int, most: int) -> bool:
    """Whether ``length`` bytes at ``offset`` of a part of ``size`` bytes
    lie inside it and are no more than ``most``."""
    return 0 <= offset and 0 < length <= most and offset + length <= size


class RemotePMTiles:
    """One PMTiles file of a connection, read by range with the
    connection's sign-in."""

    def __init__(
        self,
        connection: ConnectionRecord,
        url: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.connection = connection
        self.url = url
        self._clock = clock
        self._head: _Head | None = None
        self._loading: asyncio.Task[_Head] | None = None
        # The refusal of the last header read (or of a file that kept
        # changing) and until when it holds.
        self._refused: tuple[float, PMTilesRefused] | None = None

    async def tile(self, z: int, x: int, y: int) -> tuple[bytes, str | None] | None:
        """Tile z/x/y: its bytes as stored and their ``Content-Encoding``;
        None for a tile the file does not hold. ``UpstreamError`` when a
        read fails, ``PMTilesRefused`` when the file cannot be served. A
        file replaced meanwhile is read again once."""
        for _ in range(2):
            head = None
            try:
                head = await self._loaded()
                return await self._tile(head, z, x, y)
            except _Changed:
                if head is None or self._head is head:
                    self._head = None
        error = PMTilesRefused("The file keeps changing")
        self._refused = (self._clock() + KEEPS_CHANGING_SECONDS, error)
        raise error

    async def _loaded(self) -> _Head:
        """The header read, read again past ``READER_MAX_AGE_SECONDS``;
        concurrent callers share one read. A refusal is raised again while
        it holds (``REFUSED_SECONDS``, ``KEEPS_CHANGING_SECONDS``) without a
        read."""
        head = self._head
        if head is not None and self._clock() - head.loaded_at < READER_MAX_AGE_SECONDS:
            return head
        refused = self._refused
        if refused is not None and self._clock() < refused[0]:
            raise PMTilesRefused(str(refused[1]))
        task = self._loading
        if task is None:
            task = asyncio.create_task(self._load())
            self._loading = task
            task.add_done_callback(self._load_done)
        # A caller that goes away leaves the read running for the others.
        return await asyncio.shield(task)

    def _load_done(self, done: "asyncio.Task[_Head]") -> None:
        if self._loading is done:
            self._loading = None
        if done.cancelled():
            return
        error = done.exception()
        if error is None:
            self._head = done.result()
            self._refused = None
        elif isinstance(error, PMTilesRefused):
            self._refused = (self._clock() + REFUSED_SECONDS, error)

    async def _load(self) -> _Head:
        response = await self._read(0, PMTILES_HEADER_BYTES, HEADER_LIMITS, etag=None)
        data = self._body(response, 0, PMTILES_HEADER_BYTES, whole=False)
        if len(data) < HEADER_LENGTH:
            raise PMTilesRefused("The file is no PMTiles file")
        try:
            header = dict(deserialize_header(data[:HEADER_LENGTH]))
        except (MagicNumberNotFound, SpecVersionUnsupported, ValueError):
            raise PMTilesRefused("The file is no PMTiles v3 file") from None
        if header["tile_type"] != TileType.MVT:
            raise PMTilesRefused("The file holds no vector tiles")
        if header["internal_compression"] not in _INTERNAL:
            raise PMTilesRefused("The file's directories cannot be read")
        etag = response.etag
        offset, length = header["root_offset"], header["root_length"]
        if _within(offset, length, len(data), len(data)):
            raw = data[offset : offset + length]
        else:
            if not 0 < length <= RANGE_LIMITS.max_bytes:
                raise PMTilesRefused(UNREADABLE)
            read = await self._read(offset, length, RANGE_LIMITS, etag=etag)
            raw = self._body(read, offset, length)
        root = await _decoded(raw, header["internal_compression"])
        return _Head(
            header, etag, data, root, self._clock(), cached=len(root) * ENTRY_BYTES
        )

    async def _tile(
        self, head: _Head, z: int, x: int, y: int
    ) -> tuple[bytes, str | None] | None:
        header = head.header
        if not header["min_zoom"] <= z <= header["max_zoom"]:
            return None
        tile_id = zxy_to_tileid(z, x, y)
        directory = head.root
        for depth in range(DIRECTORY_DEPTH_MAX):
            entry = find_tile(directory, tile_id)
            if entry is None:
                return None
            if entry.run_length > 0:
                if not _within(
                    entry.offset, entry.length, header["tile_data_length"], TILE_MAX
                ):
                    raise PMTilesRefused("A tile is past TILE_MAX or outside the tiles")
                start = header["tile_data_offset"] + entry.offset
                response = await self._read(
                    start, entry.length, TILE_RANGE_LIMITS, etag=head.etag
                )
                data = self._body(response, start, entry.length)
                return data, _encoding(header["tile_compression"], data)
            if depth == DIRECTORY_DEPTH_MAX - 1:
                raise PMTilesRefused("The directories nest deeper than allowed")
            directory = await self._leaf(head, entry.offset, entry.length)
        raise AssertionError("the last level returns or raises")

    async def _leaf(self, head: _Head, offset: int, length: int) -> list[Entry]:
        """The leaf directory, kept or read; tiles that need the same leaf
        at once share one read."""
        key = (offset, length)
        held = head.leaves.get(key)
        if held is not None:
            head.leaves.move_to_end(key)
            return held
        if key in head.refused:
            raise PMTilesRefused(head.refused[key])
        task = head.loading.get(key)
        if task is None:
            task = asyncio.create_task(self._read_leaf(head, offset, length))
            head.loading[key] = task

            def forget(done: "asyncio.Task[list[Entry]]") -> None:
                if head.loading.get(key) is done:
                    del head.loading[key]
                if done.cancelled():
                    return
                error = done.exception()
                if isinstance(error, PMTilesRefused):
                    head.refused[key] = str(error)
                    while len(head.refused) > REFUSED_LEAVES_MAX:
                        head.refused.popitem(last=False)

            task.add_done_callback(forget)
        return await asyncio.shield(task)

    async def _read_leaf(self, head: _Head, offset: int, length: int) -> list[Entry]:
        """Reads and keeps a leaf; the one writer of ``head.leaves`` and
        ``head.cached`` for it."""
        header = head.header
        key = (offset, length)
        if not _within(
            offset, length, header["leaf_directory_length"], RANGE_LIMITS.max_bytes
        ):
            raise PMTilesRefused("A directory lies outside the file's directories")
        start = header["leaf_directory_offset"] + offset
        if start + length <= len(head.data):
            raw = head.data[start : start + length]
        else:
            response = await self._read(start, length, RANGE_LIMITS, etag=head.etag)
            raw = self._body(response, start, length)
        entries = await _decoded(raw, header["internal_compression"])
        head.leaves[key] = entries
        head.cached += len(entries) * ENTRY_BYTES
        # Within DIRECTORY_CACHE_MAX; the new leaf goes too when it does not
        # fit beside the root, and is used for this tile only.
        while head.cached > DIRECTORY_CACHE_MAX and head.leaves:
            _, dropped = head.leaves.popitem(last=False)
            head.cached -= len(dropped) * ENTRY_BYTES
        return entries

    async def _read(
        self, start: int, length: int, limits: Limits, *, etag: str | None
    ) -> UpstreamResponse:
        """The range of ``length`` bytes at ``start``, once more when the
        service closed a kept-alive connection first. ``_Changed`` when the
        answer names another ``ETag`` than ``etag``, or a range past the
        header is not satisfiable (416)."""
        client = gateway_state.upstream_client
        if client is None:
            raise UpstreamError(503, "refused", "The gateway is not ready")
        url, headers = range_request(
            f"{self.url}{RANGE_FRAGMENT}{start}-{start + length - 1}"
        )
        connection = self.connection
        for attempt in range(2):
            try:
                response = await client.get(
                    url,
                    auth=connection.auth,
                    limits=limits,
                    connection_id=connection.id,
                    extra_headers=headers,
                )
                break
            except UpstreamError as error:
                if error.upstream_status == 416 and start > 0:
                    # Past the end of the file as it is now: one replaced
                    # by a smaller file.
                    raise _Changed from None
                if attempt or not error.retryable:
                    raise
        if etag is not None and response.etag is not None and response.etag != etag:
            raise _Changed
        return response

    @staticmethod
    def _body(
        response: UpstreamResponse, start: int, length: int, *, whole: bool = True
    ) -> bytes:
        """The bytes of the range: a 206 holds them, a 200 (a server that
        ignores ``Range``) the whole file. ``whole``: exactly ``length``
        bytes, else up to that many (the header read of a smaller file)."""
        data: bytes
        if response.status == 206:
            data = response.body
        elif response.status == 200:
            data = response.body[start : start + length]
        else:
            raise PMTilesRefused("A range was answered without its bytes")
        if len(data) > length or (whole and len(data) != length):
            raise PMTilesRefused("A range was answered with other bytes")
        return data


# (connection id, version) -> its reader. Least recently used first.
_readers: OrderedDict[tuple[UUID, int], RemotePMTiles] = OrderedDict()


def remote_pmtiles(connection: ConnectionRecord, url: str) -> RemotePMTiles:
    """The pod's reader of the connection's file at ``url``, for the
    connection's version (an address or sign-in change is another
    version): kept for the ``PMTILES_READERS_MAX`` connections drawn last.
    A newer version replaces the readers of older ones."""
    key = (connection.id, connection.version)
    reader = _readers.get(key)
    if reader is not None and reader.url == url:
        _readers.move_to_end(key)
        return reader
    for held in [held for held in _readers if held[0] == connection.id]:
        if held[1] <= connection.version:
            del _readers[held]
    reader = RemotePMTiles(connection, url)
    _readers[key] = reader
    while len(_readers) > PMTILES_READERS_MAX:
        _readers.popitem(last=False)
    return reader
