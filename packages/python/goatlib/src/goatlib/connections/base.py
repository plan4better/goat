"""The interface every kind of service implements.

An adapter knows one kind (WMS, WMTS, WFS, XYZ, COG) and never fetches: it
names the documents it needs, the caller (geoapi, a tools worker, or a browser
carrying them) fetches them, and the adapter reads what came back. A later
kind plugs in with one more module implementing ``Adapter``.
"""

from collections.abc import Mapping, Sequence
from typing import ClassVar, Protocol

from pydantic import BaseModel

from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    Kind,
    MapRequest,
    ServiceDescription,
)
from goatlib.connections.resources import LayerResource


class Adapter(Protocol):
    kind: ClassVar[Kind]
    resource_model: ClassVar[type[BaseModel]]

    def detect(self, address: str) -> ServiceDescription | None:
        """The description of a direct address; None when documents must be read."""
        ...

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        """The URLs to fetch next, given those fetched so far; [] when done."""
        ...

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The description the documents give; ``ServiceRefused`` when they give none."""
        ...

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        """The resource of the named layers with the service's defaults."""
        ...

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """What the map loads for the resource; None when it is not offered.

        Callers pass ``inspect.service_host(connection.url)`` as
        ``connection_host``: the host with a subdomain placeholder filled as
        the template fills it (``address.one_subdomain``). An adapter whose
        requests can name another host than the connection's (WMS, WMTS)
        refuses server delivery for a request on any other host, and for any
        request when it is None.
        """
        ...
