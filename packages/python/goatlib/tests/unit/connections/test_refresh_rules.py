"""The Keep updated vocabulary and its pure rules: how a failure is
classified, what a finished run does to its layer and its connection."""

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import get_args

import pytest
from goatlib.connections.copy import CopyCapped, CopyTooLarge
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.fetch import UpstreamError
from goatlib.connections.model import ServiceRefused
from goatlib.connections.refresh import (
    MESSAGE_MAX_CHARS,
    MESSAGES,
    NOT_COUNTED,
    PAUSE_AFTER,
    RUNS_KEPT,
    STALE_AFTER,
    STOPS_SCHEDULE,
    LayerState,
    RefreshOutcome,
    RefreshReason,
    RefreshStatus,
    RefreshTrigger,
    ReviewReason,
    RunResult,
    classify_failure,
    connection_after_run,
    counts_toward_pause,
    layer_after_run,
)

pytestmark = pytest.mark.unit

NOW = datetime(2027, 3, 1, 1, 30, tzinfo=timezone.utc)
SLOT = NOW + timedelta(days=1)
FOLLOWING = NOW + timedelta(hours=23)


def state(**kwargs: object) -> LayerState:
    base: dict[str, object] = {
        "failure_count": 0,
        "next_refresh_at": SLOT,
        "review": None,
    }
    base.update(kwargs)
    return LayerState(**base)  # type: ignore[arg-type]


def after(
    result: RunResult, layer: LayerState | None = None, trigger: str = "schedule"
) -> dict[str, object]:
    return layer_after_run(
        layer or state(), result, trigger=trigger, now=NOW, following=FOLLOWING
    )


# The vocabulary (plan Global Constraints, spec 7.4)


def test_vocabulary_is_the_plans() -> None:
    assert set(get_args(RefreshOutcome)) == {
        "running",
        "ok",
        "unchanged",
        "held",
        "failed",
        "skipped",
        "cancelled",
    }
    assert set(get_args(RefreshReason)) == {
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
    }
    assert set(get_args(RefreshTrigger)) == {
        "schedule",
        "manual",
        "retry",
        "apply",
        "import",
    }
    assert set(get_args(RefreshStatus)) == {
        "updated",
        "refreshing",
        "paused",
        "needs_review",
    }
    assert set(get_args(ReviewReason)) == {
        "zero_rows",
        "column_removed",
        "geometry_changed",
        "storage",
        "owner_missing",
    }
    assert PAUSE_AFTER == 3
    assert NOT_COUNTED == {
        "credits",
        "storage",
        "owner_missing",
        "queue_wait",
        "source_trashed",
    }
    assert STOPS_SCHEDULE == {"geometry_changed", "column_removed", "owner_missing"}
    assert STALE_AFTER == timedelta(minutes=45)
    assert RUNS_KEPT == timedelta(days=90)
    assert MESSAGE_MAX_CHARS == 500


def test_messages_are_the_spec_copy() -> None:
    assert MESSAGES == {
        "credits": (
            "Not refreshed: the organization has no credits left. The layer keeps "
            "its copy and refreshes on schedule once credits are available."
        ),
        "storage": (
            "Held: this refresh would take the organization over its storage "
            "limit. The layer keeps its copy. Free up storage, then Retry."
        ),
        "owner_missing": (
            "The layer's owner can no longer update it. Transfer the layer to "
            "someone who can, then Retry."
        ),
        "queue_wait": (
            "Not refreshed: the job waited too long to start. The layer "
            "refreshes at its next slot."
        ),
        "upstream_error": "Could not start the refresh",
        "source_trashed": "Not refreshed: the connection is in the trash or deleted.",
    }


def test_run_result_defaults() -> None:
    result = RunResult(outcome="ok")
    assert (result.reason, result.message, result.capped) == (None, None, False)
    with pytest.raises(AttributeError):
        result.outcome = "failed"  # type: ignore[misc]


# classify_failure


def test_classify_sign_in() -> None:
    assert (
        classify_failure(ServiceRefused("refused_sign_in"), []).reason
        == "sign_in_refused"
    )


def test_classify_redacts() -> None:
    result = classify_failure(
        ValueError("GET https://a.example.org/?key=s3cr3t failed"), ["s3cr3t"]
    )
    assert "s3cr3t" not in (result.message or "")
    assert (result.outcome, result.reason) == ("failed", "upstream_error")


def test_classify_cap() -> None:
    result = classify_failure(CopyCapped("Stopped after 500,000 features"), [])
    assert (result.reason, result.capped) == ("capped", True)
    assert result.message == "Stopped after 500,000 features"


def test_classify_too_large() -> None:
    assert classify_failure(DocumentRefused("too_large"), []).reason == "too_large"
    assert classify_failure(CopyTooLarge("over the limit"), []).reason == "too_large"
    # Other document refusals are no size refusal.
    assert classify_failure(DocumentRefused("entity"), []).reason == "upstream_error"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            UpstreamError(504, "timeout", "did not answer in time", network=True),
            "timeout",
        ),
        (
            UpstreamError(502, "upstream_error", "could not be reached", network=True),
            "unreachable",
        ),
        (
            UpstreamError(502, "refused", "The address was refused", network=True),
            "unreachable",
        ),
        (
            UpstreamError(502, "upstream_error", "error", upstream_status=401),
            "sign_in_refused",
        ),
        (
            UpstreamError(502, "upstream_error", "error", upstream_status=403),
            "sign_in_refused",
        ),
        (
            UpstreamError(502, "upstream_error", "error", upstream_status=500),
            "upstream_error",
        ),
        (UpstreamError(503, "refused", "Too many upstream requests"), "upstream_error"),
        (ServiceRefused("unreachable"), "unreachable"),
        (ServiceRefused("refused_address"), "unreachable"),
        (ServiceRefused("unrecognised"), "upstream_error"),
        (RuntimeError("boom"), "upstream_error"),
    ],
)
def test_classify_upstream(error: BaseException, reason: str) -> None:
    result = classify_failure(error, [])
    assert (result.outcome, result.reason) == ("failed", reason)
    assert result.capped is False


def test_classify_message_is_cut_and_never_empty() -> None:
    long = classify_failure(ValueError("x" * 2_000), [])
    assert long.message == "x" * MESSAGE_MAX_CHARS
    # A refusal's text is its reason code; its detail reads better.
    detailed = classify_failure(
        ServiceRefused("refused_sign_in", detail="Bad token s3cr3t"), ["s3cr3t"]
    )
    assert detailed.message == "Bad token ***"
    assert classify_failure(ServiceRefused("unrecognised"), []).message
    assert classify_failure(RuntimeError(), []).message == "RuntimeError"


def test_refresh_imports_without_the_adapters() -> None:
    """core imports the vocabulary on its slim image: no httpx, defusedxml or
    adapter module at import."""
    code = (
        "import sys\n"
        "import goatlib.connections.refresh\n"
        "loaded = [m for m in ('httpx', 'defusedxml', 'goatlib.connections.fetch',"
        " 'goatlib.connections.documents', 'goatlib.connections.copy') if m in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# What a finished run does to its layer


def test_counts_toward_pause() -> None:
    assert counts_toward_pause("failed", "unreachable")
    assert counts_toward_pause("skipped", "connection_failing")
    for reason in NOT_COUNTED:
        assert not counts_toward_pause("skipped", reason)
        assert not counts_toward_pause("failed", reason)
    assert not counts_toward_pause("cancelled", None)
    assert not counts_toward_pause("held", "zero_rows")
    assert not counts_toward_pause("ok", None)
    # A skip without a reason (a broken schedule) never counts.
    assert not counts_toward_pause("skipped", None)
    assert counts_toward_pause("failed", None)


def test_ok_clears_and_keeps_the_claimed_slot() -> None:
    update = after(
        RunResult(outcome="ok", source_version="3:42"),
        state(failure_count=2, review={"reason": "zero_rows"}),
    )
    assert update == {
        "refresh_status": "updated",
        "failure_count": 0,
        "next_refresh_at": SLOT,
        "review": None,
        "waive_check": None,
        "last_refresh_at": NOW,
        "last_success_at": NOW,
        "source_version": "3:42",
    }


def test_unchanged_keeps_the_source_version() -> None:
    update = after(RunResult(outcome="unchanged"))
    assert update["refresh_status"] == "updated"
    assert "source_version" not in update
    assert update["last_success_at"] == NOW


def test_ok_on_a_paused_layer_resumes_at_its_next_slot() -> None:
    update = after(
        RunResult(outcome="ok", source_version="v"),
        state(failure_count=3, next_refresh_at=None),
        trigger="retry",
    )
    assert update["next_refresh_at"] == FOLLOWING
    assert update["failure_count"] == 0


def test_held_zero_rows_keeps_the_schedule() -> None:
    update = after(RunResult(outcome="held", reason="zero_rows"))
    assert update == {
        "refresh_status": "needs_review",
        "failure_count": 0,
        "next_refresh_at": SLOT,
        "review": {"reason": "zero_rows", "detail": None},
        "last_refresh_at": NOW,
    }


def test_a_stopping_hold_clears_a_passed_slot_too() -> None:
    update = after(
        RunResult(outcome="held", reason="geometry_changed"),
        state(next_refresh_at=NOW - timedelta(minutes=1)),
    )
    assert update["next_refresh_at"] is None


@pytest.mark.parametrize("reason", sorted(STOPS_SCHEDULE))
def test_held_stops_the_schedule(reason: str) -> None:
    update = after(
        RunResult(outcome="held", reason=reason, review_detail={"columns": ["a"]})  # type: ignore[arg-type]
    )
    assert update["next_refresh_at"] is None
    assert update["review"] == {"reason": reason, "detail": {"columns": ["a"]}}
    assert update["failure_count"] == 0


def test_failures_pause_at_three() -> None:
    first = after(RunResult(outcome="failed", reason="unreachable"))
    assert (first["failure_count"], first["refresh_status"]) == (1, "updated")
    assert first["next_refresh_at"] == SLOT
    third = after(
        RunResult(outcome="failed", reason="unreachable"), state(failure_count=2)
    )
    assert third["failure_count"] == PAUSE_AFTER
    assert (third["refresh_status"], third["next_refresh_at"]) == ("paused", None)


def test_a_failing_retry_on_a_paused_layer_counts_no_further() -> None:
    update = after(
        RunResult(outcome="failed", reason="unreachable"),
        state(failure_count=3, next_refresh_at=None),
        trigger="retry",
    )
    assert update["failure_count"] == 3
    assert (update["refresh_status"], update["next_refresh_at"]) == ("paused", None)


def test_a_failure_keeps_a_pending_review() -> None:
    update = after(
        RunResult(outcome="failed", reason="timeout"),
        state(review={"reason": "zero_rows", "detail": None}),
    )
    assert update["refresh_status"] == "needs_review"
    assert "review" not in update


@pytest.mark.parametrize("reason", sorted(NOT_COUNTED))
def test_not_counted_reasons(reason: str) -> None:
    outcome = "held" if reason in ("storage", "owner_missing") else "skipped"
    update = after(RunResult(outcome=outcome, reason=reason), state(failure_count=2))  # type: ignore[arg-type]
    assert update["failure_count"] == 2


def test_an_off_copy_is_never_paused() -> None:
    """A manual run of an Off copy may fail any number of times: there is no
    schedule to pause, so its status stays Updated and its slot None."""
    update = after(
        RunResult(outcome="failed", reason="timeout"),
        state(failure_count=2, next_refresh_at=None, scheduled=False),
        trigger="manual",
    )
    assert update["failure_count"] == 3
    assert (update["refresh_status"], update["next_refresh_at"]) == ("updated", None)
    again = after(
        RunResult(outcome="failed", reason="timeout"),
        state(failure_count=5, next_refresh_at=None, scheduled=False),
        trigger="retry",
    )
    assert (again["refresh_status"], again["failure_count"]) == ("updated", 6)


@pytest.mark.parametrize("passed", [timedelta(0), timedelta(minutes=5)])
@pytest.mark.parametrize(
    "result",
    [
        RunResult(outcome="ok", source_version="v"),
        RunResult(outcome="unchanged"),
        RunResult(outcome="failed", reason="timeout"),
        RunResult(outcome="skipped", reason="credits"),
        RunResult(outcome="cancelled"),
        RunResult(outcome="held", reason="zero_rows"),
        RunResult(outcome="held", reason="storage"),
    ],
)
def test_a_slot_that_passed_during_the_run_moves_on(
    result: RunResult, passed: timedelta
) -> None:
    """A manual run that ends at or after the copy's slot leaves the next
    slot, so the copy is not claimed again at once (and a failure is not
    counted twice within a minute)."""
    update = after(result, state(next_refresh_at=NOW - passed))
    assert update["next_refresh_at"] == FOLLOWING


def test_cancelled_counts_nothing_and_restores_the_status() -> None:
    assert after(RunResult(outcome="cancelled"), state(failure_count=2)) == {
        "refresh_status": "updated",
        "failure_count": 2,
        "next_refresh_at": SLOT,
        "last_refresh_at": NOW,
    }
    paused = after(
        RunResult(outcome="skipped", reason="credits"),
        state(failure_count=3, next_refresh_at=None),
        trigger="retry",
    )
    assert (paused["refresh_status"], paused["next_refresh_at"]) == ("paused", None)


def test_a_running_result_is_refused() -> None:
    with pytest.raises(ValueError, match="running"):
        after(RunResult(outcome="running"))


# What a finished run does to its connection


def test_connection_after_ok() -> None:
    assert connection_after_run(RunResult(outcome="unchanged")) == ("ok", None)
    assert connection_after_run(RunResult(outcome="ok")) == ("ok", None)


def test_connection_after_failures() -> None:
    unreachable = RunResult(outcome="failed", reason="unreachable", message="gone")
    assert connection_after_run(unreachable) == ("failed", "gone")
    refused = RunResult(outcome="failed", reason="sign_in_refused", message="401")
    assert connection_after_run(refused) == ("needs_sign_in", "401")
    for result in (
        RunResult(outcome="failed", reason="timeout"),
        RunResult(outcome="held", reason="owner_missing"),
        RunResult(outcome="skipped", reason="credits"),
        RunResult(outcome="cancelled"),
    ):
        assert connection_after_run(result) is None


@pytest.mark.parametrize(
    "reason", ["zero_rows", "column_removed", "geometry_changed", "storage"]
)
def test_a_hold_after_the_read_reached_the_service(reason: str) -> None:
    """R-T22-2: these holds are decided on a read that succeeded, so the
    service was reached and a failed status from an earlier run clears."""
    held = RunResult(outcome="held", reason=reason, message="Held")  # type: ignore[arg-type]
    assert connection_after_run(held) == ("ok", None)


def test_a_hold_before_the_read_says_nothing_of_the_service() -> None:
    """owner_missing is decided before any read: the connection's status
    stays whatever it was."""
    assert (
        connection_after_run(RunResult(outcome="held", reason="owner_missing")) is None
    )
