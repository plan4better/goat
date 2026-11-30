"""No adapter reaches the network: every fixture is read through
``inspect_step`` with every document supplied and sockets disabled."""

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from goatlib.connections.inspect import MAX_ROUNDS, Described, inspect_step
from goatlib.connections.model import FetchedDocument

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "connections"

# An address per kind that names it, so the first request asks for that kind.
ADDRESSES = {
    "wms": "https://geo.example.org/wms",
    "wmts": "https://geo.example.org/wmts",
    "wfs": "https://geo.example.org/wfs",
}
DIRECT = (
    "https://tile.example.org/{z}/{x}/{y}.png",
    "https://{s}.tile.example.org/{z}/{x}/{-y}.png",
    "https://data.example.org/dem.tif",
    "https://geo.example.org/wmts/roads/{TileMatrix}/{TileRow}/{TileCol}.png",
)


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("an adapter reached the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield


def test_the_network_is_off(no_network: None) -> None:
    with pytest.raises(AssertionError):
        socket.getaddrinfo("geo.example.org", 443)
    with socket.socket() as sock, pytest.raises(AssertionError):
        sock.connect(("127.0.0.1", 9))


@pytest.mark.parametrize(
    "path", sorted(FIXTURES.glob("*.xml")), ids=lambda path: path.name
)
def test_every_fixture_is_read_without_the_network(
    no_network: None, path: Path
) -> None:
    kind = path.name.split("-")[0]
    address = ADDRESSES[kind]
    # The first document asked for is the fixture; any further one (the WFS
    # a WMS address may also offer) is a WFS capabilities document.
    later = (FIXTURES / "wfs-2.0.0.xml").read_bytes()
    documents: dict[str, FetchedDocument] = {}
    for _ in range(MAX_ROUNDS + 1):
        step = inspect_step(address, kind=None, documents=documents)
        if isinstance(step, Described):
            assert step.description.kind == kind
            assert step.description.layers
            return
        for url in step.urls:
            body = later if documents else path.read_bytes()
            documents[url] = FetchedDocument(url=url, status=200, body=body)
    raise AssertionError(f"{path.name}: more than {MAX_ROUNDS} rounds")


@pytest.mark.parametrize("address", DIRECT)
def test_direct_addresses_need_no_network(no_network: None, address: str) -> None:
    assert isinstance(inspect_step(address, kind=None, documents={}), Described)
