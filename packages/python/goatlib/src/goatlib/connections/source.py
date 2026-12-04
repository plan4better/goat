"""Where a WFS copy's address and sign-in come from, and the one entry both
tools (``layer_import``, ``layer_update``) copy through.

A saved connection is read from ``customer.connection``, an OGC service's
child through its parent (spec 7.2), and its sign-in comes from the job's
grant (``goatlib.grants.current_signin``): nothing is decrypted in a job, and
the job's arguments name only the connection. An address an old client, a script or an
API user sends as ``wfs_url``, and the address a layer that was never linked
to a connection keeps in ``other_properties``, run the same pipeline without
a sign-in. Either way the service is read with our own client
(``UpstreamClient``: the guard on every request and redirect, the sign-in
only for the connection's host, the limits) and the features are copied with
``copy_wfs_layer``; nothing hands a URL to GDAL or DuckDB.

The database connection is the caller's (asyncpg, goatlib's ``full`` extra);
the client loads where it is used (the ``connections`` extra).
"""

from __future__ import annotations

import json
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from goatlib.connections.address import host_of
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.copy import CopyResult, copy_wfs_layer
from goatlib.connections.guard import parse_private_hosts
from goatlib.connections.inspect import (
    MAX_ROUNDS,
    Described,
    inspect_step,
    service_host,
)
from goatlib.connections.limits import INSPECT_MAX_BYTES, fetched_bytes
from goatlib.connections.model import (
    FetchedDocument,
    ServiceDescription,
    ServiceRefused,
)
from goatlib.connections.registry import adapter_for
from goatlib.connections.resources import WfsResource, parse_resource

if TYPE_CHECKING:
    from goatlib.connections.fetch import UpstreamClient
    from goatlib.grants import SignIn
    from goatlib.tools.base import ToolSettings


@dataclass(frozen=True)
class ConnectionSource:
    """What a copy reads: the address as stored (a connection's never holds
    a sign-in), the sign-in for its host, the hosts that may resolve to a
    private address (``CONNECTION_PRIVATE_HOSTS``) and the secrets every
    text about the copy is redacted with. The secrets stay out of the
    ``repr``, as ``UpstreamAuth`` keeps its own out."""

    address: str
    auth: UpstreamAuth
    private_hosts: frozenset[str]
    secrets: list[str] = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class WfsCopy(CopyResult):
    """A copy and the resource it copied: the feature type and the CRS the
    service names first for it, what a new layer's ``connection_layer`` row
    holds. Keyword only, so a field ``CopyResult`` gains with a default does
    not break it."""

    resource: WfsResource


def _json_object(value: object) -> dict[str, Any]:
    """A jsonb value as a dict: asyncpg hands jsonb back as text unless a
    codec is registered, and the tools' pools register none. Anything that
    is no JSON object is an empty one."""
    if isinstance(value, str | bytes):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _signin(connection_id: str, entry_id: str) -> SignIn:
    """The grant's sign-in for the connection. A child has no sign-in of its
    own, so a grant for its entry (the parent) serves it too."""
    from goatlib.grants import GrantRefused, current_signin

    try:
        return current_signin(connection_id)
    except GrantRefused:
        if entry_id == connection_id:
            raise
        return current_signin(entry_id)


def _auth(row: Any, connection_id: str) -> UpstreamAuth:
    """The connection's sign-in for its host, from the job's grant, placed
    as the connection's stored ``config`` says. A grant whose sign-in is not
    of the connection's kind fails the copy: the copy would otherwise run
    unsigned and the service would refuse it, or answer what an anonymous
    caller may see.

    The grant seals the hosts the sign-in may go to (``SignIn.hosts``): a
    connection whose address names another host, or plain http where the
    seal asks for https, is refused before any request, whatever the row
    says now."""
    from goatlib.grants import GrantRefused

    host = service_host(row["url"]) or ""
    kind = row["auth_kind"]
    if kind not in ("basic", "api_key"):
        return UpstreamAuth(kind="none", host=host)
    signin = _signin(connection_id, str(row["entry_id"]))
    if signin.auth_kind != kind:
        raise ValueError("The connection's sign-in cannot be read")
    if host not in signin.hosts:
        raise GrantRefused("The grant is for another host")
    if not signin.sealed_for(row["url"]):
        # The host is sealed: the scheme is what the seal refuses.
        raise GrantRefused("The grant's sign-in may not be sent over plain http")
    if kind == "basic":
        return UpstreamAuth(
            kind="basic",
            host=host,
            username=signin.username,
            password=signin.password,
            https_only=signin.https_only,
        )
    config = _json_object(row["config"])
    key_in = config.get("api_key_in")
    key_name = config.get("api_key_name")
    return UpstreamAuth(
        kind="api_key",
        host=host,
        key=signin.key,
        key_in="header" if key_in == "header" else "query",
        key_name=key_name if isinstance(key_name, str) and key_name else "apikey",
        https_only=signin.https_only,
    )


async def load_connection_source(
    conn: Any, schema: str, connection_id: str, settings: ToolSettings
) -> ConnectionSource:
    """The saved WFS connection ``connection_id`` with its sign-in from the
    job's grant.

    ``conn`` is an asyncpg connection or pool. A child of an OGC service
    entry reads its sign-in kind, key placement and trash state from its
    parent; its own columns for these are never read. ``ValueError
    ("Connection not found")`` for an id that names no connection or a
    trashed one, ``ValueError("The connection's sign-in cannot be read")``
    when the grant holds no sign-in of the connection's kind, the grant's
    ``GrantMissing`` or ``GrantRefused`` when the job holds no grant, one
    for another connection, or one sealed to another host or to https while
    the address is http, and a ``ValueError`` for a connection of another
    kind, which has no features to copy.
    """
    try:
        key = uuid.UUID(str(connection_id))
    except ValueError:
        raise ValueError("Connection not found") from None
    row = await conn.fetchrow(
        f"SELECT c.kind, c.url, e.id AS entry_id, e.auth_kind, e.config "
        f"FROM {schema}.connection c "
        f"JOIN {schema}.connection e ON e.id = COALESCE(c.parent_id, c.id) "
        "WHERE c.id = $1 AND e.deleted_at IS NULL",
        key,
    )
    if row is None:
        raise ValueError("Connection not found")
    if row["kind"] != "wfs":
        raise ValueError("Only a WFS connection's features can be copied")
    auth = _auth(row, str(key))
    return ConnectionSource(
        address=row["url"],
        auth=auth,
        private_hosts=parse_private_hosts(settings.connection_private_hosts),
        secrets=auth.secrets(),
    )


async def load_layer_source(
    conn: Any, schema: str, layer_id: str, settings: ToolSettings
) -> tuple[ConnectionSource, str] | None:
    """The connection a WFS copy was made from and the feature type its
    ``connection_layer`` row names; None for a layer without that row.

    ``ValueError("Connection not found")`` when the row's connection is gone
    or trashed, and a ``ValueError`` that quotes nothing stored when the
    row's resource is no WFS resource.
    """
    row = await conn.fetchrow(
        f"SELECT connection_id, resource FROM {schema}.connection_layer "
        "WHERE layer_id = $1",
        uuid.UUID(str(layer_id)),
    )
    if row is None:
        return None
    if row["connection_id"] is None:
        raise ValueError("Connection not found")
    source = await load_connection_source(
        conn, schema, str(row["connection_id"]), settings
    )
    try:
        resource = parse_resource("wfs", _json_object(row["resource"]))
    except ValueError:
        # The validation error would quote the stored values.
        raise ValueError("The layer's link to its connection cannot be read") from None
    return source, cast(WfsResource, resource).type_name


def source_from_address(address: str, settings: ToolSettings) -> ConnectionSource:
    """The address as given, without a sign-in: the old ``wfs_url`` import
    and the refresh of a layer that has no ``connection_layer`` row. A key
    already in such an address is redacted from logs and errors by its
    parameter name (``redact_credentials``)."""
    return ConnectionSource(
        address=address,
        auth=UpstreamAuth(kind="none", host=host_of(address) or ""),
        private_hosts=parse_private_hosts(settings.connection_private_hosts),
        secrets=[],
    )


async def load_description(
    client: UpstreamClient, source: ConnectionSource
) -> ServiceDescription:
    """The service's description, read on the server with the sign-in: the
    rounds of documents ``inspect_step`` names for a WFS, at most
    ``MAX_ROUNDS``. A request that fails becomes the document the engine
    reads the failure from (``document_from_error``: a 401 stays a 401), so
    the result is the engine's ``ServiceRefused``, its detail redacted with
    the sign-in's secrets.

    Fetching stops mid-round once the bodies read pass
    ``limits.INSPECT_MAX_BYTES``, so an inspection holds the budget plus at
    most one document; the engine then gets one more step with what it has,
    and an answer that still needs documents is ``document_refused``."""
    from goatlib.connections.fetch import (
        DOCUMENT_LIMITS,
        UpstreamError,
        document_from_error,
    )

    documents: dict[str, FetchedDocument] = {}
    over_budget = False
    for rounds in range(MAX_ROUNDS + 1):
        step = inspect_step(
            source.address,
            kind="wfs",
            documents=dict(documents),
            secrets=source.secrets,
        )
        if isinstance(step, Described):
            return step.description
        if over_budget:
            raise ServiceRefused("document_refused")
        if rounds == MAX_ROUNDS:
            break
        for url in step.urls:
            try:
                response = await client.get(
                    url, auth=source.auth, limits=DOCUMENT_LIMITS, connection_id=None
                )
            except UpstreamError as error:
                documents[url] = document_from_error(url, error)
            else:
                documents[url] = response.to_document(url)
            if fetched_bytes(documents) > INSPECT_MAX_BYTES:
                over_budget = True
                break
    # The engine needs fewer rounds than MAX_ROUNDS for a WFS; a service
    # that keeps asking for more is not one.
    raise ServiceRefused("unrecognised")


def _resource(description: ServiceDescription, type_name: str | None) -> WfsResource:
    """The resource to copy: the named feature type, else the first one the
    service lists, in the CRS the service names first for it."""
    if not type_name:
        if not description.layers:
            raise ValueError("The service offers no feature types")
        type_name = description.layers[0].name
    elif description.layer(type_name) is None:
        raise ValueError(f"The service no longer offers {type_name}")
    resource = adapter_for("wfs").default_resource(description, [type_name])
    return cast(WfsResource, resource)


def _upstream_client(private_hosts: frozenset[str]) -> UpstreamClient:
    """The client of one run."""
    from goatlib.connections.fetch import UpstreamClient

    return UpstreamClient(private_hosts=private_hosts)


async def run_wfs_copy(
    source: ConnectionSource, type_name: str | None, work_dir: Path
) -> WfsCopy:
    """Copies ``type_name`` (the first feature type when None) from the
    service: one client for the run, closed when it ends, the description,
    then ``copy_wfs_layer`` into a fresh directory below ``work_dir``.

    ``ValueError("The service no longer offers <name>")`` for a type the
    description does not list, before any GetFeature is sent;
    ``ServiceRefused`` when the service cannot be described; whatever the
    copy refuses with.
    """
    client = _upstream_client(source.private_hosts)
    try:
        description = await load_description(client, source)
        resource = _resource(description, type_name)
        result = await copy_wfs_layer(
            client,
            description,
            resource,
            source.auth,
            Path(tempfile.mkdtemp(dir=work_dir)),
        )
    finally:
        await client.aclose()
    return WfsCopy(
        parquet=result.parquet,
        metadata=result.metadata,
        route=result.route,
        resource=resource,
    )
