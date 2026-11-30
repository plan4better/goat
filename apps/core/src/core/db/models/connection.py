from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, ForeignKey, Index, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as UUID_PG
from sqlmodel import Column, DateTime, Field, SQLModel, text

from core.core.config import settings
from core.db.models._base_class import DateTimeBase


class Connection(DateTimeBase, table=True):
    """A saved way to reach one data source: a WMS, WMTS, XYZ, COG or WFS
    service (connections spec section 6).

    Scoped to a space like any other content: visibility and roles come from
    ``effective_role`` with ``connection`` as a resource type. ``kind``,
    ``delivery``, ``auth_kind`` and ``status`` are plain text validated in the
    app, like ``layer.data_type``, so a later kind needs no migration. The
    sign-in is a SecretBox token that no response carries. A gallery
    connection (phase 2) has no owner, space or folder; a user's connection is
    filed in its space's ``home`` folder.
    """

    __tablename__ = "connection"
    __table_args__ = (
        Index("ix_connection_space_id", "space_id"),
        {"schema": settings.SCHEMA},
    )

    id: UUID | None = Field(
        default=None,
        sa_column=Column(
            UUID_PG(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=text("uuid_generate_v4()"),
        ),
        description="Connection ID",
    )
    name: str = Field(
        sa_column=Column(Text, nullable=False),
        description="Connection name: the service's title, else its host.",
        max_length=255,
    )
    description: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="Item text, as every content item has one.",
    )
    kind: str = Field(
        sa_column=Column(Text, nullable=False),
        description="wms, wmts, xyz, cog or wfs.",
    )
    url: str = Field(
        sa_column=Column(Text, nullable=False),
        description="The address as normalised; never carries a sign-in.",
    )
    config: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
        description=(
            "Non secret, kind specific settings: detected version, title, api "
            "key placement and name, layer_count."
        ),
    )
    delivery: str = Field(
        sa_column=Column(Text, nullable=False),
        description="browser or server: who requests the service's tiles.",
    )
    auth_kind: str = Field(
        default="none",
        sa_column=Column(Text, nullable=False, server_default="none"),
        description="none, basic or api_key.",
    )
    secret_encrypted: str | None = Field(
        default=None,
        # Kept out of the repr so a logged or raised model never prints it.
        repr=False,
        sa_column=Column(Text, nullable=True),
        description=(
            "SecretBox token of the sign-in as a JSON object; NULL when "
            "auth_kind is none. Never in a response, a log or an export."
        ),
    )
    secret_hint: dict[str, Any] | None = Field(
        default=None,
        # none_as_null: a cleared value is SQL NULL, not a JSON null.
        sa_column=Column(JSONB(none_as_null=True), nullable=True),
        description='Non secret display values: {"username"} or {"key_last4"}.',
    )
    allow_public: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
        description="Its layers can be shown in published projects (D9).",
    )
    restricted: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
        description="Restricted (D9): members of the connection's space do not get the space default role on it; grants still apply.",
    )
    status: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
        description="ok, failed, needs_sign_in or unknown.",
    )
    status_detail: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description='Neutral message, e.g. "The server answers 404 Not found".',
    )
    checked_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="When the status was last checked.",
    )
    failing_since: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="When the service started failing; NULL while it answers.",
    )
    gallery_id: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="Phase 2 gallery entry; NULL for a user's connection.",
    )
    user_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        description='Connection creator. Nullable: informational "created by", survives the user; NULL for a gallery connection.',
    )
    space_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.space.id", ondelete="CASCADE"),
            nullable=True,
        ),
        description="Space this connection belongs to. NULL for a gallery connection.",
    )
    folder_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.folder.id", ondelete="CASCADE"),
            nullable=True,
        ),
        description="Folder this connection lives in. NULL for a gallery connection.",
    )
    deleted_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="Soft-delete timestamp; NULL while the connection is live.",
    )
    service_description: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB(none_as_null=True), nullable=True),
        description=(
            "The last service description geoapi read, without key parameters "
            "or the connection's secrets. Written only by geoapi, cleared by "
            "an address, sign-in or delivery change, never in a response or "
            "an export."
        ),
    )
    described_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="When service_description was read.",
    )


class ConnectionUser(SQLModel, table=True):
    """A user's own state on a connection, for the rail: when they pinned it
    and when they last used it (opened its view or added layers from it).
    Deleted with the connection or the user."""

    __tablename__ = "connection_user"
    __table_args__ = {"schema": settings.SCHEMA}

    connection_id: UUID = Field(
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.connection.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        )
    )
    user_id: UUID = Field(
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.user.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        )
    )
    pinned_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_used_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )


class ConnectionLayer(SQLModel, table=True):
    """What a connection layer shows (D21): one row per ``layer`` drawn from a
    connection, the layer itself gets no column.

    Written only by server code (connection endpoints, layer create from a
    connection, apply, project import, backfill), never by ``PUT /layer/{id}``.
    ``resource`` is validated with goatlib's ``parse_resource`` by every
    writer, not by the database. Losing the connection keeps the row with
    ``connection_id`` NULL. Only the purge path also sets ``state`` to
    ``source_missing``: a connection deleted with its space or folder leaves
    ``state`` as it was, so readers treat a NULL ``connection_id`` as
    ``source_missing`` whatever ``state`` says.
    """

    __tablename__ = "connection_layer"
    __table_args__ = (
        Index("ix_connection_layer_connection_id", "connection_id"),
        {"schema": settings.SCHEMA},
    )

    layer_id: UUID = Field(
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.layer.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        )
    )
    connection_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.connection.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    resource: dict[str, Any] = Field(
        sa_column=Column(JSONB, nullable=False),
        description="What the layer shows of the service, typed per kind.",
    )
    legend_urls: list[str] | None = Field(
        default=None,
        sa_column=Column(ARRAY(Text), nullable=True),
        description="Browser delivery only; the gateway builds server delivery legends.",
    )
    styles: list[dict[str, Any]] | None = Field(
        default=None,
        sa_column=Column(JSONB(none_as_null=True), nullable=True),
        description=(
            "The styles the service offers for a resource naming one service "
            'layer, [{"name", "title", "legend_url"}] in the service\'s order, '
            "legend_url only for browser delivery; NULL otherwise."
        ),
    )
    state: str = Field(
        default="ok",
        sa_column=Column(Text, nullable=False, server_default="ok"),
        description="ok, no_longer_offered or source_missing.",
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")
        ),
    )
