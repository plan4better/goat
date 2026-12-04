from datetime import datetime, time
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    Time,
)
from sqlalchemy.dialects.postgresql import ARRAY, BYTEA, JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as UUID_PG
from sqlmodel import Column, DateTime, Field, SQLModel, text

from core.core.config import settings
from core.db.models._base_class import DateTimeBase


class Connection(DateTimeBase, table=True):
    """A saved way to reach one data source: a WMS, WMTS, XYZ, COG or WFS
    service (connections spec section 6), or an OGC service entry (kind
    ``ogc``) and its children, one per service kind it has layers of
    (connectors phase 2 spec 7.2).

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
        Index("ix_connection_parent_id", "parent_id"),
        # One child per kind of an OGC service entry (connection_child).
        Index(
            "ux_connection_parent_kind",
            "parent_id",
            "kind",
            unique=True,
            postgresql_where=text("parent_id IS NOT NULL"),
        ),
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
    parent_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.connection.id", ondelete="CASCADE"),
            nullable=True,
        ),
        description=(
            "The OGC service entry a child belongs to; NULL everywhere else. A "
            "child resolves its sign-in, config, access and trash through it."
        ),
    )
    default_schedule: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB(none_as_null=True), nullable=True),
        description=(
            'The schedule new copies get, {"freq", "time", "weekday", '
            '"monthday"}; NULL means the connector\'s default.'
        ),
    )
    reached_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description=(
            "Last successful contact with the service; never moves updated_at."
        ),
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
        # The dispatcher's due copies; a copy queued by "Refresh all now" can
        # be Off, so the predicate is the time, not the schedule.
        Index(
            "ix_connection_layer_due",
            "next_refresh_at",
            postgresql_where=text("next_refresh_at IS NOT NULL"),
        ),
        CheckConstraint(
            "schedule_freq IN ('off', 'hourly', 'daily', 'weekly', 'monthly')",
            name="ck_connection_layer_schedule_freq",
        ),
        CheckConstraint(
            "schedule_time IN ('06:00', '12:00', '18:00')",
            name="ck_connection_layer_schedule_time",
        ),
        CheckConstraint(
            "schedule_weekday BETWEEN 1 AND 7",
            name="ck_connection_layer_schedule_weekday",
        ),
        CheckConstraint(
            "schedule_monthday IN (1, 5, 10, 15, 20, 28)",
            name="ck_connection_layer_schedule_monthday",
        ),
        CheckConstraint(
            "refresh_status IN ('updated', 'refreshing', 'paused', 'needs_review')",
            name="ck_connection_layer_refresh_status",
        ),
        CheckConstraint(
            "waive_check IN ('column_removed', 'zero_rows')",
            name="ck_connection_layer_waive_check",
        ),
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
    schedule_freq: str = Field(
        default="off",
        sa_column=Column(Text, nullable=False, server_default="off"),
        description="off, hourly, daily, weekly or monthly; always off for live layers.",
    )
    schedule_time: time | None = Field(
        default=None,
        sa_column=Column(Time, nullable=True),
        description="Daily only: 06:00, 12:00 or 18:00; NULL is at night.",
    )
    schedule_weekday: int | None = Field(
        default=None,
        sa_column=Column(SmallInteger, nullable=True),
        description="Weekly only: 1 (Monday) to 7.",
    )
    schedule_monthday: int | None = Field(
        default=None,
        sa_column=Column(SmallInteger, nullable=True),
        description="Monthly only: 1, 5, 10, 15, 20 or 28.",
    )
    schedule_tz: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description=(
            "IANA zone the browser sent with the schedule; NULL falls back to "
            "the deployment's TZ, else UTC."
        ),
    )
    next_refresh_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="When the next run is due; NULL while Off, paused or held.",
    )
    refresh_status: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="updated, refreshing, paused or needs_review; NULL for live layers.",
    )
    failure_count: int = Field(
        default=0,
        sa_column=Column(SmallInteger, nullable=False, server_default=text("0")),
        description="Consecutive failed or skipped runs.",
    )
    last_refresh_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="When the last run ended.",
    )
    last_success_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
        description="When the last successful run ended.",
    )
    review: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB(none_as_null=True), nullable=True),
        description='While needs_review: {"reason", "detail"}.',
    )
    source_version: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="ETag, Last-Modified or content hash of the last good read.",
    )
    waive_check: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description=(
            'The check "Refresh anyway" skips for exactly the next run: '
            "column_removed or zero_rows."
        ),
    )


class ConnectionRefreshRun(SQLModel, table=True):
    """One refresh of a kept-updated copy: the refresh log, and the lease
    that keeps two runs of one layer from overlapping (at most one row per
    layer is ``running``)."""

    __tablename__ = "connection_refresh_run"
    __table_args__ = (
        Index(
            "ux_connection_refresh_run_running",
            "layer_id",
            unique=True,
            postgresql_where=text("outcome = 'running'"),
        ),
        CheckConstraint(
            "char_length(message) <= 500", name="ck_connection_refresh_run_message"
        ),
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
    )
    layer_id: UUID = Field(
        sa_column=Column(
            UUID_PG(as_uuid=True),
            ForeignKey(f"{settings.SCHEMA}.layer.id", ondelete="CASCADE"),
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
    batch_id: UUID = Field(
        sa_column=Column(UUID_PG(as_uuid=True), nullable=False),
        description="One dispatcher claim per connection per tick; the log groups by it.",
    )
    trigger: str = Field(
        sa_column=Column(Text, nullable=False),
        description="schedule, manual, retry, apply or import.",
    )
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            DateTime(timezone=True), nullable=False, server_default=text("now()")
        ),
    )
    finished_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    outcome: str = Field(
        default="running",
        sa_column=Column(Text, nullable=False, server_default="running"),
        description="running, ok, unchanged, held, failed, skipped or cancelled.",
    )
    reason: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="Why a run did not end ok, e.g. unreachable or zero_rows.",
    )
    message: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="One neutral sentence, without URL query or secret.",
    )
    rows: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    bytes: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    pages: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    capped: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    job_id: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="The Windmill job id.",
    )
    requested_by: UUID | None = Field(
        default=None,
        sa_column=Column(UUID_PG(as_uuid=True), nullable=True),
        description="Who started a manual run or retry; NULL for scheduled runs.",
    )


# The log of a connection, newest first. Declared on the table: a descending
# column needs the column object.
Index(
    "ix_connection_refresh_run_connection",
    ConnectionRefreshRun.__table__.c.connection_id,
    ConnectionRefreshRun.__table__.c.started_at.desc(),
)


class ConnectionJobGrant(SQLModel, table=True):
    """A sign-in sealed for one tools job, redeemed once by that job through
    processes. Job logins have no privilege on this table."""

    __tablename__ = "connection_job_grant"
    __table_args__ = (
        Index("ix_connection_job_grant_expires_at", "expires_at"),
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
    )
    connection_id: UUID | None = Field(
        default=None, sa_column=Column(UUID_PG(as_uuid=True), nullable=True)
    )
    job_id: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="Set as soon as Windmill returns the job id.",
    )
    ciphertext: bytes = Field(
        # Kept out of the repr, like the connection's secret.
        repr=False,
        sa_column=Column(BYTEA, nullable=False),
    )
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class ChildJobParent(SQLModel, table=True):
    """A job processes submitted that may start jobs of its own (the workflow
    runner, a bundle tool), with the user it was submitted for. processes
    starts a child only for a job it recorded here, for this user. Job
    logins have no privilege on this table."""

    __tablename__ = "child_job_parent"
    __table_args__ = (
        Index("ix_child_job_parent_expires_at", "expires_at"),
        {"schema": settings.SCHEMA},
    )

    job_id: str = Field(sa_column=Column(Text, primary_key=True, nullable=False))
    script_path: str = Field(sa_column=Column(Text, nullable=False))
    user_id: UUID = Field(sa_column=Column(UUID_PG(as_uuid=True), nullable=False))
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class ConnectorRequest(SQLModel, table=True):
    """A user's "Ask for it" on a connector GOAT does not offer yet."""

    __tablename__ = "connector_request"
    __table_args__ = (
        CheckConstraint(
            'char_length("text") <= 1000', name="ck_connector_request_text"
        ),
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
    )
    connector: str = Field(sa_column=Column(Text, nullable=False))
    user_id: UUID | None = Field(
        default=None, sa_column=Column(UUID_PG(as_uuid=True), nullable=True)
    )
    organization_id: UUID | None = Field(
        default=None, sa_column=Column(UUID_PG(as_uuid=True), nullable=True)
    )
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(
            DateTime(timezone=True), nullable=False, server_default=text("now()")
        ),
    )
    # Declared last: the field name shadows sqlmodel's `text` in the class body.
    text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
