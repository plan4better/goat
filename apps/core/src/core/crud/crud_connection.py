"""Saved connections: the rules for an address and its sign-in, reads with
the caller's own role, pin and last use, the small writes the routes make
(connections spec sections 6 to 8), and fixing an address (D18), which
rewrites the connection and its layers in one transaction.

A connection is content like a layer: `effective_role('connection', ...)`
decides who sees and changes it, a trashed one is gone for every normal
route, and it lives in its space's `home` folder. Nothing in the database
ties `space_id` and `folder_id` together (no `content_space_default` trigger,
no CHECK), so only this module sets them, from a space the caller may write.

The sign-in is encrypted before the row is written and never decrypted here.
Reads select their columns by name and leave out `secret_encrypted` and
`service_description`; log lines name ids only.
"""

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, time
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote, unquote_plus, urlsplit
from uuid import UUID

from fastapi import HTTPException, status
from goatlib.connections.address import (
    KEY_PARAM_NAMES,
    host_of,
    normalize_address,
    one_subdomain,
    strip_query_param,
)
from goatlib.connections.guard import parse_private_hosts
from goatlib.connections.model import (
    NO_LONGER_OFFERED_BY_THE_SERVER as NO_LONGER_OFFERED_BY_THE_SERVER,
)
from goatlib.connections.resources import legacy_connection_name
from pydantic import ValidationError
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from core.core import authz
from core.core.authz import Action
from core.core.config import settings
from core.core.content import fetch_grants_by_resource
from core.crud.crud_content import content as crud_content
from core.crud.crud_keep_updated import (
    COPY_KINDS,
    LIVE_KINDS,
    shown_status,
    unpause_entry,
    worst_status,
)
from core.crud.crud_keep_updated import STATUS_SEVERITY as STATUS_SEVERITY
from core.crud.crud_share import share as crud_share
from core.crud.crud_space import space as crud_space
from core.db.models.connection import Connection
from core.db.models.folder import Folder
from core.db.models.space import Space
from core.db.session import session_manager
from core.schemas.connection import (
    PMTILES_THROUGH_GOAT,
    ConnectionApply,
    ConnectionApplyLayer,
    ConnectionConfig,
    ConnectionCreate,
    ConnectionGrantRead,
    ConnectionGrantsResponse,
    ConnectionLayerResource,
    ConnectionRead,
    ConnectionSecretIn,
    ConnectionShareCreate,
    ConnectionStatusReport,
    ConnectionSummary,
    ConnectionUsage,
    GranteeType,
    OfferedStyle,
    check_legend_url,
    check_offers,
    check_service_url,
    is_pmtiles,
)
from core.schemas.content import SharedWith
from core.schemas.keep_updated import ScheduleOut

if TYPE_CHECKING:
    from core.services.connection_layers import PlacedSource

logger = logging.getLogger(__name__)

SIGN_IN_NEEDS_KEY = "Sign-in needs a secrets key on this server"
USERINFO_IN_ADDRESS = (
    "Remove the user name and password from the address and enter them under Sign-in"
)
NEW_HOST_NEEDS_SIGN_IN = "Enter the sign-in again for a new host"
#: `detail.code` of the 409 of a write that belongs to the OGC services entry
#: a service is part of (sharing, renaming, publishing, the trash): the body
#: names the entry (`entry_id`), where the person makes it.
ENTRY_ONLY = "entry_only"
#: The same for a sign-in or address change: one sign-in serves the whole
#: server, so the web opens the entry's sign-in.
ENTRY_SIGN_IN = "entry_sign_in"
#: The 422 of an apply that sends an OGC services entry an empty offers list.
OFFERS_NEEDED = "An OGC services entry needs the services the server offers"
#: The kinds the duplicate notice of a new OGC services entry looks for:
#: phase 1 entries of one service of the same server count (spec 7.2).
OGC_DUPLICATE_KINDS = frozenset({"ogc", "wms", "wmts", "wfs"})
#: The kinds an old client's raster layer can be drawn from (spec 11.3).
BROWSER_COMPAT_KINDS = frozenset({"wms", "wmts", "xyz", "cog"})
#: A key shorter than this gets no `key_last4`: the hint would show most of it.
KEY_HINT_MIN_LENGTH = 12

Scope = Literal["all", "mine", "shared"]

#: The columns a read returns, by name: never `secret_encrypted` or
#: `service_description`.
_READ_COLUMNS = (
    "id",
    "name",
    "description",
    "kind",
    "url",
    "config",
    "delivery",
    "auth_kind",
    "secret_hint",
    "allow_public",
    "restricted",
    "status",
    "status_detail",
    "checked_at",
    "failing_since",
    "gallery_id",
    "user_id",
    "space_id",
    "folder_id",
    "deleted_at",
    "described_at",
    "created_at",
    "updated_at",
    "default_schedule",
    "reached_at",
)
_SELECT = ", ".join(f"c.{column}" for column in _READ_COLUMNS)


def _keep_counts_sql(schema: str, entry: str, user: str) -> str:
    """The badge counts of a connection's entry (`entry`, the SQL of its id):
    copies of the entry and its services, of the copy kinds, live, that the
    caller (`user`, the SQL of their id) can read, paused or needing review.
    A copy whose status is NULL (nothing ran yet) is Updated and counts in
    neither. `review_danger` when one of them holds for a geometry change,
    paused rows included: a structural change keeps the danger colour until
    its review is resolved.
    Always one row; `can` runs only for copies with an issue."""
    return f"""(
    SELECT count(*) FILTER (WHERE cl.refresh_status = 'paused') AS paused_count,
           count(*) FILTER (WHERE cl.refresh_status = 'needs_review')
               AS needs_review_count,
           COALESCE(bool_or(cl.review->>'reason' = 'geometry_changed'), false)
               AS review_danger
      FROM {schema}.connection k
      JOIN {schema}.connection_layer cl ON cl.connection_id = k.id
      JOIN {schema}.layer l ON l.id = cl.layer_id AND l.deleted_at IS NULL
     WHERE (k.id = {entry} OR k.parent_id = {entry})
       AND k.kind = ANY(:copy_kinds)
       AND cl.refresh_status IN ('paused', 'needs_review')
       AND {schema}.can('layer', cl.layer_id, {user}, 'read')
)"""


def _services_sql(schema: str, entry: str) -> str:
    """The statuses and the latest "Last reached" of an entry's services
    (`entry`, the SQL of its id), NULL for an entry without services:
    `to_reads` shows the worst of them as the entry's status (spec 7.1).
    Always one row."""
    return f"""(
    SELECT array_agg(k.status) AS service_statuses,
           max(k.reached_at) AS service_reached_at
      FROM {schema}.connection k
     WHERE k.parent_id = {entry}
)"""


# `mine`: what lives in the caller's own spaces; `shared`: what only a grant
# reaches, as the content feed's "shared with me".
_SCOPE_FILTERS: dict[str, str] = {
    "all": "TRUE",
    "mine": "c.space_id = ANY(:space_ids)",
    "shared": "NOT (c.space_id = ANY(:space_ids))",
}


def _list_sql(schema: str, scope: Scope) -> str:
    """The connections the caller can read, built from their reach like the
    content search (`crud_content._content_search_sql`), never from every row
    of the installation: what lives in their spaces, what is granted to them,
    their teams or their organisation, and what sits in the folders below a
    granted folder. `effective_role` then decides per connection. Entries
    only: a service of an OGC services entry is never listed on its own.
    Each row carries its badge counts (`_keep_counts_sql`) and its
    services' statuses (`_services_sql`)."""
    return f"""
WITH RECURSIVE granted AS MATERIALIZED (
    SELECT rg.resource_type, rg.resource_id
      FROM {schema}.resource_grant rg
     WHERE rg.resource_type IN ('connection', 'folder')
       AND ((rg.grantee_type = 'user' AND rg.grantee_id = :user_id)
         OR (rg.grantee_type = 'team' AND rg.grantee_id IN (
                SELECT ut.team_id FROM {schema}.user_team ut WHERE ut.user_id = :user_id))
         OR (rg.grantee_type = 'organization' AND rg.grantee_id = (
                SELECT u.organization_id FROM {schema}."user" u WHERE u.id = :user_id)))
),
-- A granted folder and the folders below it, as deep as folder_chain looks up.
granted_folders (id, depth) AS (
    SELECT g.resource_id, 1 FROM granted g WHERE g.resource_type = 'folder'
    UNION
    SELECT f.id, gf.depth + 1
      FROM {schema}.folder f
      JOIN granted_folders gf ON f.parent_id = gf.id
     WHERE gf.depth < 4
),
reach AS (
    SELECT c.id FROM {schema}.connection c WHERE c.space_id = ANY(:space_ids)
    UNION
    SELECT g.resource_id FROM granted g WHERE g.resource_type = 'connection'
    UNION
    SELECT c.id FROM {schema}.connection c JOIN granted_folders gf ON gf.id = c.folder_id
),
found AS MATERIALIZED (
    SELECT {_SELECT}, {schema}.effective_role('connection', c.id, :user_id) AS my_role,
           COALESCE(c.parent_id, c.id) AS entry_id
      FROM reach r
      JOIN {schema}.connection c ON c.id = r.id
     WHERE c.deleted_at IS NULL
       AND c.parent_id IS NULL
       AND {_SCOPE_FILTERS[scope]}
       AND (CAST(:kind AS text) IS NULL OR c.kind = CAST(:kind AS text))
       AND (CAST(:pattern AS text) IS NULL
            OR c.name ILIKE CAST(:pattern AS text)
            OR c.kind ILIKE CAST(:pattern AS text)
            OR c.url ILIKE CAST(:pattern AS text))
)
SELECT f.*, cu.pinned_at, cu.last_used_at, keep.*, services.*
  FROM found f
  LEFT JOIN {schema}.connection_user cu ON cu.connection_id = f.id AND cu.user_id = :user_id
  CROSS JOIN LATERAL {_keep_counts_sql(schema, "f.entry_id", ":user_id")} keep
  CROSS JOIN LATERAL {_services_sql(schema, "f.id")} services
 WHERE f.my_role IS NOT NULL
 ORDER BY lower(f.name), f.id
"""


# --- the address and sign-in rules -------------------------------------------


@dataclass(frozen=True)
class PreparedSource:
    """What a connection stores for a proposed address and sign-in."""

    #: The address as typed, without the key parameter of a query API key.
    url: str
    #: "server" whenever there is a sign-in.
    delivery: str
    secret_encrypted: str | None
    secret_hint: dict[str, str] | None
    config: dict[str, Any]


@dataclass(frozen=True)
class StoredSignIn:
    """A connection's sign-in as stored, which an address change keeps when
    no secret is typed: only for the same sign-in kind and the same host."""

    #: The stored address, whose host a kept sign-in is bound to.
    url: str
    auth_kind: str
    secret_encrypted: str | None
    secret_hint: dict[str, Any] | None


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _sign_in_host_is_private(url: str) -> bool:
    """Whether the address's host is one of CONNECTION_PRIVATE_HOSTS, compared
    in goatlib's canonical form. An XYZ template's subdomain placeholder is
    filled as in the single template the gateway requests (`one_subdomain`:
    `{s}` as "a", `{switch:...}` as its first entry), so an allowlisted
    intranet host is treated alike with and without it."""
    host = _sign_in_host(url)
    if not host:
        return False
    canonical = parse_private_hosts(host)
    # One host, never a list that a comma in the address would make.
    return len(canonical) == 1 and canonical <= settings.connection_private_hosts()


def _sign_in_host(url: str) -> str | None:
    """The host a sign-in is sent to, the gateway's `service_host`: an XYZ
    template's subdomain placeholder filled as in the single template the
    gateway requests (`one_subdomain`)."""
    return host_of(one_subdomain(url))


def has_userinfo(url: str) -> bool:
    """Whether a checked address (`check_service_url`) carries `user:pass@`."""
    return "@" in urlsplit(url).netloc


def _carries(url: str, key: str) -> bool:
    """Whether the address still contains the key anywhere, as typed or
    percent-encoded (decoding the address covers every spelling)."""
    return any(key in form for form in (url, unquote(url), unquote_plus(url)))


def _key_hint(key: str) -> dict[str, str]:
    return {"key_last4": key[-4:]} if len(key) >= KEY_HINT_MIN_LENGTH else {}


def _require_key_name(config: ConnectionConfig) -> None:
    """400 when an API key has no parameter or header name to travel in."""
    if not config.api_key_name.strip():
        raise _bad_request("Name the parameter or header that carries the key")


def encrypt_secret(
    auth_kind: str, secret: ConnectionSecretIn | None, config: ConnectionConfig
) -> tuple[str | None, dict[str, str] | None]:
    """The SecretBox token of a sign-in and its display hint; (None, None)
    without a sign-in. 400 when a secret comes without a sign-in kind, when
    the server has no secrets key, when the sign-in is incomplete, or when an
    API key has no parameter or header name to travel in. The messages never
    repeat a typed value."""
    if auth_kind == "none":
        if secret is not None:
            raise _bad_request("A secret needs a sign-in kind")
        return None, None
    box = settings.connection_secret_box()
    if box is None:
        raise _bad_request(SIGN_IN_NEEDS_KEY)
    if auth_kind == "basic":
        username = (secret.username or "") if secret else ""
        password = (
            secret.password.get_secret_value() if secret and secret.password else ""
        )
        if not username.strip() or not password:
            raise _bad_request("Enter a user name and a password")
        token = box.encrypt({"username": username, "password": password})
        return token, {"username": username}
    if auth_kind == "api_key":
        key = secret.key.get_secret_value() if secret and secret.key else ""
        if not key:
            raise _bad_request("Enter the key")
        _require_key_name(config)
        return box.encrypt({"key": key}), _key_hint(key)
    raise _bad_request("Unknown sign-in type")


def prepare_source(
    *,
    kind: str,
    url: str,
    delivery: str,
    auth_kind: str,
    secret: ConnectionSecretIn | None,
    config: ConnectionConfig,
    stored: StoredSignIn | None = None,
) -> PreparedSource:
    """The values a connection stores for a proposed address and sign-in, or
    400. The one place these rules live: create calls it, and so does apply
    when an editor changes the address or sign-in, with the new values.

    - the address is http or https with a host (`check_service_url`) and
      carries no `user:pass@`;
    - a sign-in needs https, unless the host is one of
      CONNECTION_PRIVATE_HOSTS; a COG has no sign-in (D11); a sign-in needs
      the secrets key and makes the connection server delivered;
    - server delivery needs the secrets key even without a sign-in: the
      gateway signs its URLs with a key derived from it;
    - an API key sent as a query parameter leaves the stored address
      (stripped by its name before anything else reads the address), and an
      API key may not appear anywhere else in it;
    - the offers of an OGC services entry are on the address's host
      (`check_offers`; create requires them, an apply checks the merged
      ones).

    With `stored` (apply), `secret` None keeps the stored sign-in, token and
    hint as they are, when the sign-in kind stays; 400 when the host changes
    (an editor may replace a sign-in but never read it, so a kept one is
    never sent to a host they just typed). A kept API key is
    never decrypted here, so only its query parameter is stripped; it is not
    looked for anywhere else in the address. Without a kept sign-in the rules
    are those of create.

    No message repeats the address or the secret.
    """
    try:
        url = check_service_url(url)
    except ValueError as error:
        raise _bad_request(str(error)) from None
    if has_userinfo(url):
        raise _bad_request(USERINFO_IN_ADDRESS)

    box = settings.connection_secret_box()
    if auth_kind != "none":
        if kind == "cog":
            raise _bad_request("A COG cannot have a sign-in")
        if urlsplit(url).scheme == "http" and not _sign_in_host_is_private(url):
            raise _bad_request("A sign-in needs an https address")
        if box is None:
            raise _bad_request(SIGN_IN_NEEDS_KEY)
        delivery = "server"
    if delivery == "server" and box is None:
        raise _bad_request(
            "Showing a service through GOAT needs a secrets key on this server"
        )

    keep = (
        stored is not None
        and secret is None
        and auth_kind != "none"
        and auth_kind == stored.auth_kind
        and stored.secret_encrypted is not None
    )
    if stored is not None and keep:
        if _sign_in_host(url) != _sign_in_host(stored.url):
            raise _bad_request(NEW_HOST_NEEDS_SIGN_IN)
        if auth_kind == "api_key":
            _require_key_name(config)
        token, hint = stored.secret_encrypted, stored.secret_hint
    else:
        token, hint = encrypt_secret(auth_kind, secret, config)
    if auth_kind == "api_key":
        name = config.api_key_name.strip()
        config = config.model_copy(update={"api_key_name": name})
        if config.api_key_in == "query":
            url = strip_query_param(url, name)
        key = secret.key.get_secret_value() if secret and secret.key else ""
        if not keep and _carries(url, key):
            raise _bad_request("Remove the key from the address")
    offers = (config.model_extra or {}).get("offers")
    if kind == "ogc" and offers is not None:
        # The sign-in goes to the hosts the offers name: on an address
        # change, offers kept from the old host are refused with it.
        try:
            checked = check_offers(url, offers)
        except ValueError as error:
            raise _bad_request(str(error)) from None
        config = ConnectionConfig.model_validate(
            {**config.model_dump(), "offers": checked}
        )
    return PreparedSource(
        url=url,
        delivery=delivery,
        secret_encrypted=token,
        secret_hint=hint,
        config=config.model_dump(exclude_none=True),
    )


def prepare_apply_source(stored: Row[Any], obj_in: ConnectionApply) -> PreparedSource:
    """What a connection stores after an apply: the body's values, the stored
    ones where the body leaves a field out, through `prepare_source` with the
    stored sign-in (kept when no secret is typed).

    `config` is merged: the fields sent replace the stored ones, the rest are
    kept, so a kept header key stays a header and keeps its name unless the
    body says otherwise (a reset to the defaults would send it as a query
    parameter). The merged settings are validated as on create, the size cap
    included; a field sent as null is dropped.

    A PMTiles address is server delivered: "browser" sent for one is
    refused (422). The offers of an OGC services entry are the exception: left out or sent
    as null they are kept (an entry without offers means nothing), a list
    replaces them, and an empty list is refused (422)."""
    sent = (
        obj_in.config.model_dump(exclude_unset=True)
        if obj_in.config is not None
        else {}
    )
    if stored.kind == "ogc" and "offers" in sent:
        if sent["offers"] is None:
            del sent["offers"]
        elif sent["offers"] == []:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=OFFERS_NEEDED,
            )
    kept = stored.config if isinstance(stored.config, dict) else {}
    try:
        config = ConnectionConfig.model_validate({**kept, **sent})
    except ValidationError:
        raise _bad_request(
            "The connection settings are not valid after the change"
        ) from None
    url = obj_in.url if obj_in.url is not None else stored.url
    delivery = obj_in.delivery or stored.delivery
    # A PMTiles file is delivered through GOAT only: browser named for one is
    # refused, and one stored before is server after the apply.
    if is_pmtiles(url):
        if obj_in.delivery == "browser":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=PMTILES_THROUGH_GOAT,
            )
        delivery = "server"
    return prepare_source(
        kind=stored.kind,
        url=url,
        delivery=delivery,
        auth_kind=obj_in.auth_kind or stored.auth_kind,
        secret=obj_in.secret,
        config=config,
        stored=StoredSignIn(
            url=stored.url,
            auth_kind=stored.auth_kind,
            secret_encrypted=stored.secret_encrypted,
            secret_hint=stored.secret_hint,
        ),
    )


def _without_key_params(url: str) -> str:
    """The address without any of goatlib's `KEY_PARAM_NAMES` parameters."""
    for name in KEY_PARAM_NAMES:
        url = strip_query_param(url, name)
    return url


def _same_address(
    kind: str, stored: str, typed: str, *, ignore_keys: bool = False
) -> bool:
    """Whether two addresses are the same service; an address urllib cannot
    read matches nothing. With `ignore_keys`, key parameters count on neither
    side (the duplicate notice: the web looks an address up without its key,
    so the key never travels in a query string)."""
    if ignore_keys:
        stored, typed = _without_key_params(stored), _without_key_params(typed)
    try:
        return normalize_address(kind, stored) == normalize_address(kind, typed)
    except ValueError:
        return False


#: Where an API key goes, part of the sign-in: (config key, its default).
_KEY_PLACEMENT = (("api_key_in", "query"), ("api_key_name", "apikey"))


def reaches_differently(
    stored: Row[Any], source: PreparedSource, auth_kind: str
) -> bool:
    """Whether an apply changes how the service is reached: the address, the
    sign-in kind, the sign-in itself (a typed secret is encrypted afresh, a
    kept one keeps its token) or where an API key goes. A rename or a
    delivery change alone does not."""
    if source.url != stored.url or auth_kind != stored.auth_kind:
        return True
    if source.secret_encrypted != stored.secret_encrypted:
        return True
    if auth_kind != "api_key":
        return False
    kept = stored.config if isinstance(stored.config, dict) else {}
    return any(
        source.config.get(key, default) != kept.get(key, default)
        for key, default in _KEY_PLACEMENT
    )


# --- fixing an address (D18) -------------------------------------------------


@dataclass(frozen=True)
class ApplyOutcome:
    """What an apply wrote."""

    #: Every layer whose source the apply wrote or marked, trashed ones
    #: included (a switch to server delivery clears them all).
    layer_ids: list[UUID]
    #: Live layers that draw from the new address or sign-in.
    updated: int
    #: Live layers the service no longer offers.
    no_longer_offered: int


async def _live_layers(
    db: AsyncSession | AsyncConnection, connection_id: UUID
) -> list[Row[Any]]:
    """The connection's live layers (not trashed) with their
    `connection_layer` row, oldest first; for an OGC services entry, the
    live layers of its services (`connection_id` says whose)."""
    schema = settings.SCHEMA
    return list(
        (
            await db.execute(
                text(
                    "SELECT cl.layer_id, cl.connection_id, "
                    "COALESCE(l.data_type, '') AS data_type, "
                    "cl.resource, cl.styles, cl.state "
                    f"FROM {schema}.connection_layer cl "
                    f"JOIN {schema}.layer l ON l.id = cl.layer_id "
                    "WHERE cl.connection_id IN (SELECT k.id "
                    f"FROM {schema}.connection k "
                    "WHERE k.id = :id OR k.parent_id = :id) "
                    "AND l.deleted_at IS NULL "
                    "ORDER BY l.created_at, cl.layer_id"
                ),
                {"id": connection_id},
            )
        ).all()
    )


def _kept_styles(stored: Any) -> list[dict[str, Any]] | None:
    """Stored styles to place again, only the entries that validate (the
    column is free JSONB, which the backfill also writes)."""
    if not isinstance(stored, list):
        return None
    offered = (_offered_style(entry, True) for entry in stored)
    return [style.model_dump() for style in offered if style is not None]


def _place_apply_layers(
    target: Connection,
    live: Sequence[Row[Any]],
    items: Sequence[ConnectionApplyLayer],
) -> list[tuple[UUID, "PlacedSource | None"]]:
    """Each sent layer with its new placement, None when the service no
    longer offers it; 400 unless `items` names every live layer of the
    connection exactly once and nothing else, or when a source cannot be
    drawn from `target` (the connection as it will be). Writes nothing."""
    from core.services.connection_layers import place_layer_source

    by_id = {row.layer_id: row for row in live}
    sent = {item.layer_id for item in items}
    if len(sent) != len(items):
        raise _bad_request("A layer is sent more than once")
    if not sent <= by_id.keys():
        raise _bad_request("Only live layers of this connection can be sent")
    missing = [layer_id for layer_id in by_id if layer_id not in sent]
    if missing:
        raise _bad_request(
            "Send every layer of the connection. Missing: "
            + ", ".join(str(layer_id) for layer_id in missing)
        )
    placements: list[tuple[UUID, PlacedSource | None]] = []
    for item in items:
        if not item.offered:
            placements.append((item.layer_id, None))
            continue
        row = by_id[item.layer_id]
        styles = (
            [style.model_dump() for style in item.styles]
            if item.styles is not None
            else _kept_styles(row.styles)
        )
        try:
            placed = place_layer_source(
                target,
                data_type=row.data_type,
                url=item.url,
                legend_urls=item.legend_urls,
                resource=item.resource if item.resource is not None else row.resource,
                styles=styles,
            )
        except ValueError as error:
            # place_layer_source's messages are static.
            raise _bad_request(str(error)) from None
        placements.append((item.layer_id, placed))
    return placements


# Server delivery: the gateway builds every request and legend, so no layer
# keeps an address or legend of its own; the style names stay. Only rows that
# still hold one are rewritten, so their `updated_at` moves only then.
_CLEAR_LAYER_URLS = """
UPDATE {schema}.layer SET url = NULL, updated_at = now()
 WHERE url IS NOT NULL
   AND id IN (SELECT layer_id FROM {schema}.connection_layer WHERE connection_id = :id)
"""
_CLEAR_LINK_LEGENDS = """
UPDATE {schema}.connection_layer SET legend_urls = NULL,
       styles = CASE WHEN jsonb_typeof(styles) = 'array' THEN COALESCE(
           (SELECT jsonb_agg(CASE WHEN jsonb_typeof(e.value) = 'object'
                                  THEN e.value || jsonb_build_object('legend_url', NULL)
                                  ELSE e.value END ORDER BY e.ordinality)
              FROM jsonb_array_elements(styles) WITH ORDINALITY AS e (value, ordinality)),
           '[]'::jsonb) ELSE styles END,
       updated_at = now()
 WHERE connection_id = :id
   AND (legend_urls IS NOT NULL
        OR (jsonb_typeof(styles) = 'array'
            AND EXISTS (SELECT 1 FROM jsonb_array_elements(styles) AS e (value)
                         WHERE jsonb_typeof(e.value) = 'object'
                           AND COALESCE(jsonb_typeof(e.value -> 'legend_url'), 'null')
                               <> 'null')))
"""


async def _clear_layer_addresses(conn: AsyncConnection, connection_id: UUID) -> None:
    """Server delivery: the connection's layers lose their own address and
    legends (`_CLEAR_LAYER_URLS`, `_CLEAR_LINK_LEGENDS`)."""
    schema = settings.SCHEMA
    for statement in (_CLEAR_LAYER_URLS, _CLEAR_LINK_LEGENDS):
        await conn.execute(text(statement.format(schema=schema)), {"id": connection_id})


async def _linked_layers(
    conn: AsyncConnection, connection_ids: Sequence[UUID]
) -> list[UUID]:
    """Every layer linked to the connections, trashed ones included."""
    linked = await conn.execute(
        text(
            f"SELECT layer_id FROM {settings.SCHEMA}.connection_layer "
            "WHERE connection_id = ANY(:ids) ORDER BY layer_id"
        ),
        {"ids": list(connection_ids)},
    )
    return list(linked.scalars().all())


async def _write_placements(
    conn: AsyncConnection,
    connection_id: UUID,
    placements: Sequence[tuple[UUID, "PlacedSource | None"]],
) -> None:
    """Browser delivery: each layer placed again from its new template, or
    marked `no_longer_offered` with the address it had."""
    from core.services.connection_layers import write_connection_layer

    schema = settings.SCHEMA
    for layer_id, placed in placements:
        if placed is None:
            await conn.execute(
                text(
                    f"UPDATE {schema}.connection_layer SET "
                    "state = 'no_longer_offered', updated_at = now() "
                    "WHERE layer_id = :id"
                ),
                {"id": layer_id},
            )
            continue
        # `updated_at` moves only when the address does.
        await conn.execute(
            text(
                f"UPDATE {schema}.layer SET url = :url, "
                "updated_at = now() WHERE id = :id "
                "AND url IS DISTINCT FROM :url"
            ),
            {"id": layer_id, "url": placed.url},
        )
        await write_connection_layer(
            conn, layer_id=layer_id, connection_id=connection_id, placed=placed
        )


async def _apply_services(
    conn: AsyncConnection,
    entry_id: UUID,
    source: PreparedSource,
    live: Sequence[Row[Any]],
    items: Sequence[ConnectionApplyLayer],
) -> tuple[ApplyOutcome, bool]:
    """D18 per service of an OGC services entry, after the entry's own row
    was written (spec 7.2); and whether a service's address changed.

    Every service takes the entry's delivery (it lives on the entry; the
    service's column mirrors it). A service whose kind the entry's offers
    (`source.config`) still hold takes its offer's address, status unknown
    and no stored description, and phase 1's rules for its layers by its
    own kind: a WFS service's copies keep their rows; with server delivery
    its layers lose their own address and legends; with browser delivery
    `items` names each of its live layers once, placed again or not
    offered. A service the offers no longer hold turns failed with
    `NO_LONGER_OFFERED_BY_THE_SERVER`, and its layers `no_longer_offered`
    (a layer of it may be sent only as not offered). An entry that holds
    no offers keeps every service at its address (400 when the address
    moves to another host). A layer that was marked so by its service's
    removal reads ok again once the service is offered again, except that a
    browser drawn layer is placed again by `items` like any other. A dropped
    service counts all its live layers as no longer offered (also those
    already marked) and keeps its `updated_at`: its address does not change.

    The services are locked after the entry, in id order."""
    schema = settings.SCHEMA
    services = (
        await conn.execute(
            text(
                f"SELECT id, kind, url FROM {schema}.connection "
                "WHERE parent_id = :id ORDER BY id FOR UPDATE"
            ),
            {"id": entry_id},
        )
    ).all()
    stored_offers = source.config.get("offers")
    if stored_offers is None:
        # An entry that holds no offers (none were ever stored) keeps every
        # service where it is; its services cannot follow a new host.
        if any(host_of(service.url) != host_of(source.url) for service in services):
            raise _bad_request(
                "Send the services the server offers: the address is on a new host"
            )
        stored_offers = [
            {"kind": service.kind, "url": service.url} for service in services
        ]
    offers = {
        offer["kind"]: offer for offer in stored_offers if isinstance(offer, dict)
    }
    server = source.delivery == "server"
    kind_of = {service.id: service.kind for service in services}
    owner = {row.layer_id: row.connection_id for row in live}
    by_service: dict[UUID, list[ConnectionApplyLayer]] = {}
    if len({item.layer_id for item in items}) != len(items):
        raise _bad_request("A layer is sent more than once")
    for item in items:
        service = owner.get(item.layer_id)
        if service is None:
            raise _bad_request("Only live layers of this connection can be sent")
        if kind_of.get(service) in COPY_KINDS:
            raise _bad_request(
                "A WFS connection takes no layers: its layers are copies in GOAT"
            )
        if item.offered and kind_of.get(service) not in offers:
            raise _bad_request("The server no longer offers this layer's service")
        by_service.setdefault(service, []).append(item)

    await conn.execute(
        text(
            f"UPDATE {schema}.connection SET delivery = :delivery "
            "WHERE parent_id = :id AND delivery IS DISTINCT FROM :delivery"
        ),
        {"id": entry_id, "delivery": source.delivery},
    )
    updated = gone = 0
    moved = False
    for service in services:
        mine = [row for row in live if row.connection_id == service.id]
        copies = service.kind in COPY_KINDS
        if server and not copies:
            await _clear_layer_addresses(conn, service.id)
        offer = offers.get(service.kind)
        if offer is None:
            await conn.execute(
                text(
                    f"UPDATE {schema}.connection SET status = 'failed', "
                    "status_detail = :detail, "
                    "failing_since = COALESCE(failing_since, now()) WHERE id = :id"
                ),
                {"id": service.id, "detail": NO_LONGER_OFFERED_BY_THE_SERVER},
            )
            await conn.execute(
                text(
                    f"UPDATE {schema}.connection_layer SET "
                    "state = 'no_longer_offered', updated_at = now() "
                    "WHERE connection_id = :id AND state = 'ok'"
                ),
                {"id": service.id},
            )
            gone += len(mine)
            continue
        moved = moved or offer["url"] != service.url
        await conn.execute(
            text(
                f"UPDATE {schema}.connection SET url = :url, "
                "service_description = NULL, described_at = NULL, "
                "status = 'unknown', status_detail = NULL, "
                "failing_since = NULL, updated_at = now() WHERE id = :id"
            ),
            {"id": service.id, "url": offer["url"]},
        )
        if copies or server:
            await conn.execute(
                text(
                    f"UPDATE {schema}.connection_layer SET state = 'ok', "
                    "updated_at = now() WHERE connection_id = :id "
                    "AND state = 'no_longer_offered'"
                ),
                {"id": service.id},
            )
            updated += 0 if copies else len(mine)
            continue
        placements = _place_apply_layers(
            Connection(
                name=service.kind,
                kind=service.kind,
                url=offer["url"],
                delivery=source.delivery,
            ),
            mine,
            by_service.get(service.id, []),
        )
        await _write_placements(conn, service.id, placements)
        not_offered = sum(1 for _, placed in placements if placed is None)
        updated += len(placements) - not_offered
        gone += not_offered
    outcome = ApplyOutcome(
        layer_ids=await _linked_layers(conn, [service.id for service in services]),
        updated=updated,
        no_longer_offered=gone,
    )
    return outcome, moved


# --- OGC services entries and their services (spec 7.2) ----------------------


async def entry_of(
    db: AsyncSession | AsyncConnection, connection_id: UUID
) -> Connection:
    """The OGC services entry a service is part of, else the connection
    itself: what owns its sign-in, grants, trash state and place. 404 when
    either row is gone. No access check: authorize first."""
    not_found = HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found"
    )
    row = await _connection_row(db, connection_id)
    if row is None:
        raise not_found
    if row.parent_id is None:
        return row
    entry = await _connection_row(db, row.parent_id)
    if entry is None:
        raise not_found
    return entry


async def _connection_row(
    db: AsyncSession | AsyncConnection, connection_id: UUID
) -> Connection | None:
    if isinstance(db, AsyncSession):
        return await db.get(Connection, connection_id)
    row = (
        await db.execute(
            text(f"SELECT * FROM {settings.SCHEMA}.connection WHERE id = :id"),
            {"id": connection_id},
        )
    ).one_or_none()
    return None if row is None else Connection(**row._mapping)


def entry_conflict(entry_id: UUID, code: str = ENTRY_ONLY) -> HTTPException:
    """The 409 of a write on a service that belongs to its entry."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": code, "entry_id": str(entry_id)},
    )


def refuse_on_service(row: Connection, code: str = ENTRY_ONLY) -> None:
    """409 (`entry_conflict`) when `row` is a service of an OGC services
    entry: it is never shared, renamed, published, trashed, restored or
    moved on its own."""
    if row.parent_id is not None:
        raise entry_conflict(row.parent_id, code)


async def children_follow(
    db: AsyncSession | AsyncConnection, entry_ids: Iterable[UUID]
) -> None:
    """The entries' services take their entry's owner, space and folder
    again (spec 7.2: kept equal by every update and transfer of the entry).
    Raw SQL, so `updated_at` (the version geoapi signs and caches by) stays:
    a move is no change of how the service is reached."""
    ids = list(entry_ids)
    if not ids:
        return
    await db.execute(
        text(
            f"UPDATE {settings.SCHEMA}.connection k SET user_id = e.user_id, "
            "space_id = e.space_id, folder_id = e.folder_id "
            f"FROM {settings.SCHEMA}.connection e "
            "WHERE k.parent_id = e.id AND e.id = ANY(:ids) "
            "AND (k.user_id, k.space_id, k.folder_id) "
            "IS DISTINCT FROM (e.user_id, e.space_id, e.folder_id)"
        ),
        {"ids": ids},
    )


# --- reads and writes --------------------------------------------------------


class CRUDConnection:
    async def _space_rank(self, db: AsyncSession, space_id: UUID, user_id: UUID) -> int:
        rank = (
            await db.execute(
                text(f"SELECT {settings.SCHEMA}.space_rank(:s, :u)"),
                {"s": space_id, "u": user_id},
            )
        ).scalar()
        return int(rank or 0)

    async def _home_folder_to_write(
        self, db: AsyncSession, space_id: UUID, user_id: UUID
    ) -> UUID:
        """The `home` folder of a space the caller may write: 404 for a space
        they have nothing in (as if it did not exist), 403 for one they only
        read. The folder is created for a member when the space has none yet,
        never for anyone else."""
        not_found = HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Space not found"
        )
        if await db.get(Space, space_id) is None:
            raise not_found
        home = await crud_space.home_folder_id(db, space_id)
        if home is None:
            if not await self._space_rank(db, space_id, user_id):
                raise not_found
            home = await crud_space.ensure_root_folder(db, space_id)
        if await authz.can(db, "folder", home, user_id, "write"):
            return home
        if await authz.can(db, "folder", home, user_id, "read"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not allowed to add a connection to this space",
            )
        raise not_found

    async def create(
        self, db: AsyncSession, *, user_id: UUID, obj_in: ConnectionCreate
    ) -> Connection:
        """A new connection in `obj_in.space_id`'s `home` folder, owned by
        the space, created by `user_id`."""
        # Set by the model for every create that validates.
        assert obj_in.delivery is not None
        source = prepare_source(
            kind=obj_in.kind,
            url=obj_in.url,
            delivery=obj_in.delivery,
            auth_kind=obj_in.auth_kind,
            secret=obj_in.secret,
            config=obj_in.config,
        )
        folder_id = await self._home_folder_to_write(db, obj_in.space_id, user_id)
        row = Connection(
            name=obj_in.name,
            kind=obj_in.kind,
            url=source.url,
            config=source.config,
            delivery=source.delivery,
            auth_kind=obj_in.auth_kind,
            secret_encrypted=source.secret_encrypted,
            secret_hint=source.secret_hint,
            status="unknown",
            user_id=user_id,
            space_id=obj_in.space_id,
            folder_id=folder_id,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        logger.info("Connection %s created in space %s", row.id, row.space_id)
        return row

    async def entry_of(self, db: AsyncSession, connection_id: UUID) -> Connection:
        """`entry_of` (module level), for the routes' instance."""
        return await entry_of(db, connection_id)

    async def get_readable(
        self, db: AsyncSession, id: UUID, user_id: UUID, action: Action
    ) -> Connection:
        """The live connection if the caller may `action` it. 404 when it is
        missing, trashed or not readable (existence is not leaked), 403 when
        it is readable but `action` needs more. A service of an OGC services
        entry is trashed with its entry; the role is the entry's too
        (`effective_role`)."""
        row = await db.get(Connection, id)
        entry = row
        if row is not None and row.parent_id is not None:
            entry = await db.get(Connection, row.parent_id)
        if row is None or entry is None or entry.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found"
            )
        if await authz.can(db, "connection", id, user_id, action):
            return row
        if action != "read" and await authz.can(db, "connection", id, user_id, "read"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Not allowed to {action} this connection",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found"
        )

    async def list_for_user(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        scope: Scope,
        search: str | None,
        url: str | None,
        kind: str | None,
    ) -> list[Row[Any]]:
        """The live connections the caller can read, with `my_role`,
        `pinned_at` and `last_used_at`. With `url`, only those whose
        normalised address equals the given one's once key parameters are
        left out on both sides (the web's duplicate notice; core holds the one
        normaliser). The notice for a new OGC services entry (`kind` ogc) also
        finds a phase 1 WMS, WMTS or WFS of that address (spec 7.2)."""
        # crud_layer_project imports crud_content, which layer reads may one
        # day bring back here; read where it is used, as crud_content does.
        from core.crud.crud_layer_project import contains_pattern

        family = url is not None and kind == "ogc"
        rows = (
            await db.execute(
                text(_list_sql(settings.SCHEMA, scope)),
                {
                    "user_id": user_id,
                    "space_ids": await crud_content.my_space_ids(db, user_id),
                    "kind": None if family else kind,
                    "pattern": contains_pattern(search) if search else None,
                    "copy_kinds": list(COPY_KINDS),
                },
            )
        ).all()
        if url is None:
            return list(rows)
        return [
            row
            for row in rows
            if (not family or row.kind in OGC_DUPLICATE_KINDS)
            and _same_address(row.kind, row.url, url, ignore_keys=True)
        ]

    async def read_rows(
        self, db: AsyncSession, user_id: UUID, ids: Sequence[UUID]
    ) -> list[Row[Any]]:
        """The given entries in the shape `list_for_user` returns; a service
        of an OGC services entry is not read on its own (`read` reads its
        entry)."""
        return list(
            (
                await db.execute(
                    text(
                        f"SELECT {_SELECT}, "
                        f"{settings.SCHEMA}.effective_role('connection', c.id, :u) AS my_role, "
                        "cu.pinned_at, cu.last_used_at, keep.*, services.* "
                        f"FROM {settings.SCHEMA}.connection c "
                        f"LEFT JOIN {settings.SCHEMA}.connection_user cu "
                        "ON cu.connection_id = c.id AND cu.user_id = :u "
                        "CROSS JOIN LATERAL "
                        + _keep_counts_sql(settings.SCHEMA, "c.id", ":u")
                        + " keep CROSS JOIN LATERAL "
                        + _services_sql(settings.SCHEMA, "c.id")
                        + " services WHERE c.id = ANY(:ids) AND c.parent_id IS NULL"
                    ),
                    {"u": user_id, "ids": list(ids), "copy_kinds": list(COPY_KINDS)},
                )
            ).all()
        )

    async def to_reads(
        self, db: AsyncSession, rows: Sequence[Row[Any]]
    ) -> list[ConnectionRead]:
        """`ConnectionRead`s of rows shaped as `list_for_user` returns them,
        with their grants and the space each lives in (its kind and owner).
        `secret_hint` only for owners and editors. An OGC services entry with
        services shows the worst of their statuses (`STATUS_SEVERITY`) and
        the latest time one was reached: its own row never serves a tile.
        Only for rows the caller may read: the list's own, or one authorized
        first."""
        grants = await fetch_grants_by_resource(
            db, "connection", [row.id for row in rows]
        )
        spaces = await crud_content.space_owner_labels(
            db, {row.space_id for row in rows if row.space_id is not None}
        )
        reads = []
        for row in rows:
            fields = {column: getattr(row, column) for column in _READ_COLUMNS}
            if row.service_statuses:
                fields["status"] = worst_status(row.service_statuses)
                fields["reached_at"] = row.service_reached_at
            if row.my_role not in ("owner", "editor"):
                fields["secret_hint"] = None
            space_kind, space_name = spaces.get(row.space_id, (None, None))
            reads.append(
                ConnectionRead(
                    **fields,
                    my_role=row.my_role,
                    shared_with=SharedWith(**grants.get(row.id, {})),
                    pinned=row.pinned_at is not None,
                    last_used_at=row.last_used_at,
                    paused_count=row.paused_count,
                    needs_review_count=row.needs_review_count,
                    review_danger=row.review_danger,
                    host=_sign_in_host(row.url) or "",
                    space_kind=space_kind,
                    space_name=space_name,
                )
            )
        return reads

    async def read(self, db: AsyncSession, id: UUID, user_id: UUID) -> ConnectionRead:
        """One connection as the caller reads it (authorize first); for a
        service of an OGC services entry, its entry (the one the person
        manages). 404 when the row is gone by now."""
        entry = await entry_of(db, id)
        assert entry.id is not None
        reads = await self.to_reads(db, await self.read_rows(db, user_id, [entry.id]))
        if not reads:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found"
            )
        return reads[0]

    async def summaries(
        self, db: AsyncSession, ids: Iterable[UUID]
    ) -> dict[UUID, ConnectionSummary]:
        """What layer reads show of each connection, trashed ones included;
        no access check (the caller reads the layers). A service of an OGC
        services entry reads as `layer_links` reads it: the entry's name,
        delivery, "Can be shown in published projects" and trash state."""
        wanted = list(dict.fromkeys(ids))
        if not wanted:
            return {}
        rows = (
            await db.execute(
                text(
                    "SELECT c.id, e.name, c.kind, "
                    "CASE WHEN e.status = 'needs_sign_in' THEN e.status "
                    "ELSE c.status END AS status, e.delivery, e.allow_public, "
                    "e.deleted_at IS NOT NULL AS trashed "
                    f"FROM {settings.SCHEMA}.connection c "
                    f"JOIN {settings.SCHEMA}.connection e "
                    "ON e.id = COALESCE(c.parent_id, c.id) WHERE c.id = ANY(:ids)"
                ),
                {"ids": wanted},
            )
        ).all()
        return {row.id: ConnectionSummary(**row._mapping) for row in rows}

    async def update(
        self, db: AsyncSession, row: Connection, changes: Mapping[str, Any]
    ) -> None:
        """Rename, "Can be shown in published projects" and the default
        schedule. `updated_at` moves, as for every change of the row through
        the ORM. An entry's services keep its owner, space and folder
        (`children_follow`)."""
        for field in ("name", "allow_public", "default_schedule"):
            if field in changes:
                setattr(row, field, changes[field])
        db.add(row)
        assert row.id is not None
        await children_follow(db, [row.id])
        await db.commit()
        logger.info("Connection %s updated", row.id)

    async def layer_resources(
        self, db: AsyncSession, id: UUID
    ) -> list[ConnectionLayerResource]:
        """What each live layer of the connection shows of the service
        (authorize with write first), for an OGC services entry those of
        its services: layers of other connections and trashed layers are
        not listed."""
        return [
            ConnectionLayerResource(
                layer_id=row.layer_id,
                data_type=row.data_type,
                resource=row.resource,
                state=row.state,
            )
            for row in await _live_layers(db, id)
        ]

    async def apply(self, id: UUID, obj_in: ConnectionApply) -> ApplyOutcome:
        """Change the address, sign-in or delivery and rewrite the layers to
        match (D18), in one transaction (authorize with write first).

        The rules of create check the values after the change
        (`prepare_apply_source`). A WFS connection, whatever its delivery:
        `layers` must be empty and no layer row or `connection_layer` row is
        touched, because its layers are feature copies in GOAT with no
        address of their own (the next copy reads the new address). Server
        delivery after the change: `layers` must be empty, and every linked
        layer loses its own address and legends (its resource stays).
        Browser delivery: `layers` names every
        live layer exactly once; an offered one is placed again from its new
        template, legends and resource (the stored resource and styles where
        left out) with state ok, one that is not offered gets state
        `no_longer_offered` and keeps its address. The connection gets status
        unknown, loses its stored service description (it described the old
        address or sign-in) and its `updated_at` moves, the version geoapi
        caches and signs by. Project links are not touched. When the address
        or the sign-in changes (`reaches_differently`), the entry's paused
        copies are due again now (`crud_keep_updated.unpause_entry`, spec
        12.7); a rename or a delivery change alone leaves them paused.

        An OGC services entry has no layers of its own: the apply runs per
        service (`_apply_services`), and `layers` names the live layers of
        its services still offered and drawn by the browser.

        The connection row is locked first and every value checked comes from
        inside the transaction, so two applies cannot interleave. The session
        is AUTOCOMMIT, so the writes run on `session_manager.transaction()`.
        """
        schema = settings.SCHEMA
        async with session_manager.transaction() as conn:
            stored = (
                await conn.execute(
                    text(
                        "SELECT name, kind, url, config, delivery, auth_kind, "
                        "secret_encrypted, secret_hint, deleted_at, parent_id "
                        f"FROM {schema}.connection WHERE id = :id FOR UPDATE"
                    ),
                    {"id": id},
                )
            ).one_or_none()
            if stored is None or stored.deleted_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Connection not found",
                )
            # One sign-in and one address for the whole server: they change
            # on the entry, never on one of its services.
            if stored.parent_id is not None:
                raise entry_conflict(stored.parent_id, ENTRY_SIGN_IN)
            source = prepare_apply_source(stored, obj_in)
            server = source.delivery == "server"
            wfs = stored.kind == "wfs"
            entry = stored.kind == "ogc"
            if wfs and obj_in.layers:
                raise _bad_request(
                    "A WFS connection takes no layers: its layers are copies " "in GOAT"
                )
            if server and obj_in.layers:
                raise _bad_request(
                    "A connection shown through GOAT takes no layers: GOAT "
                    "builds every request from the new address"
                )
            address_only = server or wfs
            live = await _live_layers(conn, id)
            placements = (
                []
                if address_only or entry
                else _place_apply_layers(
                    Connection(
                        name=stored.name,
                        kind=stored.kind,
                        url=source.url,
                        delivery=source.delivery,
                    ),
                    live,
                    obj_in.layers,
                )
            )

            await conn.execute(
                text(
                    f"UPDATE {schema}.connection SET name = :name, url = :url, "
                    "config = CAST(:config AS jsonb), delivery = :delivery, "
                    "auth_kind = :auth_kind, secret_encrypted = :token, "
                    "secret_hint = CAST(:hint AS jsonb), "
                    "service_description = NULL, described_at = NULL, "
                    "status = 'unknown', status_detail = NULL, "
                    "failing_since = NULL, updated_at = now() WHERE id = :id"
                ),
                {
                    "id": id,
                    "name": obj_in.name if obj_in.name is not None else stored.name,
                    "url": source.url,
                    "config": json.dumps(source.config),
                    "delivery": source.delivery,
                    "auth_kind": obj_in.auth_kind or stored.auth_kind,
                    "token": source.secret_encrypted,
                    "hint": None
                    if source.secret_hint is None
                    else json.dumps(source.secret_hint),
                },
            )
            services_moved = False
            if entry:
                outcome, services_moved = await _apply_services(
                    conn, id, source, live, obj_in.layers
                )
            elif address_only:
                # A WFS copy keeps its rows as they are; a server delivered
                # raster layer loses its own address and legends.
                if not wfs:
                    await _clear_layer_addresses(conn, id)
                # Every linked layer, rewritten or not: each one shows the
                # connection's new status and delivery.
                outcome = ApplyOutcome(
                    layer_ids=await _linked_layers(conn, [id]),
                    # WFS copies do not draw from the address.
                    updated=0 if wfs else len(live),
                    no_longer_offered=0,
                )
            else:
                await _write_placements(conn, id, placements)
                gone = sum(1 for _, placed in placements if placed is None)
                outcome = ApplyOutcome(
                    layer_ids=[layer_id for layer_id, _ in placements],
                    updated=len(placements) - gone,
                    no_longer_offered=gone,
                )
            auth_kind = obj_in.auth_kind or stored.auth_kind
            if services_moved or reaches_differently(stored, source, auth_kind):
                unpaused = await unpause_entry(conn, id)
                if unpaused:
                    logger.info(
                        "Connection %s applied: %s paused copies due again",
                        id,
                        len(unpaused),
                    )
            # Published snapshots show the new source in the same transaction
            # (spec 12); imported here, as crud_project imports this module.
            from core.crud.crud_project import patch_public_snapshots

            await patch_public_snapshots(conn, outcome.layer_ids)
        logger.info(
            "Connection %s applied: %s layers updated, %s no longer offered",
            id,
            outcome.updated,
            outcome.no_longer_offered,
        )
        return outcome

    async def soft_delete(self, db: AsyncSession, id: UUID) -> None:
        """Move the connection to the trash; its layers show "Source missing"."""
        await db.execute(
            text(
                f"UPDATE {settings.SCHEMA}.connection SET deleted_at = now() "
                "WHERE id = :id AND deleted_at IS NULL"
            ),
            {"id": id},
        )
        await db.commit()
        logger.info("Connection %s moved to the trash", id)

    async def usage(self, db: AsyncSession, id: UUID) -> ConnectionUsage:
        """How many live layers draw from the connection, and in how many
        live projects they are."""
        row = (
            await db.execute(
                text(
                    "SELECT count(DISTINCT l.id) AS layer_count, "
                    "count(DISTINCT p.id) AS project_count "
                    f"FROM {settings.SCHEMA}.connection_layer cl "
                    f"JOIN {settings.SCHEMA}.layer l "
                    "ON l.id = cl.layer_id AND l.deleted_at IS NULL "
                    f"LEFT JOIN {settings.SCHEMA}.layer_project lp ON lp.layer_id = l.id "
                    f"LEFT JOIN {settings.SCHEMA}.project p ON p.id = lp.project_id "
                    "AND p.deleted_at IS NULL AND NOT p.is_template_source "
                    "WHERE cl.connection_id = :id"
                ),
                {"id": id},
            )
        ).one()
        return ConnectionUsage(
            layer_count=row.layer_count, project_count=row.project_count
        )

    async def set_pinned(
        self, db: AsyncSession, id: UUID, user_id: UUID, pinned: bool
    ) -> None:
        """Pin or unpin for this user; pinning again keeps the first time."""
        await db.execute(
            text(
                f"INSERT INTO {settings.SCHEMA}.connection_user "
                "(connection_id, user_id, pinned_at) "
                "VALUES (:c, :u, CASE WHEN :p THEN now() END) "
                "ON CONFLICT (connection_id, user_id) DO UPDATE SET pinned_at = "
                "CASE WHEN :p THEN COALESCE(connection_user.pinned_at, now()) END"
            ),
            {"c": id, "u": user_id, "p": pinned},
        )
        await db.commit()

    async def touch_used(self, db: AsyncSession, id: UUID, user_id: UUID) -> None:
        """The user opened the connection or added layers from it (Recent)."""
        await db.execute(
            text(
                f"INSERT INTO {settings.SCHEMA}.connection_user "
                "(connection_id, user_id, last_used_at) VALUES (:c, :u, now()) "
                "ON CONFLICT (connection_id, user_id) DO UPDATE SET last_used_at = now()"
            ),
            {"c": id, "u": user_id},
        )
        await db.commit()

    async def set_status(
        self, db: AsyncSession, id: UUID, report: ConnectionStatusReport
    ) -> None:
        """Record what a browser saw. Raw SQL, so `updated_at` (the version
        geoapi signs and caches by) stays: a status is not an address change.
        `failing_since` keeps the first failure until the service answers.
        Only an apply on its entry sets or clears "No longer offered by the
        server" (`NO_LONGER_OFFERED_BY_THE_SERVER`): no report changes a row
        that holds it, and a report never stores it (sent as the detail, the
        failure is stored without one)."""
        detail = (
            None if report.detail == NO_LONGER_OFFERED_BY_THE_SERVER else report.detail
        )
        await db.execute(
            text(
                f"UPDATE {settings.SCHEMA}.connection SET status = :status, "
                "status_detail = :detail, checked_at = now(), "
                "failing_since = CASE WHEN :status = 'ok' THEN NULL "
                "ELSE COALESCE(failing_since, now()) END "
                "WHERE id = :id AND deleted_at IS NULL "
                "AND status_detail IS DISTINCT FROM :gone"
            ),
            {
                "id": id,
                "status": report.status,
                "detail": detail,
                "gone": NO_LONGER_OFFERED_BY_THE_SERVER,
            },
        )
        await db.commit()

    # --- grants (authorize with `get_readable(..., "share")` first) ----------

    async def grants(self, db: AsyncSession, id: UUID) -> ConnectionGrantsResponse:
        """Every grant on the connection, oldest first, named by
        `crud_share.list_grants`."""
        grants = await crud_share.list_grants(
            db, resource_type="connection", resource_id=id
        )
        return ConnectionGrantsResponse(
            grants=[ConnectionGrantRead(**asdict(grant)) for grant in grants]
        )

    async def set_grant(
        self,
        db: AsyncSession,
        id: UUID,
        *,
        granted_by: UUID,
        obj_in: ConnectionShareCreate,
    ) -> None:
        """Give the grantee `obj_in.role`, replacing a role it already has
        (`crud_share.upsert_grant`: 403 for a grantee outside the caller's
        organization, one statement). The connection row is not touched
        (geoapi versions by its `updated_at`)."""
        await crud_share.upsert_grant(
            db,
            resource_type="connection",
            resource_id=id,
            grantee_type=obj_in.grantee_type,
            grantee_id=obj_in.grantee_id,
            role=obj_in.role,
            granted_by=granted_by,
        )
        logger.info(
            "Connection %s shared with %s %s",
            id,
            obj_in.grantee_type,
            obj_in.grantee_id,
        )

    async def delete_grant(
        self, db: AsyncSession, id: UUID, grantee_type: GranteeType, grantee_id: UUID
    ) -> None:
        """Remove the grantee's grant on the connection; 404 when it has none."""
        removed = await crud_share.delete_grant(
            db,
            resource_type="connection",
            resource_id=id,
            grantee_type=grantee_type,
            grantee_id=grantee_id,
        )
        if not removed:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Grant not found"
            )
        logger.info(
            "Connection %s no longer shared with %s %s", id, grantee_type, grantee_id
        )

    async def find_or_create_browser(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        space_id: UUID,
        folder_id: UUID | None,
        kind: str,
        url: str,
    ) -> Connection:
        """The connection an old client's layer is drawn from (spec 11.3): a
        live, browser delivered connection without sign-in in `space_id`, of
        `kind` and with the same normalised address, that the caller can
        read; else a new one named "<host> (<KIND>)" with status "unknown".

        A new connection stores the normalised address (spec 11.1), as the
        backfill does: what an old client sends is one layer's GetMap or
        tile template, and its LAYERS or BBOX are not the service's address.

        The caller has already checked that it may add the layer to
        `folder_id` (the layer's folder, live and in `space_id`, or None). A
        new connection is filed in the space's `home` folder when the caller
        may write it, where connections live; else in `folder_id`, which the
        caller may write, so they can edit what they created (their only
        access may be a grant on that folder; a space viewer reads `home` but
        could not edit a connection there). The project import files the
        connections it creates by the same rule (goatlib
        `tools/project_connections.py`). ValueError for a kind other
        than wms, wmts, xyz or cog, an address a connection cannot hold (not
        http or https, no host, a user name and password), or a folder that is
        trashed or in another space. A service of an OGC services entry is
        never one: it is reached through its entry.
        """
        if kind not in BROWSER_COMPAT_KINDS:
            raise ValueError("Not a raster connection kind")
        url = check_service_url(url)
        if has_userinfo(url):
            raise ValueError(USERINFO_IN_ADDRESS)
        if folder_id is not None:
            folder = await db.get(Folder, folder_id)
            if (
                folder is None
                or folder.deleted_at is not None
                or folder.space_id != space_id
            ):
                raise ValueError("The folder is not a live folder of the space")

        candidates = (
            await db.execute(
                text(
                    f"SELECT c.id, c.url FROM {settings.SCHEMA}.connection c "
                    "WHERE c.space_id = :s AND c.kind = :k AND c.delivery = 'browser' "
                    "AND c.auth_kind = 'none' AND c.deleted_at IS NULL "
                    "AND c.parent_id IS NULL "
                    f"AND {settings.SCHEMA}.effective_role('connection', c.id, :u) "
                    "IS NOT NULL ORDER BY c.created_at, c.id"
                ),
                {"s": space_id, "k": kind, "u": user_id},
            )
        ).all()
        for candidate in candidates:
            if _same_address(kind, candidate.url, url):
                found = await db.get(Connection, candidate.id)
                assert found is not None
                return found

        home = await crud_space.home_folder_id(db, space_id)
        if home is None and await self._space_rank(db, space_id, user_id):
            home = await crud_space.ensure_root_folder(db, space_id)
        if home is not None and await authz.can(db, "folder", home, user_id, "write"):
            target = home
        elif folder_id is not None:
            target = folder_id
        else:
            target = home or await crud_space.ensure_root_folder(db, space_id)
        row = Connection(
            name=legacy_connection_name(_sign_in_host(url) or "", kind),
            kind=kind,
            url=normalize_address(kind, url),
            delivery="browser",
            auth_kind="none",
            status="unknown",
            user_id=user_id,
            space_id=space_id,
            folder_id=target,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        logger.info(
            "Connection %s created in space %s for an old client's layer",
            row.id,
            space_id,
        )
        return row


connection = CRUDConnection()


# --- what a layer read shows of the layer's connection (spec 10.6) -----------

#: The fields a layer read carries about Keep updated (phase 2 spec 14). They
#: change with every run, so a published snapshot leaves them out.
KEEP_UPDATED_READ_FIELDS = (
    "schedule",
    "refresh_status",
    "review_reason",
    "last_refresh_at",
    "last_success_at",
    "delivery_tag",
)
#: The fields a layer read carries about its connection, in
#: `LayerReadBaseAttributes`: the link (spec 10.6), then Keep updated.
LAYER_READ_FIELDS = (
    "connection_id",
    "connection",
    "connection_state",
    "connection_legend_urls",
    "connection_styles",
    "connection_source_layer",
    *KEEP_UPDATED_READ_FIELDS,
)
#: The connection kinds whose layers are vector tiles (`data_type` mvt): a
#: layer read names their source layer.
VECTOR_TILE_KINDS = frozenset({"vector_tiles", "ogcapi_tiles"})


@dataclass(frozen=True)
class LayerLink:
    """A layer's `connection_layer` row as layer reads use it: of its
    `resource` only the source layer of a vector tile layer."""

    #: None once the connection is gone: purged, or deleted with its space or
    #: folder.
    connection_id: UUID | None
    #: The connection's summary, trashed or not; None without a connection.
    summary: ConnectionSummary | None
    #: The row's own state: ok, no_longer_offered or source_missing.
    state: str
    legend_urls: list[str] | None
    styles: list[dict[str, Any]] | None
    #: `resource.source_layer`: the layer of the vector tiles a vector tile
    #: layer draws; None for other resources.
    source_layer: str | None = None
    # Keep updated, as the row stores it (`ScheduleOut.of` reads the
    # schedule from these names).
    schedule_freq: str = "off"
    schedule_time: time | None = None
    schedule_weekday: int | None = None
    schedule_monthday: int | None = None
    schedule_tz: str | None = None
    next_refresh_at: datetime | None = None
    refresh_status: str | None = None
    #: `review.reason`, never its detail.
    review_reason: str | None = None
    last_refresh_at: datetime | None = None
    last_success_at: datetime | None = None


async def layer_links(
    db: AsyncSession | AsyncConnection, layer_ids: Iterable[UUID]
) -> dict[UUID, LayerLink]:
    """The links of the given layers by layer id, in one query; a layer
    without one is not in the result. Trashed connections are included, and
    there is no access check: the caller reads the layers. A connection
    (`session_manager.transaction()`) reads the rows its transaction wrote.

    A layer of a service of an OGC services entry keeps the service's id and
    kind, and takes the rest from the entry (spec 7.2): its name, delivery,
    "Can be shown in published projects" and trash state, and a sign-in the
    entry asks for."""
    wanted = list(dict.fromkeys(layer_ids))
    if not wanted:
        return {}
    rows = (
        await db.execute(
            text(
                "SELECT cl.layer_id, cl.connection_id, cl.state, cl.legend_urls, "
                "cl.styles, cl.schedule_freq, cl.schedule_time, cl.schedule_weekday, "
                "cl.schedule_monthday, cl.schedule_tz, cl.next_refresh_at, "
                "cl.refresh_status, cl.review->>'reason' AS review_reason, "
                "cl.last_refresh_at, cl.last_success_at, "
                "CASE WHEN jsonb_typeof(cl.resource -> 'source_layer') = 'string' "
                "THEN cl.resource ->> 'source_layer' END AS source_layer, "
                "c.id AS summary_id, e.name, c.kind, "
                "CASE WHEN e.status = 'needs_sign_in' THEN e.status "
                "ELSE c.status END AS status, "
                "e.delivery, e.allow_public, e.deleted_at IS NOT NULL AS trashed "
                f"FROM {settings.SCHEMA}.connection_layer cl "
                f"LEFT JOIN {settings.SCHEMA}.connection c ON c.id = cl.connection_id "
                f"LEFT JOIN {settings.SCHEMA}.connection e "
                "ON e.id = COALESCE(c.parent_id, c.id) "
                "WHERE cl.layer_id = ANY(:ids)"
            ),
            {"ids": wanted},
        )
    ).all()
    links: dict[UUID, LayerLink] = {}
    for row in rows:
        summary = (
            ConnectionSummary(
                id=row.summary_id,
                name=row.name,
                kind=row.kind,
                status=row.status,
                delivery=row.delivery,
                allow_public=row.allow_public,
                trashed=row.trashed,
            )
            if row.summary_id is not None
            else None
        )
        links[row.layer_id] = LayerLink(
            connection_id=row.connection_id,
            summary=summary,
            state=row.state,
            legend_urls=list(row.legend_urls) if row.legend_urls is not None else None,
            styles=row.styles if isinstance(row.styles, list) else None,
            source_layer=row.source_layer,
            schedule_freq=row.schedule_freq,
            schedule_time=row.schedule_time,
            schedule_weekday=row.schedule_weekday,
            schedule_monthday=row.schedule_monthday,
            schedule_tz=row.schedule_tz,
            next_refresh_at=row.next_refresh_at,
            refresh_status=row.refresh_status,
            review_reason=row.review_reason,
            last_refresh_at=row.last_refresh_at,
            last_success_at=row.last_success_at,
        )
    return links


def layer_state(link: LayerLink | None) -> str | None:
    """What a layer read says of the layer's source, None without a link.

    `source_missing` when the row says so, when the connection is gone (a
    space or folder hard delete leaves the row's state as it was) or when it
    is trashed; else `needs_sign_in` when the connection asks for a sign-in;
    else `no_longer_offered` from the row; else `ok`.
    """
    if link is None:
        return None
    if (
        link.state == "source_missing"
        or link.connection_id is None
        or link.summary is None
        or link.summary.trashed
    ):
        return "source_missing"
    if link.summary.status == "needs_sign_in":
        return "needs_sign_in"
    if link.state == "no_longer_offered":
        return "no_longer_offered"
    return "ok"


def _is_web_address(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        check_legend_url(value)
    except ValueError:
        return False
    return True


def _offered_style(entry: Any, browser: bool) -> OfferedStyle | None:
    """A stored style entry as a read shows it, or None when it does not
    validate. A legend URL that does not validate is dropped, the style kept."""
    if not isinstance(entry, Mapping):
        return None
    fields = {"name": entry.get("name"), "title": entry.get("title")}
    legend_url = entry.get("legend_url") if browser else None
    try:
        return OfferedStyle(**fields, legend_url=legend_url)
    except ValidationError:
        if legend_url is None:
            return None
    try:
        return OfferedStyle(**fields)
    except ValidationError:
        return None


def delivery_tag(link: LayerLink) -> Literal["live", "copy"] | None:
    """How the layer's data gets there: a copy in GOAT or live from the
    service, by its connection's kind; None once the connection is gone
    (the kind is not known)."""
    if link.summary is None:
        return None
    if link.summary.kind in COPY_KINDS:
        return "copy"
    if link.summary.kind in LIVE_KINDS:
        return "live"
    return None


def layer_read_fields(link: LayerLink | None) -> dict[str, Any]:
    """The connection fields of a layer read (`LAYER_READ_FIELDS`), all None
    without a link.

    Keep updated (schedule, status, review reason, last refresh and last
    good read) for a copy, so the layer panel decides without another
    request. Once the connection is gone its kind is unknown: a row whose
    schedule is not Off still shows it, as geoapi keeps refusing edits by
    it. A status nothing wrote yet reads Updated.

    Legend URLs only when the connection is known to deliver to the browser:
    the gateway builds a server delivered layer's legends, and a link whose
    connection is gone shows none either. The styles come with both
    deliveries, their `legend_url` under the same rule. The column is free
    JSONB that a backfill also writes, so only what validates is kept (a
    legend URL must be an http or https address): a stored entry never fails
    the read.
    """
    if link is None:
        return dict.fromkeys(LAYER_READ_FIELDS)
    browser = link.summary is not None and link.summary.delivery == "browser"
    legend_urls = (
        [url for url in link.legend_urls if _is_web_address(url)]
        if browser and link.legend_urls is not None
        else None
    )
    styles = None
    if isinstance(link.styles, list):
        offered = (_offered_style(entry, browser) for entry in link.styles)
        styles = [style for style in offered if style is not None]
    tag = delivery_tag(link)
    vector_tiles = link.summary is not None and link.summary.kind in VECTOR_TILE_KINDS
    # A copy; or, its connection gone, a row whose schedule says it was one.
    kept = tag == "copy" or (tag is None and link.schedule_freq != "off")
    return {
        "connection_id": link.connection_id,
        "connection": link.summary,
        "connection_state": layer_state(link),
        "connection_legend_urls": legend_urls,
        "connection_styles": styles,
        "connection_source_layer": link.source_layer if vector_tiles else None,
        "schedule": ScheduleOut.of(link) if kept else None,
        "refresh_status": shown_status(link.refresh_status) if kept else None,
        "review_reason": link.review_reason if kept else None,
        "last_refresh_at": link.last_refresh_at if kept else None,
        "last_success_at": link.last_success_at if kept else None,
        "delivery_tag": tag,
    }
