"""The checks a refresh of a kept-updated copy makes before it replaces the
copy (connectors phase 2 spec 12.5), testable without Windmill.

``layer_update`` reads the source into a parquet file, then asks
``validate_refresh`` whether to replace the copy: Unchanged, a hold (zero
rows, another geometry, a removed column in use, the storage limit) or a
replace. A hold or Unchanged leaves the DuckLake table as it was; only a
replace touches it, in the swap's one transaction.

Unchanged compares ``content_fingerprint`` of the converted rows with the
copy's ``source_version``: a WFS answer carries timestamps, so its bytes
differ on every read (planner's call 28). The import stores the same
fingerprint, so a copy's first refresh can be Unchanged too. A copy edited in
GOAT since its last good read is never Unchanged: the job then passes no
``source_version`` and the read replaces the edits (``CopyState.edited``).

A read that stops short of the service's ``numberMatched`` on an empty page
passes (``copy.py`` keeps it and logs it): ``numberMatched`` may be an
estimate, so neither it nor the copy's previous row count is a reason to
hold. An empty first page is ``CopyEmpty``; the job turns it into a read of
no rows with the copy's own columns, which holds as ``zero_rows`` unless
"Keep it empty" waived that.

The decision is pure (standard library); reading the parquet takes a DuckDB
connection, reading the copy's state an asyncpg one.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from goatlib.connections.refresh import MESSAGES, RunResult

if TYPE_CHECKING:
    import duckdb

_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")
#: The run's message when nothing changed.
UNCHANGED_MESSAGE = "Unchanged since the last refresh."
_GEOMETRY_NAMES = {"point": "points", "line": "lines", "polygon": "polygons"}


@dataclass(frozen=True)
class Validation:
    """What a refresh does with its read: ``result`` is the run's outcome
    when the copy stays (Unchanged or held), None to replace it. A replace
    names the columns no longer in the source and the changed types."""

    result: RunResult | None
    dropped_columns: list[str]
    type_changes: list[tuple[str, str, str]]


def content_fingerprint(con: duckdb.DuckDBPyConnection, parquet: Path) -> str:
    """``"<row count>:<sum of the rows' hashes>:<columns hash>"``: equal for
    the same rows in any order, different when one value changes (a row's
    hash covers every column, read as one struct) and when a column is
    renamed or changes its type (the columns hash covers ``DESCRIBE``'s
    names and types).

    DuckDB's ``hash`` is not promised to stay the same across DuckDB
    versions: after an engine upgrade every copy's next read differs once
    and is swapped (charged) instead of Unchanged, which is the safe
    direction."""
    path = str(parquet)
    row = con.execute(
        "SELECT count(*), sum(hash(t)) FROM read_parquet(?) AS t", [path]
    ).fetchone()
    count, total = row if row else (0, None)
    describe = con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [path]).fetchall()
    columns = "\n".join(f"{name}\t{data_type}" for name, data_type, *_ in describe)
    digest = hashlib.sha256(columns.encode()).hexdigest()[:16]
    return f"{count}:{total or 0}:{digest}"


def _family(geometry: str | None) -> str | None:
    """Point, line or polygon for a geometry type of either spelling
    (``POINT``, ``multipoint``, ``line``); single and multi of one family
    are one (planner's call 18). Another type stays itself."""
    if not geometry:
        return None
    name = geometry.strip().lower()
    if name.startswith("multi"):
        name = name[len("multi") :]
    if name in ("line", "linestring"):
        return "line"
    return name


def _geometry_message(old_type: str, old: str | None, new: str | None) -> str:
    if old_type == "table":
        return "Held: the source now has geometry, and the layer is a table."
    if new is None:
        return "Held: the source no longer has geometry."
    old_name = _GEOMETRY_NAMES.get(old or "", old or "no geometry")
    new_name = _GEOMETRY_NAMES.get(new, new)
    return f"Held: the source now has {new_name} instead of {old_name}."


def validate_refresh(
    *,
    rows: int,
    new_geometry: str | None,
    old_geometry: str | None,
    old_type: Literal["feature", "table"],
    new_columns: Mapping[str, str],
    old_columns: Mapping[str, str],
    used: Mapping[str, list],
    fingerprint: str,
    source_version: str | None,
    waive: str | None,
    new_bytes: int,
    old_bytes: int,
    storage_used_mb: float | None,
    storage_total_mb: float | None,
) -> Validation:
    """The checks of spec 12.5, in its order, on a read that completed.

    1. Unchanged: ``fingerprint`` equals the copy's ``source_version``.
    2. Zero rows: held, unless ``waive`` is ``zero_rows`` ("Keep it empty").
    3. Geometry: a different family than the copy's, no geometry where the
       copy has one, or geometry where the copy is a table: held. An empty
       read has no type to compare and passes, as does a feature layer
       without a stored geometry type.
    4. Columns: a removed column that ``used`` names holds, unless ``waive``
       is ``column_removed`` ("Refresh anyway"); ``review_detail`` lists the
       columns. Other removed columns are dropped, type changes accepted;
       both are named on the replace. ``new_columns`` and ``old_columns``
       hold the attribute columns (geometry columns compare in step 3).
    5. Storage: ``storage_used_mb`` plus the copy's growth over
       ``storage_total_mb`` holds (no total: no limit).
    6. Otherwise replace.
    """
    if source_version is not None and fingerprint == source_version:
        return Validation(
            RunResult(
                outcome="unchanged",
                message=UNCHANGED_MESSAGE,
                rows=rows,
                bytes=new_bytes,
            ),
            [],
            [],
        )

    def held(reason: Any, message: str, detail: dict | None = None) -> Validation:
        result = RunResult(
            outcome="held",
            reason=reason,
            message=message,
            rows=rows,
            bytes=new_bytes,
            review_detail=detail,
        )
        return Validation(result, [], [])

    if rows == 0 and waive != "zero_rows":
        return held(
            "zero_rows",
            "Held: the source returned 0 rows. The layer keeps its copy and "
            "tries again on schedule.",
        )

    old_family, new_family = _family(old_geometry), _family(new_geometry)
    if old_type == "table":
        geometry_changed = new_family is not None
    elif rows == 0 or old_family is None:
        # No rows to sample, or a copy without a stored type to compare.
        geometry_changed = False
    else:
        geometry_changed = new_family is None or new_family != old_family
    if geometry_changed:
        return held(
            "geometry_changed", _geometry_message(old_type, old_family, new_family)
        )

    removed = sorted(name for name in old_columns if name not in new_columns)
    in_use = [name for name in removed if used.get(name)]
    if in_use and waive != "column_removed":
        return held(
            "column_removed",
            f"Held: a column in use is no longer in the source ({', '.join(in_use)}). "
            "The layer keeps its copy.",
            {"columns": in_use},
        )

    if storage_total_mb is not None:
        growth_mb = (new_bytes - old_bytes) / 2**20
        if growth_mb > 0 and (storage_used_mb or 0) + growth_mb > storage_total_mb:
            return held("storage", MESSAGES["storage"])

    type_changes = [
        (name, old_columns[name], new_columns[name])
        for name in old_columns
        if name in new_columns and new_columns[name] != old_columns[name]
    ]
    return Validation(None, removed, type_changes)


def ok_message(
    layer_name: str, rows: int, seconds: float, validation: Validation
) -> str:
    """The run's message of a replace (spec 22): the rows and the time,
    then the columns no longer in the source and the changed types."""
    parts = [f"Refreshed {layer_name}: {rows:,} rows in {seconds:.0f} s."]
    if validation.dropped_columns:
        parts.append(
            "Columns no longer in the source: "
            f"{', '.join(validation.dropped_columns)}."
        )
    if validation.type_changes:
        changes = ", ".join(
            f"{name} ({old} to {new})" for name, old, new in validation.type_changes
        )
        parts.append(f"Changed types: {changes}.")
    return " ".join(parts)


# What the job reads


@dataclass(frozen=True)
class ReadShape:
    """A parquet file's rows, attribute columns (name to DuckDB type) and
    the type of its first geometry (None when it has no geometry column or
    no row with a geometry)."""

    rows: int
    columns: dict[str, str]
    geometry: str | None


def _is_geometry(data_type: str) -> bool:
    return data_type.upper().startswith("GEOMETRY")


def attribute_columns(describe: Sequence[Sequence[Any]]) -> dict[str, str]:
    """``DESCRIBE`` rows without the geometry columns and the stray
    bounding-box copies a replace leaves out (``goatlib.io.bbox_columns``)."""
    from goatlib.io.bbox_columns import stray_bbox_columns

    stray = set(stray_bbox_columns(describe))
    return {
        str(name): str(data_type)
        for name, data_type, *_ in describe
        if not _is_geometry(str(data_type)) and name not in stray
    }


def read_shape(con: duckdb.DuckDBPyConnection, parquet: Path) -> ReadShape:
    """What ``validate_refresh`` needs of the new read (spatial loaded on
    ``con`` when the file has a geometry column)."""
    from goatlib.io.sql import sql_identifier

    path = str(parquet)
    describe = con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [path]).fetchall()
    row = con.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()
    rows = int(row[0]) if row else 0
    geometry = None
    for name, data_type, *_ in describe:
        if _is_geometry(str(data_type)):
            column = sql_identifier(str(name))
            found = con.execute(
                f"SELECT ST_GeometryType({column}) FROM read_parquet(?) "
                f"WHERE {column} IS NOT NULL LIMIT 1",
                [path],
            ).fetchone()
            geometry = str(found[0]) if found else None
            break
    return ReadShape(rows=rows, columns=attribute_columns(describe), geometry=geometry)


@dataclass(frozen=True)
class CopyState:
    """What a refresh reads of the copy in PostgreSQL: the last good read's
    fingerprint, the check "Refresh anyway" or "Keep it empty" waives, the
    copy's size in bytes, its owner's organization's storage (MB; a null
    total is no limit), whether its entry is gone (trashed, deleted, or the
    link has no connection) and the two stamps ``edited`` compares."""

    source_version: str | None
    waive: str | None
    size: int
    storage_used_mb: float | None
    storage_total_mb: float | None
    entry_gone: bool = False
    layer_updated_at: datetime | None = None
    last_success_at: datetime | None = None

    @property
    def edited(self) -> bool:
        """Whether the layer changed in GOAT since the last good read (or no
        good read is recorded). Both stamps come from the database clock:
        ``layer.updated_at`` from its ``now()``, ``last_success_at`` from the
        ``now()`` the job reads before it finishes the run."""
        if self.last_success_at is None:
            return True
        return (
            self.layer_updated_at is not None
            and self.layer_updated_at > self.last_success_at
        )


def _schema(schema: str) -> str:
    """The schema name, checked as ``refresh_store`` checks it: it is
    formatted into the statements."""
    if not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError(f"invalid schema name: {schema!r}")
    return schema


async def running_run(conn: Any, schema: str, run_id: UUID, layer_id: UUID) -> bool:
    """Whether ``run_id`` is a running run of ``layer_id``: the run the job
    was started for, which it finishes."""
    schema = _schema(schema)
    return bool(
        await conn.fetchval(
            f"SELECT true FROM {schema}.connection_refresh_run "
            "WHERE id = $1 AND layer_id = $2 AND outcome = 'running'",
            run_id,
            layer_id,
        )
    )


async def copy_state(conn: Any, schema: str, layer_id: UUID) -> CopyState | None:
    """The copy's ``CopyState``; None for a layer without a
    ``connection_layer`` row."""
    schema = _schema(schema)
    # A child's trash is its entry's (COALESCE(parent_id, id)).
    row = await conn.fetchrow(
        f"""
        SELECT cl.source_version, cl.waive_check, l.size,
               o.used_storage, o.total_storage,
               (c.id IS NULL OR e.id IS NULL OR e.deleted_at IS NOT NULL)
                   AS entry_gone,
               l.updated_at AS layer_updated_at, cl.last_success_at
        FROM {schema}.connection_layer cl
        JOIN {schema}.layer l ON l.id = cl.layer_id
        LEFT JOIN {schema}.connection c ON c.id = cl.connection_id
        LEFT JOIN {schema}.connection e ON e.id = COALESCE(c.parent_id, c.id)
        LEFT JOIN {schema}."user" u ON u.id = l.user_id
        LEFT JOIN {schema}.organization o ON o.id = u.organization_id
        WHERE cl.layer_id = $1
        """,
        layer_id,
    )
    if row is None:
        return None
    return CopyState(
        source_version=row["source_version"],
        waive=row["waive_check"],
        size=int(row["size"] or 0),
        storage_used_mb=(
            float(row["used_storage"]) if row["used_storage"] is not None else None
        ),
        storage_total_mb=(
            float(row["total_storage"]) if row["total_storage"] is not None else None
        ),
        entry_gone=bool(row["entry_gone"]),
        layer_updated_at=row["layer_updated_at"],
        last_success_at=row["last_success_at"],
    )


async def may_swap(conn: Any, schema: str, run_id: UUID, layer_id: UUID) -> bool:
    """Whether the run is still running and its layer still there and not
    in the trash, checked right before the swap: a layer deleted while its
    source was read gets no new table. Best effort: a delete between this
    check and the swap's commit is not caught."""
    schema = _schema(schema)
    return bool(
        await conn.fetchval(
            f"SELECT true FROM {schema}.connection_refresh_run r "
            f"JOIN {schema}.layer l ON l.id = r.layer_id "
            "WHERE r.id = $1 AND r.layer_id = $2 AND r.outcome = 'running' "
            "AND l.deleted_at IS NULL",
            run_id,
            layer_id,
        )
    )


def empty_read(con: duckdb.DuckDBPyConnection, table: str, parquet: Path) -> Path:
    """A read of no rows with the columns of the copy ``table``: what an
    empty first page (``CopyEmpty``) means for the checks and, with "Keep it
    empty", for the swap. Written with the shared parquet options, so its
    geometry column stays a GEOMETRY without rows."""
    from goatlib.io.config import parquet_copy_options

    con.execute(
        f"COPY (SELECT * FROM {table} LIMIT 0) TO '{_quoted_path(parquet)}' "
        f"{parquet_copy_options()}"
    )
    return parquet


def _quoted_path(path: Path) -> str:
    return str(path).replace("'", "''")
