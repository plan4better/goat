"""Request and response bodies of the connections gateway's inspect,
resolve, layer and connection access, and layer bounds routes.

A typed password or key arrives as ``SecretStr`` and never leaves: no
response model has a field for it, and a body that fails validation is
answered without its values (``geoapi.main``'s validation handler, and the
routes build their 422 without input). Validator messages never repeat a
value.
"""

import base64
import re
from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from goatlib.connections.model import Delivery, FailureReason, Kind
from pydantic import BaseModel, Field, SecretStr, model_validator

AuthKind = Literal["none", "basic", "api_key"]

URL_MAX_CHARS = 4096
# Courier documents one inspect request carries at most: a service asks for
# two per round (WMS: its capabilities, then the WFS capabilities).
MAX_DOCUMENTS = 6
# An HTTP token (RFC 7230 tchar): the name a key travels under, as a query
# parameter or a header, as core validates it.
HTTP_TOKEN_PATTERN = r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$"
# Standard base64: the alphabet, then at most two padding characters.
_BASE64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")


class CourierDocument(BaseModel):
    """A document the browser fetched because our server could not reach
    the service: its raw bytes in base64, never decoded text (a browser's
    ``Response.text()`` ignores the XML prolog's encoding), or how the
    request failed."""

    url: str = Field(max_length=URL_MAX_CHARS)
    status: int | None = Field(default=None, ge=100, le=599)
    body_base64: str | None = None
    content_type: str | None = Field(default=None, max_length=256)
    failure: Literal["network"] | None = None

    @model_validator(mode="after")
    def _base64_shape(self) -> Self:
        """Only the shape is checked here: a document is decoded when the
        engine asks for it (``body``), so one it never names costs nothing."""
        text = self.body_base64
        if text is not None and (len(text) % 4 or not _BASE64.fullmatch(text)):
            raise ValueError("The document is not valid base64")
        return self

    def body(self) -> bytes | None:
        """The document's bytes as the browser received them; ``ValueError``
        for base64 the shape check let through but cannot be decoded."""
        if self.body_base64 is None:
            return None
        return base64.b64decode(self.body_base64, validate=True)


class InspectRequest(BaseModel):
    url: str = Field(min_length=1, max_length=URL_MAX_CHARS)
    kind: Kind | None = None
    # None: no sign-in, or a saved connection's stored one. A kind: the
    # sign-in typed here; "none" with a saved connection reads it without
    # its stored sign-in.
    auth_kind: AuthKind | None = None
    username: str | None = Field(default=None, max_length=1024)
    password: SecretStr | None = Field(default=None, max_length=4096)
    key: SecretStr | None = Field(default=None, max_length=4096)
    api_key_in: Literal["query", "header"] = "query"
    api_key_name: str = Field(default="apikey", pattern=HTTP_TOKEN_PATTERN)
    # A saved connection: its stored address and sign-in.
    connection_id: UUID | None = None
    # The form of the description in the answer.
    delivery: Delivery | None = None
    documents: list[CourierDocument] = Field(default=[], max_length=MAX_DOCUMENTS)
    # Read the service even when a stored description exists.
    refresh: bool = False


class InspectResult(BaseModel):
    state: Literal["described", "need_documents", "failed"]
    # The documents the browser fetches and posts back.
    need: list[str] = []
    # The description as a browser receives it (``for_browser``).
    description: dict[str, Any] | None = None
    # "stored": answered from the stored description, nothing read now.
    fetched_by: Literal["server", "browser", "stored"] | None = None
    # When the description in the answer was read.
    described_at: datetime | None = None
    # What the browser probes to choose the delivery: the first capabilities
    # URL, or tile 0/0/0 of a tile template.
    probe_url: str | None = None
    failure: FailureReason | None = None
    upstream_status: int | None = None
    # The service's own error text, redacted.
    detail: str | None = None


class ResolveRequest(BaseModel):
    # As the browser received it from the inspect route (browser form).
    description: dict[str, Any]
    resources: list[dict[str, Any]] = Field(min_length=1, max_length=500)


class ResolvedLayer(BaseModel):
    offered: bool
    url: str | None = None
    legend_urls: list[str] = []
    # The resource with the service's defaults filled in, as the template
    # was built from it; None when the resource is not offered.
    resource: dict[str, Any] | None = None
    # For a resource naming one service layer: the styles that layer offers,
    # as ``{name, title, legend_url}``.
    styles: list[dict[str, Any]] = []
    # WMS: the size in pixels of the images ``url`` asks for, which the map
    # draws each at (``MapRequest.tile_size``); None for the other kinds.
    tile_size: int | None = None


class ResolveResult(BaseModel):
    results: list[ResolvedLayer]


class LayerAccessRead(BaseModel):
    """The signed paths a map loads a server delivered layer from, or the
    preview of service layers of a server delivered connection, relative to
    geoapi's root. ``tiles`` keeps the ``{z}``, ``{x}`` and ``{y}``
    placeholders; ``legends`` holds one path per legend of the layer and
    style (a preview: per service layer with a style and a legend). Both
    stop working at ``expires_at`` (epoch seconds). ``tile_size`` is the
    size in pixels of the images a WMS tile path answers with, which the map
    draws each at; None for the other kinds, whose service decides it."""

    tiles: str
    legends: list[str]
    expires_at: int
    tile_size: int | None = None


class BoundsRequest(BaseModel):
    # Courier documents, as for the inspect route; none on the first call.
    documents: list[CourierDocument] = Field(default=[], max_length=MAX_DOCUMENTS)


class BoundsRead(BaseModel):
    state: Literal["described", "need_documents", "failed"]
    # WGS84 west, south, east, north of the layer's service layers (of a COG,
    # its file's); None when the description (or the file) gives none.
    bbox: tuple[float, float, float, float] | None = None
    # The documents the browser fetches and posts back.
    need: list[str] = []
