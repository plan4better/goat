"""Cloud Optimised GeoTIFF links: a ``.tif`` address is the layer."""

from typing import ClassVar

from goatlib.connections.model import Kind, ServiceDescription, ServiceRefused
from goatlib.connections.ogc import direct_description, file_stem, http_address
from goatlib.connections.xyz import DirectAdapter


class CogAdapter(DirectAdapter):
    kind: ClassVar[Kind] = "cog"

    def detect(self, address: str) -> ServiceDescription | None:
        """An http or https address whose path ends in ``.tif`` or ``.tiff``
        (any case), named after the file."""
        try:
            split = http_address(address)
        except ServiceRefused:
            return None
        if not split.path.lower().endswith((".tif", ".tiff")):
            return None
        return direct_description("cog", address, file_stem(split))


ADAPTER = CogAdapter()
