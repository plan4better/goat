"""Request and response shapes of saved connections (connections spec
sections 6 to 8).

The address is a plain string, checked here for an http or https scheme and a
host and otherwise kept as typed: pydantic's ``HttpUrl`` would percent-encode
an XYZ template's ``{z}`` to ``%7Bz%7D``. The sign-in comes in as
``ConnectionSecretIn`` and never goes out: ``ConnectionRead`` has no field for
it, and its display hint only for those who may write the connection.

Read models type ``kind``, ``status`` and the like as plain strings and carry
no length limits, so a row the database holds always reads back (see
``tests/unit/test_read_models_accept_stored_data.py``).
"""

import json
import re
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from goatlib.connections.address import host_of, one_subdomain
from goatlib.connections.model import OgcOffer
from goatlib.connections.resources import (
    OFFERED_STYLES_MAX,
    STYLE_LEGEND_URL_MAX,
    STYLE_TEXT_MAX,
)
from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from core.schemas.content import SharedWith
from core.schemas.keep_updated import ScheduleDefault

ConnectionKind = Literal[
    "wms", "wmts", "xyz", "cog", "wfs", "ogc", "ogcapi_tiles", "vector_tiles"
]
AuthKind = Literal["none", "basic", "api_key"]
Delivery = Literal["browser", "server"]
ConnectionStatus = Literal["ok", "failed", "needs_sign_in", "unknown"]
GranteeType = Literal["user", "team", "organization"]

URL_MAX_LENGTH = 4096
#: The JSON of a connection's `config`, at most.
CONFIG_MAX_BYTES = 4096
#: An HTTP token (RFC 7230 tchar): the name an API key travels under, as a
#: query parameter or a header.
HTTP_TOKEN_PATTERN = r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$"
#: Text without C0 control characters or DEL, for query parameters.
NO_CONTROL_CHARACTERS_PATTERN = r"^[^\x00-\x1f\x7f]*$"

# C0 control characters and DEL. Postgres refuses NUL in text, and the error
# it raises quotes the statement's bound values (an address, a SecretBox
# token), so typed text with them never gets that far.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def check_plain_text(value: str) -> str:
    """The value, or ValueError when it holds a control character. The
    message never repeats the value."""
    if _CONTROL_CHARACTERS.search(value):
        raise ValueError("Control characters are not allowed here")
    return value


def _check_secret_text(value: SecretStr) -> SecretStr:
    check_plain_text(value.get_secret_value())
    return value


#: Typed text that may be stored: no control characters.
PlainText = Annotated[str, AfterValidator(check_plain_text)]
#: A typed secret, held as `SecretStr`: no control characters.
SecretText = Annotated[SecretStr, AfterValidator(_check_secret_text)]


# Legends and offered styles: what a layer drawn from a connection shows of
# its service. The layer schemas (`core.schemas.layer`) re-export them.

#: Legend URLs a new layer may carry, at most.
LEGEND_URLS_MAX = 50


def check_legend_url(value: str) -> str:
    """The legend URL as typed; ValueError unless it is an http or https
    address with a host (and a numeric port, if any) and holds no control
    character. The messages never repeat the URL."""
    try:
        check_plain_text(value)
    except ValueError:
        raise ValueError("A legend URL contains a control character") from None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        parts.port  # noqa: B018 - raises for a port that is not a number
    except ValueError:
        raise ValueError("A legend URL cannot be read") from None
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("A legend URL must be an http or https address")
    return value


#: A legend image's address, shown by the browser: http or https, kept as typed.
LegendUrl = Annotated[
    str, Field(max_length=STYLE_LEGEND_URL_MAX), AfterValidator(check_legend_url)
]


class OfferedStyle(BaseModel):
    """A style the service offers for the layer's one service layer, for the
    style panel's choice (connections spec 9.8)."""

    name: PlainText = Field(..., max_length=STYLE_TEXT_MAX, description="Style name")
    title: PlainText | None = Field(
        None, max_length=STYLE_TEXT_MAX, description="Style title"
    )
    legend_url: LegendUrl | None = Field(
        None, description="Legend of the style; kept for browser delivery only"
    )


def _strings_in(value: Any) -> Iterator[str]:
    """Every string in a JSON value, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings_in(key)
            yield from _strings_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings_in(item)


def check_service_url(value: str) -> str:
    """The address without surrounding blanks; ValueError unless it is an
    http or https address with a host and, if any, a numeric port, and holds
    no control character. An XYZ template is read with its subdomain
    placeholder filled (`one_subdomain`), as a `{switch:a,b}` list in the
    host reads as a port.

    The messages never repeat the address: it may carry a key.
    """
    url = value.strip()
    if _CONTROL_CHARACTERS.search(url):
        raise ValueError("The service address contains a control character")
    try:
        parts = urlsplit(one_subdomain(url))
        host = parts.hostname
        parts.port  # noqa: B018 - raises for a port that is not a number
    except ValueError:
        raise ValueError("The service address cannot be read") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError("The service address must start with http:// or https://")
    if not host:
        raise ValueError("The service address has no host")
    return url


#: A service address as a connection takes it, on create and on an address change.
ServiceUrl = Annotated[
    str,
    Field(min_length=1, max_length=URL_MAX_LENGTH),
    AfterValidator(check_service_url),
]


class ConnectionSecretIn(BaseModel):
    """A sign-in as typed: a user name and password, or a key."""

    username: PlainText | None = Field(default=None, max_length=1024)
    password: SecretText | None = Field(default=None, max_length=4096)
    key: SecretText | None = Field(default=None, max_length=4096)


class ConnectionConfig(BaseModel, extra="allow"):
    """Non secret, kind specific settings, stored as sent: no control
    characters in any string, at most `CONFIG_MAX_BYTES` of JSON."""

    version: str | None = None
    title: str | None = None
    api_key_in: Literal["query", "header"] = "query"
    #: The query parameter or header that carries an API key.
    api_key_name: str = Field(default="apikey", pattern=HTTP_TOKEN_PATTERN)
    layer_count: int | None = None

    @model_validator(mode="after")
    def _plain_and_small(self) -> Self:
        data = self.model_dump()
        for text in _strings_in(data):
            check_plain_text(text)
        if len(json.dumps(data, ensure_ascii=False).encode()) > CONFIG_MAX_BYTES:
            raise ValueError("The connection settings are too large")
        return self


_OFFERS = TypeAdapter(list[OgcOffer])

#: The refusal of browser delivery for a PMTiles file (geoapi's inspect
#: answers the same words).
PMTILES_THROUGH_GOAT = "A PMTiles file is delivered through GOAT only"


def is_pmtiles(url: str | None) -> bool:
    """Whether the address is a PMTiles file: its path ends in `.pmtiles`.
    GOAT reads it by byte ranges, so it is delivered through GOAT only. The
    same rule as geoapi's `geoapi.models.gateway.is_pmtiles`; change both
    together."""
    if not url:
        return False
    try:
        return urlsplit(url.strip()).path.lower().endswith(".pmtiles")
    except ValueError:
        return False


def check_offers(url: str, offers: Any) -> list[dict[str, Any]]:
    """The offers of an OGC services entry (`config.offers`, goatlib's
    `OgcOffer`), as stored; ValueError unless there is at least one, at most
    one per kind, and each is an http or https address on the entry
    address's own host, with no user name, backslash or blank in it.

    The entry's sign-in is sent to the hosts its offers name
    (`connection_child`), and the offers come from the client: only the
    host the person typed is trusted. goatlib builds every offer from the
    address, so a real server's offers are all on it. Scheme and port are
    not compared, as `connection_child` compares hosts. No message repeats
    an address."""
    try:
        parsed = _OFFERS.validate_python(offers)
    except ValidationError:
        raise ValueError("The services the server offers cannot be read") from None
    if not parsed:
        raise ValueError("An OGC services entry needs the services the server offers")
    kinds = [offer.kind for offer in parsed]
    if len(set(kinds)) != len(kinds):
        raise ValueError("Each service kind is offered once")
    host = host_of(url)
    for offer in parsed:
        if "\\" in offer.url or re.search(r"\s", offer.url):
            raise ValueError("An offered address cannot be read")
        check_service_url(offer.url)
        if "@" in urlsplit(offer.url).netloc:
            raise ValueError("An offered address carries a user name")
        if host is None or host_of(offer.url) != host:
            raise ValueError("Every offered service must be on the server's own host")
    # `version` stays when None (an OGC API offer has none): the stored list
    # is checked again by every apply, and `OgcOffer` requires the field.
    return [
        offer.model_dump(mode="json", exclude=None if offer.protocol else {"protocol"})
        for offer in parsed
    ]


class ConnectionCreate(BaseModel):
    name: PlainText = Field(min_length=1, max_length=255)
    kind: ConnectionKind
    url: ServiceUrl
    #: The space the connection is saved in; it is filed in that space's
    #: `home` folder, whatever else the body says.
    space_id: UUID
    #: Who requests the service: a sign-in always makes it "server", and so
    #: does a PMTiles file (left out, it is "server"; "browser" is refused).
    delivery: Delivery | None = None
    auth_kind: AuthKind = "none"
    secret: ConnectionSecretIn | None = None
    #: For an OGC services entry (`ogc`), `offers`: what the server offers
    #: (`check_offers`).
    config: ConnectionConfig = Field(default_factory=ConnectionConfig)

    @model_validator(mode="after")
    def _delivery(self) -> Self:
        if is_pmtiles(self.url):
            if self.delivery == "browser":
                raise ValueError(PMTILES_THROUGH_GOAT)
            self.delivery = "server"
        elif self.delivery is None:
            raise ValueError("Choose who requests the service: browser or server")
        return self

    @model_validator(mode="after")
    def _offers_of_an_entry(self) -> Self:
        if self.kind == "ogc":
            offers = (self.config.model_extra or {}).get("offers")
            stored = check_offers(self.url, offers)
            self.config = ConnectionConfig.model_validate(
                {**self.config.model_dump(), "offers": stored}
            )
        return self


class ConnectionUpdate(BaseModel):
    """Rename, "Can be shown in published projects" and the "Default for new
    layers" schedule. The address and the sign-in change only through the
    apply route; other keys are ignored."""

    name: PlainText | None = Field(default=None, min_length=1, max_length=255)
    allow_public: bool | None = None
    #: The schedule new copies get; null gives back the connector's default.
    default_schedule: ScheduleDefault | None = None


class ConnectionSummary(BaseModel):
    """What a layer read says about the layer's connection (spec 10.6)."""

    id: UUID
    name: str
    kind: str
    status: str
    delivery: str
    allow_public: bool
    trashed: bool


class ConnectionRead(BaseModel):
    """A connection as the API reports it: every column but the sign-in
    (`secret_encrypted`) and the stored service description, plus the
    caller's own role, pin and last use."""

    id: UUID
    name: str
    description: str | None = None
    kind: str
    url: str
    config: dict[str, Any] = Field(default_factory=dict)
    delivery: str
    auth_kind: str
    #: `{"username"}` or `{"key_last4"}`; only for the connection's owners
    #: and editors, None for everyone else.
    secret_hint: dict[str, Any] | None = None
    allow_public: bool
    restricted: bool
    status: str
    status_detail: str | None = None
    checked_at: datetime | None = None
    failing_since: datetime | None = None
    gallery_id: str | None = None
    user_id: UUID | None = None
    space_id: UUID | None = None
    folder_id: UUID | None = None
    deleted_at: datetime | None = None
    #: When the service description geoapi stores was read ("checked <time>").
    described_at: datetime | None = None
    #: The schedule new copies get, `{"freq", "time", "weekday", "monthday"}`;
    #: None means the connector's default.
    default_schedule: dict[str, Any] | None = None
    #: The last successful contact with the service ("Last reached").
    reached_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    my_role: str | None = None
    shared_with: SharedWith = Field(default_factory=SharedWith)
    pinned: bool = False
    last_used_at: datetime | None = None
    #: The host the address's requests go to (an XYZ template's subdomain
    #: placeholder filled, as the gateway fills it), "" when it has none.
    host: str = ""
    #: The kind of space the connection lives in: personal, team or
    #: organization; None for a gallery connection, which has no space.
    space_kind: str | None = None
    #: Who owns it, as the content search names an item's space: the team's
    #: or organisation's name, or for a personal space its owner's. Only
    #: readers get a `ConnectionRead`, and they may see who shares it with
    #: them. None without a space or a name.
    space_name: str | None = None
    #: Copies of the connection's entry (itself and its OGC services) the
    #: caller can read that are paused, and that need review: the badges of
    #: the rail and All connections. A service of an OGC entry carries its
    #: entry's counts, so badges are totalled over entries only.
    paused_count: int = 0
    needs_review_count: int = 0
    #: One of those holds for a changed geometry type (the danger colour).
    review_danger: bool = False


class ConnectionList(BaseModel):
    items: list[ConnectionRead]
    #: How many of `items` are failed or need a sign-in.
    failing: int


class ConnectionUsage(BaseModel):
    #: Live layers drawn from the connection.
    layer_count: int
    #: Live projects showing at least one of them.
    project_count: int


class ConnectionStatusReport(BaseModel):
    """The outcome of a browser's own request to a browser delivered service
    (the courier, spec 9.4)."""

    status: Literal["ok", "failed"]
    detail: PlainText | None = Field(default=None, max_length=300)


class ConnectionPin(BaseModel):
    pinned: bool


class ConnectionShareCreate(BaseModel):
    """Body of `POST /connection/{id}/share`: a role for a person, a team or
    the caller's organization, all inside the caller's organization. Never
    owner: a grant gives at most editor."""

    grantee_type: GranteeType
    grantee_id: UUID
    role: Literal["connection-viewer", "connection-editor"]


class ConnectionGrantRead(BaseModel):
    """One grant on a connection. `grantee_name` is a person's first and
    last name (their email without one), a team's or an organization's name,
    or the id when the grantee is gone."""

    grantee_type: str
    grantee_id: UUID
    grantee_name: str
    role: str


class ConnectionGrantsResponse(BaseModel):
    grants: list[ConnectionGrantRead]


# --- fixing an address (D18) -------------------------------------------------


class ConnectionLayerResource(BaseModel):
    """What one live layer shows of the connection's service, for its
    editors: the input of rebuilding a browser delivered connection's layers.
    No GOAT layer name, address or data."""

    layer_id: UUID
    data_type: str
    resource: dict[str, Any]
    #: The `connection_layer` row's state: ok, no_longer_offered or
    #: source_missing.
    state: str


class ConnectionApplyLayer(BaseModel):
    """One live layer of a browser delivered connection after the change:
    its new template and legends, or that the service no longer offers it."""

    layer_id: UUID
    #: False: the service no longer offers the layer's resource. The layer is
    #: kept with its address, marked "No longer offered by the service".
    offered: bool
    #: The template the resolve route built for the new address.
    url: ServiceUrl | None = None
    legend_urls: list[LegendUrl] = Field(default=[], max_length=LEGEND_URLS_MAX)
    #: None keeps the stored resource.
    resource: dict[str, Any] | None = None
    #: None keeps the stored styles.
    styles: list[OfferedStyle] | None = Field(
        default=None, max_length=OFFERED_STYLES_MAX
    )


#: Layers an apply may send, at most.
APPLY_LAYERS_MAX = 10_000


class ConnectionApply(BaseModel):
    """Change a connection's address, sign-in or delivery (D18). A field
    left out or null keeps the stored value; `secret` null keeps the stored
    sign-in, but only for the same host and sign-in kind. `config` is merged
    into the stored settings. Browser delivery after the change: every live
    layer of the connection, exactly once. Server delivery, and a WFS
    connection whatever its delivery (its layers are copies in GOAT): no
    layers."""

    url: ServiceUrl | None = None
    name: PlainText | None = Field(default=None, min_length=1, max_length=255)
    auth_kind: AuthKind | None = None
    secret: ConnectionSecretIn | None = None
    #: Merged into the stored settings: the fields sent replace the stored
    #: ones, the rest are kept (a field sent as null is removed).
    config: ConnectionConfig | None = None
    delivery: Delivery | None = None
    layers: list[ConnectionApplyLayer] = Field(default=[], max_length=APPLY_LAYERS_MAX)


class ConnectionApplyResult(BaseModel):
    connection: ConnectionRead
    #: Layers that draw from the new address or sign-in.
    updated: int
    #: Layers the service no longer offers.
    no_longer_offered: int
