"""Keep updated runs: their vocabulary and the rules a finished run applies.

The names here are the run log's and the copy's stored values (connectors
phase 2 spec 7.4, 12.3 to 12.7). ``refresh_store`` writes them; processes
(dispatcher, refresh routes) and the refresh job apply the same rules through
it, and core reads them. Standard library only at import: core imports this
module on its slim image, so ``classify_failure`` imports the adapter errors
it tells apart inside the function.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

RefreshOutcome = Literal[
    "running", "ok", "unchanged", "held", "failed", "skipped", "cancelled"
]
RefreshReason = Literal[
    "unreachable",
    "sign_in_refused",
    "timeout",
    "too_large",
    "capped",
    "zero_rows",
    "column_removed",
    "geometry_changed",
    "kind_change",
    "upstream_error",
    "interrupted",
    "connection_failing",
    "source_trashed",
    "queue_wait",
    "credits",
    "storage",
    "owner_missing",
]
RefreshTrigger = Literal["schedule", "manual", "retry", "apply", "import"]
RefreshStatus = Literal["updated", "refreshing", "paused", "needs_review"]
ReviewReason = Literal[
    "zero_rows", "column_removed", "geometry_changed", "storage", "owner_missing"
]

#: Consecutive counted failed or skipped runs after which a copy is paused.
PAUSE_AFTER = 3
#: Reasons that never count toward the pause (nor does outcome cancelled):
#: the source did nothing wrong.
NOT_COUNTED: frozenset[RefreshReason] = frozenset(
    {"credits", "storage", "owner_missing", "queue_wait", "source_trashed"}
)
#: Holds that stop the schedule until a person decides ("Stopped", "After
#: review"); the other holds keep it.
STOPS_SCHEDULE: frozenset[ReviewReason] = frozenset(
    {"geometry_changed", "column_removed", "owner_missing"}
)
#: Holds decided on a read that succeeded (spec 12.5 steps 3 to 6): the
#: service was reached. owner_missing is decided before any read.
HELD_AFTER_READ: frozenset[ReviewReason] = frozenset(
    {"zero_rows", "column_removed", "geometry_changed", "storage"}
)
#: A run running longer is checked against the job it started.
STALE_AFTER = timedelta(minutes=45)
#: Finished runs older than this are deleted once a day.
RUNS_KEPT = timedelta(days=90)
#: ``connection_refresh_run.message``'s CHECK.
MESSAGE_MAX_CHARS = 500

#: The run messages of the reasons the engine itself writes (spec copy).
MESSAGES: dict[RefreshReason, str] = {
    "credits": (
        "Not refreshed: the organization has no credits left. The layer keeps "
        "its copy and refreshes on schedule once credits are available."
    ),
    "storage": (
        "Held: this refresh would take the organization over its storage limit. "
        "The layer keeps its copy. Free up storage, then Retry."
    ),
    "owner_missing": (
        "The layer's owner can no longer update it. Transfer the layer to "
        "someone who can, then Retry."
    ),
    "queue_wait": (
        "Not refreshed: the job waited too long to start. The layer refreshes "
        "at its next slot."
    ),
    # A job that could not be submitted.
    "upstream_error": "Could not start the refresh",
    "source_trashed": "Not refreshed: the connection is in the trash or deleted.",
}

#: The status a connection gets from a run's reason; ok and unchanged set
#: ``ok`` (spec 12.5, last paragraph). Every other reason leaves it.
_CONNECTION_STATUS: dict[str, str] = {
    "unreachable": "failed",
    "sign_in_refused": "needs_sign_in",
}
#: The sentence of a refusal whose own text is only its reason code.
_REFUSAL_SENTENCES: dict[str, str] = {
    "refused_sign_in": "The service refuses the saved sign-in",
    "unreachable": "The service could not be reached",
    "refused_address": "The address was refused",
}


@dataclass(frozen=True)
class RunResult:
    """How a run ended, as ``finish_run`` writes it."""

    outcome: RefreshOutcome
    reason: RefreshReason | None = None
    message: str | None = None
    rows: int | None = None
    bytes: int | None = None
    pages: int | None = None
    capped: bool = False
    source_version: str | None = None
    review_detail: dict | None = None


@dataclass(frozen=True)
class LayerState:
    """What ``layer_after_run`` reads of a copy's row before the run ends."""

    failure_count: int
    next_refresh_at: datetime | None
    review: dict | None
    #: The copy has a schedule (not Off): only then can it be paused.
    scheduled: bool = True


def _message(text: str, secrets: Sequence[str]) -> str:
    from goatlib.utils.credentials import redact_secrets

    return redact_secrets(text, secrets)[:MESSAGE_MAX_CHARS]


def classify_failure(error: BaseException, secrets: Sequence[str]) -> RunResult:
    """The failed run an exception of the read means.

    A refused sign-in (``ServiceRefused("refused_sign_in")``, or an answer of
    401 or 403) is ``sign_in_refused``; a timeout ``timeout``; a network
    failure, a refused address or a service that is not reached
    ``unreachable``; a document or copy over its size ``too_large``; a copy
    the service caps (``CopyCapped``) ``capped``; anything else
    ``upstream_error``. The message is the error's text (a refusal's detail
    when it has one) with ``secrets`` redacted, cut to ``MESSAGE_MAX_CHARS``.
    """
    from goatlib.connections.copy import CopyCapped, CopyTooLarge
    from goatlib.connections.documents import DocumentRefused
    from goatlib.connections.fetch import UpstreamError
    from goatlib.connections.model import ServiceRefused

    text = str(error)
    reason: RefreshReason = "upstream_error"
    if isinstance(error, ServiceRefused):
        text = error.detail or _REFUSAL_SENTENCES.get(
            error.reason, f"The service cannot be read ({error.reason})"
        )
        if error.reason == "refused_sign_in":
            reason = "sign_in_refused"
        elif error.reason in ("unreachable", "refused_address"):
            reason = "unreachable"
    elif isinstance(error, UpstreamError):
        if error.outcome == "timeout":
            reason = "timeout"
        elif error.upstream_status in (401, 403):
            reason = "sign_in_refused"
        elif error.network:
            reason = "unreachable"
    elif isinstance(error, DocumentRefused):
        if error.reason == "too_large":
            reason = "too_large"
    elif isinstance(error, CopyTooLarge):
        reason = "too_large"
    elif isinstance(error, CopyCapped):
        return RunResult(
            outcome="failed",
            reason="capped",
            message=_message(text or type(error).__name__, secrets),
            capped=True,
        )
    return RunResult(
        outcome="failed",
        reason=reason,
        message=_message(text or type(error).__name__, secrets),
    )


def counts_toward_pause(outcome: RefreshOutcome, reason: RefreshReason | None) -> bool:
    """A failed or skipped run counts toward the pause unless its reason is
    one of ``NOT_COUNTED``; a skip without a reason never counts, nor does
    any other outcome."""
    if outcome == "skipped" and reason is None:
        return False
    return outcome in ("failed", "skipped") and reason not in NOT_COUNTED


def layer_after_run(
    state: LayerState,
    result: RunResult,
    *,
    trigger: RefreshTrigger | str,
    now: datetime,
    following: datetime | None,
) -> dict[str, Any]:
    """The ``connection_layer`` columns a finished run sets (spec 12.5, 12.7).

    ``following`` is the copy's next slot after ``now`` (None while Off): a
    copy without a slot (paused, or stopped by a review) resumes there after
    an ok or unchanged run; a copy with one keeps the slot its claim set,
    unless that slot is at or before ``now`` (a manual run that ended after
    it): then ``following``, on every path that keeps a slot, so the copy
    does not run again at once and a failure is not counted twice within a
    minute.

    - ok and unchanged: Updated, ``failure_count`` 0, review and waived check
      cleared, ``last_success_at``; ok also stores ``source_version``.
    - held: Needs review with ``{"reason", "detail"}``; a ``STOPS_SCHEDULE``
      reason clears the slot.
    - failed and skipped runs that count (``counts_toward_pause``) add one,
      except a ``retry`` of a paused copy; at ``PAUSE_AFTER`` a scheduled
      copy is paused and its slot cleared (an Off copy has nothing to pause).
    - Otherwise nothing is counted. The status the run's start replaced with
      ``refreshing`` comes back: paused while a scheduled copy's
      ``failure_count`` is at the pause, else Needs review while a review is
      pending, else Updated.
    """
    if result.outcome == "running":
        raise ValueError("A run that is still running has not finished")
    update: dict[str, Any] = {"last_refresh_at": now}
    kept = state.next_refresh_at
    if kept is not None and kept <= now:
        kept = following
    if result.outcome in ("ok", "unchanged"):
        update.update(
            refresh_status="updated",
            failure_count=0,
            next_refresh_at=kept if kept is not None else following,
            review=None,
            waive_check=None,
            last_success_at=now,
        )
        if result.outcome == "ok":
            update["source_version"] = result.source_version
        return update
    if result.outcome == "held":
        stops = result.reason in STOPS_SCHEDULE
        update.update(
            refresh_status="needs_review",
            failure_count=state.failure_count,
            next_refresh_at=None if stops else kept,
            review={"reason": result.reason, "detail": result.review_detail},
        )
        return update
    paused_before = state.scheduled and state.failure_count >= PAUSE_AFTER
    count = state.failure_count
    if counts_toward_pause(result.outcome, result.reason) and not (
        trigger == "retry" and paused_before
    ):
        count += 1
    if state.scheduled and count >= PAUSE_AFTER:
        status, next_at = "paused", None
    else:
        status = "needs_review" if state.review is not None else "updated"
        next_at = kept
    update.update(refresh_status=status, failure_count=count, next_refresh_at=next_at)
    return update


def connection_after_run(result: RunResult) -> tuple[str, str | None] | None:
    """The connection's ``(status, status_detail)`` after a run, or None when
    the run says nothing about the connection: ok, unchanged and a hold
    decided on the read (``HELD_AFTER_READ``) reached it, ``unreachable`` and
    ``sign_in_refused`` report it failing with the run's message."""
    if result.outcome in ("ok", "unchanged"):
        return "ok", None
    if result.outcome == "held" and result.reason in HELD_AFTER_READ:
        return "ok", None
    status = _CONNECTION_STATUS.get(result.reason or "")
    if status is None:
        return None
    return status, result.message
