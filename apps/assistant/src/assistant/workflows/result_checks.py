"""A plausibility check of a finished run's saved layers, for the model.

After a run the model reads the saved layers and reports numbers. What it
reports is only as good as the run: an empty result, a field without values,
a share above 100 % or every row at the same value means a filter, a limit or
a join did something else than intended, or that a ranking says nothing. The
check reads what is cheap to know (rows per step and per saved layer, and the
range and missing values of the numeric fields the run added) and names what
looks wrong, so the answer says it instead of presenting the numbers as fact.
Pure: the caller reads the ranges.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from goatlib.style.house_check import looks_like_count
from pydantic import BaseModel

#: Parts of a field name that say it holds a share in percent.
PERCENT_PARTS = ("pct", "percent", "prozent", "anteil", "share", "quote")
#: More missing values than this share of the rows is worth saying.
MOSTLY_MISSING = 0.5
#: At most this many findings go back to the model.
MAX_CHECKS = 6


@dataclass(frozen=True)
class FieldRange:
    """What one numeric field of a saved layer holds."""

    rows: int
    missing: int
    low: float | None
    high: float | None


class RunCheck(BaseModel):
    code: str
    layer: str | None = None
    field: str | None = None
    message: str


def _percent(field: str) -> bool:
    name = field.lower()
    return any(part in name for part in PERCENT_PARTS)


def check_run(
    steps: Sequence[tuple[str, int | None, str]],
    saved: Sequence[tuple[str, int | None]],
    ranges: Mapping[str, Mapping[str, FieldRange]],
) -> list[RunCheck]:
    """The findings for a succeeded run: ``steps`` as (name, rows, status),
    ``saved`` as (layer name, rows), ``ranges`` per saved layer name and
    field."""
    found: list[RunCheck] = []
    for name, rows in saved:
        if rows == 0:
            found.append(
                RunCheck(
                    code="empty_result",
                    layer=name,
                    message=(
                        f"{name!r} is empty: the run found nothing. Say so, and say "
                        "which filter, area or limit most likely caused it, before "
                        "any other number."
                    ),
                )
            )
    saved_names = {name for name, _ in saved}
    for name, rows, status in steps:
        if status == "done" and rows == 0 and name not in saved_names:
            found.append(
                RunCheck(
                    code="empty_step",
                    layer=name,
                    message=(
                        f"The step {name!r} returned no rows, so every step after it "
                        "worked on nothing. Name it and what it was given."
                    ),
                )
            )
    for layer, fields in ranges.items():
        for field, r in fields.items():
            if r.rows <= 0:
                continue
            if r.missing >= r.rows:
                found.append(
                    RunCheck(
                        code="no_values",
                        layer=layer,
                        field=field,
                        message=(
                            f"{field!r} in {layer!r} has no value in any of its "
                            f"{r.rows} rows: a join or a setting did not match. Do "
                            "not report it as zero."
                        ),
                    )
                )
                continue
            if r.missing / r.rows > MOSTLY_MISSING:
                found.append(
                    RunCheck(
                        code="mostly_missing",
                        layer=layer,
                        field=field,
                        message=(
                            f"{field!r} in {layer!r} is empty in {r.missing} of "
                            f"{r.rows} rows. Say how many rows have a value."
                        ),
                    )
                )
            if r.low is None or r.high is None:
                continue
            if _percent(field) and (r.high > 100.0001 or r.low < 0):
                found.append(
                    RunCheck(
                        code="share_out_of_range",
                        layer=layer,
                        field=field,
                        message=(
                            f"{field!r} in {layer!r} runs from {r.low:g} to {r.high:g}: "
                            "a share outside 0 to 100 % means the part and the whole "
                            "were counted differently (assigned to areas in two ways, "
                            "or pieces counted twice). Do not report these shares."
                        ),
                    )
                )
            elif looks_like_count(field) and r.low < 0:
                found.append(
                    RunCheck(
                        code="negative_count",
                        layer=layer,
                        field=field,
                        message=(
                            f"{field!r} in {layer!r} holds negative values down to "
                            f"{r.low:g}, which a count cannot. Say so."
                        ),
                    )
                )
            if r.rows > 1 and r.low == r.high:
                found.append(
                    RunCheck(
                        code="one_value",
                        layer=layer,
                        field=field,
                        message=(
                            f"Every row of {layer!r} has {field!r} = {r.low:g}. A "
                            "ranking or a map by it says nothing: say that all are "
                            "equal, and check whether a limit capped them."
                        ),
                    )
                )
    return found[:MAX_CHECKS]
