"""The checks a refresh makes before it replaces a copy (spec 12.5).

``validate_refresh`` decides from what the read returned and what the copy
holds; ``content_fingerprint`` is what Unchanged compares.
"""

from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pytest
from goatlib.connections.columns_in_use import ColumnPlace
from goatlib.connections.refresh_job import (
    CopyState,
    Validation,
    content_fingerprint,
    ok_message,
    validate_refresh,
)

place = ColumnPlace(
    kind="labels",
    project_id=uuid4(),
    project_name="Grünflächenplan",
    workflow_id=None,
    label="Labels of Spielplätze in project Grünflächenplan",
)


def base(**changes: Any) -> dict[str, Any]:
    """A read of ten points with the copy's columns, nothing in use, no
    storage limit."""
    args: dict[str, Any] = {
        "rows": 10,
        "new_geometry": "point",
        "old_geometry": "point",
        "old_type": "feature",
        "new_columns": {"name": "VARCHAR"},
        "old_columns": {"name": "VARCHAR"},
        "used": {},
        "fingerprint": "10:43",
        "source_version": "10:42",
        "waive": None,
        "new_bytes": 2**20,
        "old_bytes": 2**20,
        "storage_used_mb": None,
        "storage_total_mb": None,
    }
    args.update(changes)
    return args


def test_replace() -> None:
    assert validate_refresh(**base()) == Validation(
        result=None, dropped_columns=[], type_changes=[]
    )


def test_unchanged() -> None:
    result = validate_refresh(
        **base(fingerprint="10:42", source_version="10:42")
    ).result
    assert result is not None
    assert result.outcome == "unchanged"
    assert result.rows == 10


def test_unchanged_comes_before_the_other_checks() -> None:
    v = validate_refresh(
        **base(rows=0, fingerprint="0:0", source_version="0:0", new_geometry=None)
    )
    assert v.result is not None and v.result.outcome == "unchanged"


def test_no_source_version_is_never_unchanged() -> None:
    assert validate_refresh(**base(source_version=None)).result is None


def test_zero_rows_held() -> None:
    r = validate_refresh(**base(rows=0)).result
    assert r is not None
    assert (r.outcome, r.reason) == ("held", "zero_rows")
    assert r.rows == 0


def test_keep_empty_waives() -> None:
    """An empty read has no geometry type to sample: the waived check
    replaces the copy instead of holding it for its geometry."""
    assert (
        validate_refresh(**base(rows=0, new_geometry=None, waive="zero_rows")).result
        is None
    )


def test_keep_empty_does_not_waive_a_removed_column() -> None:
    r = validate_refresh(
        **base(
            old_columns={"name": "VARCHAR", "betreiber": "VARCHAR"},
            used={"betreiber": [place]},
            waive="zero_rows",
        )
    ).result
    assert r is not None and r.reason == "column_removed"


def test_geometry_change() -> None:
    r = validate_refresh(**base(old_geometry="point", new_geometry="polygon")).result
    assert r is not None
    assert (r.outcome, r.reason) == ("held", "geometry_changed")


def test_multi_same_family() -> None:
    assert (
        validate_refresh(**base(old_geometry="point", new_geometry="multipoint")).result
        is None
    )
    assert (
        validate_refresh(
            **base(old_geometry="line", new_geometry="MULTILINESTRING")
        ).result
        is None
    )
    assert (
        validate_refresh(**base(old_geometry="polygon", new_geometry="POLYGON")).result
        is None
    )


def test_unknown_old_geometry_accepts_the_read() -> None:
    """A feature layer without a stored geometry type has nothing to
    compare against."""
    assert (
        validate_refresh(**base(old_geometry=None, new_geometry="polygon")).result
        is None
    )


def test_geometry_gone() -> None:
    r = validate_refresh(**base(new_geometry=None)).result
    assert r is not None and r.reason == "geometry_changed"


def test_geometry_on_a_table() -> None:
    r = validate_refresh(**base(old_type="table", old_geometry=None)).result
    assert r is not None and r.reason == "geometry_changed"


def test_a_table_stays_a_table() -> None:
    assert (
        validate_refresh(
            **base(old_type="table", old_geometry=None, new_geometry=None)
        ).result
        is None
    )


def test_used_column_removed() -> None:
    r = validate_refresh(
        **base(
            old_columns={"name": "VARCHAR", "betreiber": "VARCHAR"},
            new_columns={"name": "VARCHAR"},
            used={"betreiber": [place]},
        )
    ).result
    assert r is not None
    assert (r.outcome, r.reason) == ("held", "column_removed")
    assert r.review_detail == {"columns": ["betreiber"]}
    assert "betreiber" in (r.message or "")


def test_used_column_names_only_removed_columns() -> None:
    """A column in use that is still there is no reason to hold."""
    r = validate_refresh(
        **base(
            old_columns={"name": "VARCHAR", "b": "VARCHAR", "a": "VARCHAR"},
            new_columns={"name": "VARCHAR"},
            used={"name": [place], "b": [place], "a": [place]},
        )
    ).result
    assert r is not None and r.review_detail == {"columns": ["a", "b"]}


def test_unused_column_dropped() -> None:
    v = validate_refresh(
        **base(
            old_columns={"a": "VARCHAR", "b": "VARCHAR"},
            new_columns={"a": "VARCHAR"},
            used={},
        )
    )
    assert v.result is None and v.dropped_columns == ["b"]


def test_refresh_anyway() -> None:
    v = validate_refresh(
        **base(
            old_columns={"name": "VARCHAR", "betreiber": "VARCHAR"},
            new_columns={"name": "VARCHAR"},
            used={"betreiber": [place]},
            waive="column_removed",
        )
    )
    assert v.result is None
    assert v.dropped_columns == ["betreiber"]


def test_type_changes_and_added_columns_are_accepted() -> None:
    v = validate_refresh(
        **base(
            old_columns={"name": "VARCHAR", "n": "INTEGER"},
            new_columns={"name": "VARCHAR", "n": "DOUBLE", "added": "VARCHAR"},
        )
    )
    assert v.result is None
    assert v.type_changes == [("n", "INTEGER", "DOUBLE")]
    assert v.dropped_columns == []


def test_storage_held() -> None:
    r = validate_refresh(
        **base(
            new_bytes=300 * 2**20,
            old_bytes=100 * 2**20,
            storage_used_mb=900,
            storage_total_mb=1000,
        )
    ).result
    assert r is not None
    assert (r.outcome, r.reason) == ("held", "storage")


def test_storage_within_the_limit() -> None:
    assert (
        validate_refresh(
            **base(
                new_bytes=200 * 2**20,
                old_bytes=100 * 2**20,
                storage_used_mb=900,
                storage_total_mb=1000,
            )
        ).result
        is None
    )


def test_storage_without_a_limit() -> None:
    assert (
        validate_refresh(
            **base(
                new_bytes=10**12,
                old_bytes=0,
                storage_used_mb=900,
                storage_total_mb=None,
            )
        ).result
        is None
    )


def test_a_smaller_copy_is_never_held_for_storage() -> None:
    """An organization already over its limit may still shrink a copy."""
    assert (
        validate_refresh(
            **base(
                new_bytes=50 * 2**20,
                old_bytes=100 * 2**20,
                storage_used_mb=1200,
                storage_total_mb=1000,
            )
        ).result
        is None
    )


def test_ok_message() -> None:
    plain = Validation(result=None, dropped_columns=[], type_changes=[])
    assert ok_message("Spielplätze", 1234, 2.4, plain) == (
        "Refreshed Spielplätze: 1,234 rows in 2 s."
    )
    named = Validation(
        result=None,
        dropped_columns=["b", "c"],
        type_changes=[("n", "INTEGER", "DOUBLE")],
    )
    assert ok_message("Spielplätze", 3, 0.0, named) == (
        "Refreshed Spielplätze: 3 rows in 0 s. Columns no longer in the source: b, c."
        " Changed types: n (INTEGER to DOUBLE)."
    )


def _write(con: duckdb.DuckDBPyConnection, path: Path, values: str) -> Path:
    con.execute(
        f"COPY (SELECT * FROM (VALUES {values}) v(id, name, x)) TO '{path}' (FORMAT parquet)"
    )
    return path


def test_fingerprint_order_independent(tmp_path: Path) -> None:
    con = duckdb.connect()
    a = _write(
        con, tmp_path / "a.parquet", "(1, 'a', 1.5), (2, 'b', 2.5), (3, 'c', NULL)"
    )
    shuffled = _write(
        con, tmp_path / "b.parquet", "(3, 'c', NULL), (1, 'a', 1.5), (2, 'b', 2.5)"
    )
    changed = _write(
        con, tmp_path / "c.parquet", "(1, 'a', 1.5), (2, 'B', 2.5), (3, 'c', NULL)"
    )
    fingerprint = content_fingerprint(con, a)
    assert fingerprint.startswith("3:")
    assert content_fingerprint(con, shuffled) == fingerprint
    assert content_fingerprint(con, changed) != fingerprint


def test_fingerprint_counts_duplicates(tmp_path: Path) -> None:
    con = duckdb.connect()
    once = _write(con, tmp_path / "a.parquet", "(1, 'a', 1.5), (2, 'b', 2.5)")
    twice = _write(
        con, tmp_path / "b.parquet", "(1, 'a', 1.5), (1, 'a', 1.5), (2, 'b', 2.5)"
    )
    assert content_fingerprint(con, once) != content_fingerprint(con, twice)


def test_fingerprint_of_no_rows(tmp_path: Path) -> None:
    con = duckdb.connect()
    path = tmp_path / "empty.parquet"
    con.execute(f"COPY (SELECT 1 AS id WHERE false) TO '{path}' (FORMAT parquet)")
    assert content_fingerprint(con, path).startswith("0:0:")


def test_fingerprint_covers_the_columns(tmp_path: Path) -> None:
    """A renamed column, or one whose type changed, with the same values is
    a change: the copy's columns would differ."""
    con = duckdb.connect()
    a = _write(con, tmp_path / "a.parquet", "(1, 'a', 1.5)")
    con.execute(
        f"COPY (SELECT id, name AS label, x FROM read_parquet('{a}')) "
        f"TO '{tmp_path / 'renamed.parquet'}' (FORMAT parquet)"
    )
    con.execute(
        f"COPY (SELECT id::BIGINT AS id, name, x FROM read_parquet('{a}')) "
        f"TO '{tmp_path / 'retyped.parquet'}' (FORMAT parquet)"
    )
    fingerprint = content_fingerprint(con, a)
    count, rows, columns = fingerprint.split(":")
    assert count == "1" and rows and columns
    assert content_fingerprint(con, tmp_path / "renamed.parquet") != fingerprint
    assert content_fingerprint(con, tmp_path / "retyped.parquet") != fingerprint


@pytest.mark.parametrize("quote", ["it's.parquet"])
def test_fingerprint_binds_the_path(tmp_path: Path, quote: str) -> None:
    con = duckdb.connect()
    path = _write(con, tmp_path / "x.parquet", "(1, 'a', 1.5)")
    odd = path.rename(tmp_path / quote)
    assert content_fingerprint(con, odd).startswith("1:")


def _copy_state(**changes: Any) -> CopyState:
    from datetime import datetime, timezone

    values: dict[str, Any] = {
        "source_version": "1:2:3",
        "waive": None,
        "size": 0,
        "storage_used_mb": None,
        "storage_total_mb": None,
        "entry_gone": False,
        "layer_updated_at": datetime(2027, 3, 1, 1, 0, tzinfo=timezone.utc),
        "last_success_at": datetime(2027, 3, 1, 1, 0, tzinfo=timezone.utc),
    }
    values.update(changes)
    return CopyState(**values)


def test_edits_since_the_last_good_read() -> None:
    from datetime import datetime, timezone

    later = datetime(2027, 3, 1, 1, 0, 1, tzinfo=timezone.utc)
    assert not _copy_state().edited
    assert _copy_state(layer_updated_at=later).edited
    # No good read recorded: edits cannot be ruled out.
    assert _copy_state(last_success_at=None).edited
