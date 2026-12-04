"""Request and response shapes of Keep updated: schedules (connectors phase 2
spec 12.1), the Keep updated tab and the refresh log (12.7, 14), and the
review of a held refresh with the columns it is about (12.5, 12.6).

What people send is checked with goatlib's ``Schedule``, the one rule the
dispatcher and the refresh job compute slots with: a weekly schedule needs a
weekday, a monthly one a day of the month, a time of day is for daily only,
and a zone must be one the server knows. Read shapes take what a row holds as
it is.
"""

from datetime import datetime, time
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from goatlib.connections.schedule import (
    FixedTime,
    Monthday,
    Schedule,
    ScheduleFreq,
)
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)


def _checked(fields: dict[str, Any]) -> Schedule:
    """``fields`` as a ``Schedule``; ValueError with its first problem (a 422)
    when they are none."""
    try:
        return Schedule.model_validate(fields)
    except ValidationError as error:
        raise ValueError(error.errors()[0]["msg"].removeprefix("Value error, "))


class ScheduleDefault(BaseModel):
    """A schedule without a zone: a connection's "Default for new layers"
    (`connection.default_schedule`). Each copy it is applied to keeps the
    zone of whoever applies it."""

    freq: ScheduleFreq
    #: Daily only: 06:00, 12:00 or 18:00; None is at night.
    time: FixedTime | None = None
    #: Weekly only: 1 (Monday) to 7.
    weekday: int | None = None
    #: Monthly only: 1, 5, 10, 15, 20 or 28.
    monthday: Monthday | None = None

    @model_validator(mode="after")
    def _shape(self) -> Self:
        _checked(self.model_dump(include={"freq", "time", "weekday", "monthday"}))
        return self

    def schedule(self, tz: str | None = None) -> Schedule:
        """This schedule in the zone ``tz`` (None: the deployment's)."""
        return _checked(
            {
                **self.model_dump(include={"freq", "time", "weekday", "monthday"}),
                "tz": tz,
            }
        )


class ScheduleIn(ScheduleDefault):
    """`PUT /layer/{id}/schedule`: a copy's schedule with the browser's zone."""

    #: The browser's IANA zone; None falls back to the deployment's `TZ`.
    tz: str | None = None
    #: Turn the schedule on although the copy has edits since its last good
    #: read, which the next refresh replaces (spec 12.9).
    confirm_replace_edits: bool = False

    @model_validator(mode="after")
    def _shape(self) -> Self:
        _checked(self.model_dump(include={"freq", "time", "weekday", "monthday", "tz"}))
        return self


class ScheduleOut(BaseModel):
    """A copy's stored schedule and when it next refreshes (None while Off,
    paused or stopped by a review)."""

    freq: str
    time: str | None = None
    weekday: int | None = None
    monthday: int | None = None
    tz: str | None = None
    next_refresh_at: datetime | None = None

    @classmethod
    def of(cls, row: Any) -> "ScheduleOut":
        """From a ``connection_layer`` row (its ``schedule_*`` columns)."""
        stored: time | None = row.schedule_time
        return cls(
            freq=row.schedule_freq,
            time=stored.strftime("%H:%M") if stored is not None else None,
            weekday=row.schedule_weekday,
            monthday=row.schedule_monthday,
            tz=row.schedule_tz,
            next_refresh_at=row.next_refresh_at,
        )


class ScheduleApplyIn(BaseModel):
    """`POST /connection/{id}/schedule/apply`: "Apply to all"."""

    #: Also the copies with edits since their last good read.
    confirm_replace_edits: bool = False
    #: The browser's IANA zone, stored on every copy it is applied to.
    tz: str | None = None

    @model_validator(mode="after")
    def _zone(self) -> Self:
        _checked({"freq": "off", "tz": self.tz})
        return self


class ScheduleApplyResult(BaseModel):
    """What "Apply to all" did with each copy of the entry; the three counts
    do not overlap."""

    #: Copies that got the default.
    applied: int
    #: Copies the caller may not write.
    skipped: int
    #: Copies the caller may write, left out for their edits since their last
    #: good read (0 when the request confirms replacing them).
    with_edits: int


# --- the Keep updated tab and the refresh log (spec 12.7, 14) ----------------

#: The tab's banner kinds. A held copy's banner is named after its review
#: reason; `paused` after its status; `unreachable` after the status a run
#: that could not reach the service gives its connection.
BannerKind = Literal[
    "refreshing",
    "paused",
    "zero_rows",
    "column_removed",
    "geometry_changed",
    "unreachable",
]


class Banner(BaseModel):
    """The one banner the tab shows, the most urgent case first."""

    kind: BannerKind
    #: The rows it is about.
    layer_ids: list[UUID]
    #: The worst status of the connections those rows are drawn from
    #: (needs_sign_in, failed, unknown, ok): the web words a pause by it.
    connection_status: str
    #: The latest "Last reached" of those connections.
    reached_at: datetime | None = None


class KeptUpdatedRow(BaseModel):
    """One copy of the entry the caller can read."""

    layer_id: UUID
    name: str
    #: The service item it is copied from (a WFS feature type's name).
    source_item: str | None = None
    schedule: ScheduleOut
    last_refresh_at: datetime | None = None
    last_success_at: datetime | None = None
    #: updated, refreshing, paused or needs_review; a copy nothing ran on yet
    #: reads updated.
    refresh_status: str
    #: The stored review, `{reason, detail}`, as the refresh job wrote it.
    review: dict[str, Any] | None = None
    failure_count: int
    #: Features in the last good read, None before one is recorded.
    rows: int | None = None
    #: The live projects showing the layer that the caller can read.
    projects: list[str] = Field(default_factory=list)
    #: Whether the caller may change its schedule, refresh or review it.
    can_write: bool


class KeptUpdatedRead(BaseModel):
    """`GET /connection/{id}/kept-updated`: the Keep updated tab."""

    #: "Default for new layers": the entry's own, else its connector's.
    default_schedule: ScheduleDefault
    #: The connector's default, what clearing the entry's own gives back.
    connector_default: ScheduleDefault
    rows: list[KeptUpdatedRow]
    banner: Banner | None = None
    #: The tab's count: rows that are paused or need review.
    issue_count: int


class RefreshRunRead(BaseModel):
    """One run in the Last refreshes log."""

    layer_id: UUID
    layer_name: str
    #: running, ok, unchanged, held, failed, skipped or cancelled.
    outcome: str
    reason: str | None = None
    rows: int | None = None
    #: How long it took in whole seconds, None while it runs.
    seconds: int | None = None
    message: str | None = None


class RefreshBatch(BaseModel):
    """The runs one schedule tick, Refresh now or Retry started together."""

    batch_id: UUID
    started_at: datetime
    #: None while one of its runs is running.
    finished_at: datetime | None = None
    #: schedule, manual, retry, apply or import.
    trigger: str
    #: Whether the caller asked for it.
    started_by_me: bool
    #: Newest first; only runs of layers the caller can read.
    runs: list[RefreshRunRead]


# --- reviewing a held refresh (spec 12.5, 12.6) -------------------------------

#: What `POST /layer/{id}/review` can do. Turn into table (a geometry gone)
#: comes with table layers (2b).
ReviewAction = Literal[
    "keep_empty", "refresh_anyway", "turn_off", "import_as_new", "apply_replacements"
]
#: A column name as a replacement names it.
ColumnName = Annotated[str, StringConstraints(min_length=1, max_length=255)]


class ReviewIn(BaseModel):
    """`POST /layer/{id}/review`: the copy's review answered."""

    action: ReviewAction
    #: Apply only: each removed column the review names and what replaces it
    #: where it is used (None turns that use off, e.g. "Labels off").
    replacements: dict[ColumnName, ColumnName | None] | None = None

    @model_validator(mode="after")
    def _replacements_with_apply(self) -> Self:
        if self.action == "apply_replacements":
            if not self.replacements:
                raise ValueError("Apply needs at least one replacement")
        elif self.replacements is not None:
            raise ValueError("Replacements go with apply_replacements only")
        return self


class ReviewResult(BaseModel):
    """What a review action did; each action answers its own fields."""

    #: Keep it empty, Refresh anyway, Turn off: the copy's schedule after it.
    schedule: ScheduleOut | None = None
    #: Import as new layer: the import job.
    job_id: str | None = None
    #: Apply: the projects whose layer, style, filter or report changed.
    projects_changed: int | None = None
    #: Apply: every published project the caller can read whose published
    #: version still shows a replaced column, changed by Apply or not: each
    #: keeps the next refresh holding until it is published again.
    published_project_ids: list[UUID] | None = None


class ColumnPlaceRead(BaseModel):
    """A place that uses a column. A place in a project the caller cannot
    open has its kind and the label "In a project you cannot open" only."""

    #: style, labels, filter, popup, table, project_filter, widget, report or
    #: workflow.
    kind: str
    #: e.g. "Labels of Spielplätze in project Grünflächenplan".
    label: str
    project_id: UUID | None = None
    project_name: str | None = None
    workflow_id: UUID | None = None
    #: In the published version of the project.
    published: bool = False
    #: Whether Apply can point it at another column (labels, popup, style,
    #: filter of the live project); the others get a link only.
    replaceable: bool = False


class ColumnsInUseRead(BaseModel):
    """`GET /layer/{id}/columns-in-use`: the places using each column that
    something uses; columns nothing uses are left out."""

    columns: dict[str, list[ColumnPlaceRead]]
