"""XYZ tile templates, and what every direct address shares.

A direct address is itself the layer: there is no document to read and no
layer to pick, so the adapter only recognises the address and hands it to the
map. ``DirectAdapter`` holds that part for XYZ and COG (``cog.py``).
"""

from collections.abc import Mapping, Sequence
from typing import ClassVar

from pydantic import BaseModel

from goatlib.connections.address import one_subdomain
from goatlib.connections.model import (
    Delivery,
    FetchedDocument,
    Kind,
    MapRequest,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.ogc import direct_description, http_address, url_hostname
from goatlib.connections.resources import EmptyResource, LayerResource


class DirectAdapter:
    """An adapter for addresses that are the layer; subclasses implement ``detect``."""

    kind: ClassVar[Kind]
    resource_model: ClassVar[type[BaseModel]] = EmptyResource

    def detect(self, address: str) -> ServiceDescription | None:
        raise NotImplementedError

    def documents(self, address: str, have: Mapping[str, FetchedDocument]) -> list[str]:
        return []

    def parse(
        self, address: str, documents: Mapping[str, FetchedDocument]
    ) -> ServiceDescription:
        """The description ``detect`` gives; ``ServiceRefused("unrecognised")``
        for an address that is not of this kind."""
        description = self.detect(address)
        if description is None:
            raise ServiceRefused("unrecognised")
        return description

    def default_resource(
        self, description: ServiceDescription, names: Sequence[str]
    ) -> LayerResource:
        return EmptyResource()

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """The address itself, its subdomain placeholder filled with one
        subdomain (``one_subdomain``). A TMS ``{-y}`` stays for whoever fills
        the template."""
        return MapRequest(template=one_subdomain(description.address))


class XyzAdapter(DirectAdapter):
    kind: ClassVar[Kind] = "xyz"

    def detect(self, address: str) -> ServiceDescription | None:
        """An http or https address with ``{z}``, ``{x}`` and ``{y}`` (or the
        TMS ``{-y}``) and no WMTS ``{TileRow}`` or ``{TileCol}``, named after
        its host. The placeholders are looked for in the text as typed; the
        address is read with its subdomain placeholder filled
        (``one_subdomain``), as a ``{switch:a,b}`` list in the host reads as
        a port. A ``{s}`` host keeps its name as typed."""
        try:
            split = http_address(one_subdomain(address))
        except ServiceRefused:
            return None
        try:
            title = url_hostname(http_address(address))
        except ServiceRefused:
            title = url_hostname(split)

        def has(token: str) -> bool:
            return f"{{{token}}}" in address

        if (
            has("z")
            and has("x")
            and (has("y") or has("-y"))
            and not has("TileRow")
            and not has("TileCol")
        ):
            return direct_description("xyz", address, title)
        return None

    def map_request(
        self,
        description: ServiceDescription,
        resource: LayerResource,
        *,
        delivery: Delivery,
        connection_host: str | None,
    ) -> MapRequest | None:
        """The address as typed for the browser, which spreads its tiles over
        every subdomain (``{s}`` and ``{switch:...}``) as it draws; for the
        gateway, which requests one template, with one subdomain
        (``one_subdomain``). A TMS ``{-y}`` stays for whoever fills the
        template."""
        if delivery == "browser":
            return MapRequest(template=description.address)
        return super().map_request(
            description, resource, delivery=delivery, connection_host=connection_host
        )


ADAPTER = XyzAdapter()
