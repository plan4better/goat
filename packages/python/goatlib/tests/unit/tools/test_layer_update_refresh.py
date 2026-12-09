"""A refresh run of a kept-updated copy in ``layer_update`` (spec 12.5).

The job reads the source, validates, and only then replaces the copy: a
failed, held or unchanged run leaves the DuckLake table and its snapshot as
they were. The copy lives in a DuckLake on local files; the run store, the
copy's state and the source read are stubbed (their SQL has its own tests).
"""

import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import duckdb
import pytest
from goatlib.connections.auth import UpstreamAuth
from goatlib.connections.columns_in_use import ColumnPlace
from goatlib.connections.copy import CopyTooLarge
from goatlib.connections.refresh import MESSAGES
from goatlib.connections.refresh_job import CopyState, content_fingerprint
from goatlib.connections.resources import WfsResource
from goatlib.connections.source import ConnectionSource, WfsCopy
from goatlib.models.io import DatasetMetadata
from goatlib.tools.layer_update import (
    REFRESH_ROUTE_ERROR,
    LayerUpdateParams,
    LayerUpdateRunner,
)

OWNER = "00000000-0000-0000-0000-000000000002"
LAYER = UUID("00000000-0000-0000-0000-0000000000a1")
TABLE = f"t_{LAYER.hex}"
PATH = f"lake.main.{TABLE}"
SECRET = "pw-not-in-any-message"
#: When the copy was last read well, and last changed in GOAT.
STAMP = datetime(2027, 3, 1, 1, 0, tzinfo=timezone.utc)

place = ColumnPlace(
    kind="labels",
    project_id=uuid4(),
    project_name="Grünflächenplan",
    workflow_id=None,
    label="Labels of Spielplätze in project Grünflächenplan",
)


@pytest.fixture()
def lake(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    """A DuckLake on local files holding the copy: two points with a name
    and an operator."""
    data = tmp_path / "data"
    data.mkdir()
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL ducklake; LOAD ducklake")
    con.execute(
        f"ATTACH 'ducklake:{tmp_path / 'meta.ducklake'}' AS lake (DATA_PATH '{data}')"
    )
    con.execute(
        f"CREATE TABLE {PATH} AS SELECT * FROM (VALUES "
        "('a', 'x', ST_Point(11.5, 48.1)), ('b', 'y', ST_Point(11.6, 48.2))"
        ") v(name, betreiber, geometry)"
    )
    yield con
    con.close()


@pytest.fixture()
def runner(
    lake: duckdb.DuckDBPyConnection, runner_event_loop: Any
) -> LayerUpdateRunner:
    settings = MagicMock()
    settings.customer_schema = "customer"
    settings.ducklake_catalog_schema = "main"
    settings.pmtiles_enabled = False
    runner = LayerUpdateRunner()
    runner.settings = settings
    runner._duckdb_con = lake
    return runner


def _layer_info(**changes: Any) -> dict[str, Any]:
    info = {
        "id": str(LAYER),
        "user_id": OWNER,
        "folder_id": "00000000-0000-0000-0000-000000000003",
        "name": "Spielplätze",
        "type": "feature",
        "data_type": None,
        "feature_layer_type": "standard",
        "geometry_type": "point",
        "other_properties": {},
    }
    info.update(changes)
    return info


def _parquet(con: duckdb.DuckDBPyConnection, path: Path, select: str) -> Path:
    con.execute(f"COPY ({select}) TO '{path}' (FORMAT parquet)")
    return path


THREE_POINTS = (
    "SELECT * FROM (VALUES "
    "('a', 'x', ST_Point(11.5, 48.1)), ('b', 'y', ST_Point(11.6, 48.2)), "
    "('c', 'z', ST_Point(11.7, 48.3))) v(name, betreiber, geometry)"
)
READS = {
    "zero_rows": f"{THREE_POINTS} WHERE false",
    "column_removed": (
        "SELECT * FROM (VALUES ('a', ST_Point(11.5, 48.1))) v(name, geometry)"
    ),
    "geometry_changed": (
        "SELECT * FROM (VALUES ('a', 'x', "
        "ST_GeomFromText('POLYGON((0 0, 1 0, 1 1, 0 0))'))) v(name, betreiber, geometry)"
    ),
    "unchanged": THREE_POINTS,
    "storage": THREE_POINTS,
}


class _Store:
    """The run store and the copy's state, as the job sees them."""

    def __init__(self, state: CopyState | None, *, running: bool = True) -> None:
        self.state = state
        self.running = running
        self.finished: list[tuple[UUID, Any, dict[str, Any]]] = []
        self.used: dict[str, list] = {}
        self.asked: list[set[str]] = []
        self.swappable = True
        #: The state read after the download, when it differs.
        self.later: CopyState | None = None
        self.reads = 0

    async def running_run(
        self, conn: Any, schema: str, run_id: UUID, layer_id: UUID
    ) -> bool:
        assert (schema, layer_id) == ("customer", LAYER)
        return self.running

    async def copy_state(
        self, conn: Any, schema: str, layer_id: UUID
    ) -> CopyState | None:
        self.reads += 1
        if self.reads > 1 and self.later is not None:
            return self.later
        return self.state

    async def may_swap(
        self, conn: Any, schema: str, run_id: UUID, layer_id: UUID
    ) -> bool:
        return self.swappable

    async def columns_in_use(
        self, conn: Any, schema: str, layer_id: UUID, columns: Any
    ) -> dict[str, list]:
        self.asked.append(set(columns))
        return {name: self.used[name] for name in columns if name in self.used}

    async def finish_run(
        self, conn: Any, schema: str, run_id: UUID, result: Any, **kw: Any
    ) -> None:
        assert kw["now"].tzinfo is not None
        self.finished.append((run_id, result, kw))

    @property
    def result(self) -> Any:
        assert len(self.finished) == 1, self.finished
        return self.finished[0][1]


def _pool() -> Any:
    pool = MagicMock()
    pool.close = AsyncMock()

    @asynccontextmanager
    async def acquire() -> Any:
        conn = MagicMock(name="conn")
        # SELECT now(): the database's clock.
        conn.fetchval = AsyncMock(return_value=datetime.now(timezone.utc))
        yield conn

    pool.acquire = acquire
    return pool


def _source() -> ConnectionSource:
    auth = UpstreamAuth("basic", "geo.example.org", username="u", password=SECRET)
    return ConnectionSource(
        address="https://geo.example.org/wfs",
        auth=auth,
        private_hosts=frozenset(),
        secrets=auth.secrets(),
    )


def _refresh(
    runner: LayerUpdateRunner,
    store: _Store,
    *,
    read: Path | BaseException | Callable[..., Any] | None,
    info: dict[str, Any] | BaseException | None = None,
    run_id: UUID | None = None,
    metadata_error: BaseException | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Runs a refresh of LAYER; returns the job's output and the mocks."""
    run_id = run_id or uuid4()
    source = _source()
    mocks: dict[str, Any] = {"source": source, "run_id": run_id}
    with ExitStack() as stack:
        enter = stack.enter_context
        enter(patch("goatlib.connections.refresh_job.running_run", store.running_run))
        enter(patch("goatlib.connections.refresh_job.copy_state", store.copy_state))
        enter(patch("goatlib.connections.refresh_job.may_swap", store.may_swap))
        enter(
            patch(
                "goatlib.connections.columns_in_use.columns_in_use",
                store.columns_in_use,
            )
        )
        enter(patch("goatlib.connections.refresh_store.finish_run", store.finish_run))
        pool = _pool()
        mocks["pool"] = pool
        enter(
            patch.object(
                runner, "get_postgres_pool", new_callable=AsyncMock, return_value=pool
            )
        )
        mocks["info"] = enter(
            patch.object(runner, "_get_layer_full_info", new_callable=AsyncMock)
        )
        if isinstance(info, BaseException):
            mocks["info"].side_effect = info
        else:
            mocks["info"].return_value = info or _layer_info()
        mocks["load"] = enter(
            patch(
                "goatlib.connections.source.load_layer_source",
                new_callable=AsyncMock,
                return_value=(source, "app:spielplaetze"),
            )
        )
        mocks["copy"] = enter(
            patch("goatlib.connections.source.run_wfs_copy", new_callable=AsyncMock)
        )
        if isinstance(read, BaseException) or callable(read):
            mocks["copy"].side_effect = read
        elif read is not None:
            mocks["copy"].return_value = WfsCopy(
                parquet=read,
                metadata=DatasetMetadata(path=str(read), source_type="vector"),
                route="json",
                resource=WfsResource(type_name="app:spielplaetze"),
            )
        enter(patch.object(runner, "resolve_layer_table_path", return_value=PATH))
        mocks["metadata"] = enter(
            patch.object(runner, "_update_layer_metadata", new_callable=AsyncMock)
        )
        mocks["metadata"].side_effect = metadata_error
        mocks["pmtiles"] = enter(patch.object(runner, "_regenerate_pmtiles"))
        mocks["delete_pmtiles"] = enter(patch.object(runner, "_delete_old_pmtiles"))
        output = runner.run(
            LayerUpdateParams(user_id=OWNER, layer_id=str(LAYER), run_id=str(run_id))
        )
    return output, mocks


def _state(**changes: Any) -> CopyState:
    values: dict[str, Any] = {
        "source_version": "2:1",
        "waive": None,
        "size": 1000,
        "storage_used_mb": None,
        "storage_total_mb": None,
        "layer_updated_at": STAMP,
        "last_success_at": STAMP,
    }
    values.update(changes)
    return CopyState(**values)


def _snapshot(runner: LayerUpdateRunner) -> int | None:
    return runner._get_ducklake_snapshot_id("main", TABLE)


def _count(lake: duckdb.DuckDBPyConnection) -> int:
    row = lake.execute(f"SELECT count(*) FROM {PATH}").fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize(
    "case",
    [
        "read_fails",
        "zero_rows",
        "column_removed",
        "geometry_changed",
        "unchanged",
        "storage",
    ],
)
def test_copy_untouched(
    case: str,
    runner: LayerUpdateRunner,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
) -> None:
    snapshot = _snapshot(runner)
    assert snapshot is not None
    store = _Store(_state())
    store.used = {"betreiber": [place]}
    read: Path | BaseException
    if case == "read_fails":
        read = CopyTooLarge("The service holds more than 1,000,000 features")
    else:
        read = _parquet(lake, tmp_path / "read.parquet", READS[case])
        if case == "unchanged":
            store.state = _state(source_version=content_fingerprint(lake, read))
        if case == "storage":
            store.state = _state(
                size=0, storage_used_mb=1000.0, storage_total_mb=1000.0
            )

    output, mocks = _refresh(runner, store, read=read)

    assert _snapshot(runner) == snapshot
    assert _count(lake) == 2
    mocks["metadata"].assert_not_awaited()
    mocks["pmtiles"].assert_not_called()
    mocks["delete_pmtiles"].assert_not_called()
    expected = {
        "read_fails": ("failed", "too_large"),
        "zero_rows": ("held", "zero_rows"),
        "column_removed": ("held", "column_removed"),
        "geometry_changed": ("held", "geometry_changed"),
        "unchanged": ("unchanged", None),
        "storage": ("held", "storage"),
    }[case]
    assert (store.result.outcome, store.result.reason) == expected
    assert (output["outcome"], output["reason"]) == expected
    assert output["updated"] is False
    assert output["run_id"] == str(mocks["run_id"])
    assert store.finished[0][0] == mocks["run_id"]


def test_column_removed_names_the_columns(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    store = _Store(_state())
    store.used = {"betreiber": [place]}
    read = _parquet(lake, tmp_path / "read.parquet", READS["column_removed"])

    _refresh(runner, store, read=read)

    assert store.asked == [{"betreiber"}]
    assert store.result.review_detail == {"columns": ["betreiber"]}


def test_refresh_anyway_replaces(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    store = _Store(_state(waive="column_removed"))
    store.used = {"betreiber": [place]}
    read = _parquet(lake, tmp_path / "read.parquet", READS["column_removed"])

    output, _ = _refresh(runner, store, read=read)

    assert store.result.outcome == "ok"
    assert output["updated"] is True
    assert [c for c, *_ in lake.execute(f"DESCRIBE {PATH}").fetchall()] == [
        "name",
        "geometry",
    ]
    assert "Columns no longer in the source: betreiber." in store.result.message


def test_keep_empty_replaces_with_no_rows(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    store = _Store(_state(waive="zero_rows"))
    read = _parquet(lake, tmp_path / "read.parquet", READS["zero_rows"])

    _refresh(runner, store, read=read)

    assert (store.result.outcome, store.result.rows) == ("ok", 0)
    assert _count(lake) == 0


def test_owner_cannot_write(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    snapshot = _snapshot(runner)
    store = _Store(_state())

    output, mocks = _refresh(
        runner,
        store,
        read=_parquet(lake, tmp_path / "read.parquet", THREE_POINTS),
        info=PermissionError(f"User {OWNER} cannot update layer {LAYER}"),
    )

    assert (store.result.outcome, store.result.reason) == ("held", "owner_missing")
    assert store.result.message == MESSAGES["owner_missing"]
    mocks["load"].assert_not_awaited()
    mocks["copy"].assert_not_awaited()
    assert _snapshot(runner) == snapshot
    assert (output["outcome"], output["reason"], output["updated"]) == (
        "held",
        "owner_missing",
        False,
    )


def test_ok_writes_run(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    snapshot = _snapshot(runner)
    store = _Store(_state())
    read = _parquet(lake, tmp_path / "read.parquet", THREE_POINTS)
    fingerprint = content_fingerprint(lake, read)

    output, mocks = _refresh(runner, store, read=read)

    result = store.result
    assert (result.outcome, result.reason, result.rows) == ("ok", None, 3)
    assert result.source_version == fingerprint
    # The seconds are the run's own: 0 here, 1 on a busy CI runner.
    assert re.fullmatch(r"Refreshed Spielplätze: 3 rows in \d+ s\.", result.message)
    assert result.bytes == read.stat().st_size
    assert _count(lake) == 3
    assert _snapshot(runner) != snapshot
    mocks["metadata"].assert_awaited_once()
    assert mocks["metadata"].await_args.kwargs["feature_count"] == 3
    mocks["pmtiles"].assert_called_once()
    assert output["updated"] is True
    assert (output["outcome"], output["feature_count"]) == ("ok", 3)
    assert output["geometry_type"] == "point"


def test_refresh_reads_the_layers_connection(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """The source is the copy's connection with its sign-in, and the feature
    type its `connection_layer` row names."""
    store = _Store(_state())
    read = _parquet(lake, tmp_path / "read.parquet", THREE_POINTS)

    _, mocks = _refresh(runner, store, read=read)

    mocks["load"].assert_awaited_once_with(
        mocks["pool"], "customer", str(LAYER), runner.settings
    )
    source, type_name, _ = mocks["copy"].await_args.args
    assert source is mocks["source"]
    assert type_name == "app:spielplaetze"
    mocks["pool"].close.assert_awaited_once()


def test_a_failed_read_is_redacted(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection
) -> None:
    store = _Store(_state())

    output, _ = _refresh(
        runner, store, read=ValueError(f"login {SECRET} refused at ?apikey=k123")
    )

    assert (store.result.outcome, store.result.reason) == ("failed", "upstream_error")
    assert SECRET not in store.result.message
    assert SECRET not in output["error"]
    assert "k123" not in store.result.message


def test_a_failed_swap_keeps_the_copy(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """The swap is one DuckLake transaction: a failure in it leaves the copy
    and ends the run failed."""
    snapshot = _snapshot(runner)
    store = _Store(_state())
    read = _parquet(lake, tmp_path / "read.parquet", THREE_POINTS)

    real = lake.execute

    class _FailingCreate:
        def execute(self, sql: str, *args: Any) -> Any:
            if sql.lstrip().upper().startswith("CREATE TABLE"):
                raise duckdb.IOException("disk full")
            return real(sql, *args)

        def __getattr__(self, name: str) -> Any:
            return getattr(lake, name)

    runner._duckdb_con = _FailingCreate()  # type: ignore[assignment]
    output, mocks = _refresh(runner, store, read=read)
    runner._duckdb_con = lake

    assert (store.result.outcome, store.result.reason) == ("failed", "upstream_error")
    assert _snapshot(runner) == snapshot
    assert _count(lake) == 2
    mocks["metadata"].assert_not_awaited()
    assert output["updated"] is False


def test_a_run_that_is_not_running_is_left(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """A run another writer already ended (housekeeping, a second job) is
    not read again nor finished."""
    store = _Store(_state(), running=False)

    output, mocks = _refresh(
        runner, store, read=_parquet(lake, tmp_path / "r.parquet", THREE_POINTS)
    )

    assert store.finished == []
    mocks["copy"].assert_not_awaited()
    assert output["updated"] is False
    assert output["error"] == "The refresh run is not running"


@pytest.mark.parametrize(
    ("tz", "expected"), [("Europe/Berlin", "Europe/Berlin"), ("", None)]
)
def test_finish_gets_the_default_zone(
    runner: LayerUpdateRunner,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tz: str,
    expected: str | None,
) -> None:
    monkeypatch.setenv("TZ", tz)
    store = _Store(_state())

    _refresh(runner, store, read=_parquet(lake, tmp_path / "r.parquet", THREE_POINTS))

    assert store.finished[0][2]["default_tz"] == expected


def test_finish_without_a_zone(
    runner: LayerUpdateRunner,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TZ", raising=False)
    store = _Store(_state())

    _refresh(runner, store, read=_parquet(lake, tmp_path / "r.parquet", THREE_POINTS))

    assert store.finished[0][2]["default_tz"] is None


# The address path


def _linked_pool(linked: bool) -> Any:
    pool = MagicMock()
    pool.close = AsyncMock()
    pool.fetchval = AsyncMock(return_value=linked)
    return pool


def test_refresh_wfs_refused_for_linked_layer(
    runner: LayerUpdateRunner,
) -> None:
    with (
        patch.object(
            runner,
            "get_postgres_pool",
            new_callable=AsyncMock,
            return_value=_linked_pool(True),
        ),
        patch.object(
            runner,
            "_get_layer_full_info",
            new_callable=AsyncMock,
            return_value=_layer_info(),
        ),
        patch(
            "goatlib.connections.source.load_layer_source", new_callable=AsyncMock
        ) as load,
        patch("goatlib.connections.source.run_wfs_copy") as copy,
        patch.object(runner, "_replace_ducklake_table") as replace,
    ):
        output = runner.run(
            LayerUpdateParams(user_id=OWNER, layer_id=str(LAYER), refresh_wfs=True)
        )

    assert output["updated"] is False
    assert output["error"] == REFRESH_ROUTE_ERROR
    assert "POST /layers/{id}/refresh" in output["error"]
    load.assert_not_awaited()
    copy.assert_not_called()
    replace.assert_not_called()


def test_params_take_exactly_one_source() -> None:
    LayerUpdateParams(user_id=OWNER, layer_id=str(LAYER), run_id=str(uuid4()))
    for extra in (
        {"s3_key": "users/u/imports/uploads/a.gpkg", "run_id": str(uuid4())},
        {"refresh_wfs": True, "run_id": str(uuid4())},
        {"s3_key": "users/u/imports/uploads/a.gpkg", "refresh_wfs": True},
        {},
    ):
        with pytest.raises(ValueError):
            LayerUpdateParams(user_id=OWNER, layer_id=str(LAYER), **extra)


# Review fixes


async def _empty_service_copy(source: Any, type_name: Any, work_dir: Path) -> Any:
    """The real copy of a WFS whose feature type has no features."""
    from goatlib.connections.copy import copy_wfs_layer

    from ..connections.test_copy import FLURSTUECK, NONE, FakeWfs, client_for, v20

    client = client_for(FakeWfs(0))
    try:
        return await copy_wfs_layer(
            client, v20(), FLURSTUECK, NONE, Path(tempfile.mkdtemp(dir=work_dir))
        )
    finally:
        await client.aclose()


def test_an_empty_service_holds_zero_rows(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection
) -> None:
    """The copy pipeline refuses an empty first page (`CopyEmpty`); the
    refresh holds it as zero rows instead of failing, and keeps the copy."""
    snapshot = _snapshot(runner)
    store = _Store(_state())

    output, mocks = _refresh(runner, store, read=_empty_service_copy)

    mocks["copy"].assert_awaited_once()
    assert (store.result.outcome, store.result.reason, store.result.rows) == (
        "held",
        "zero_rows",
        0,
    )
    assert (output["outcome"], output["reason"]) == ("held", "zero_rows")
    assert _snapshot(runner) == snapshot
    assert _count(lake) == 2


def test_keep_empty_on_an_empty_service(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection
) -> None:
    """With "Keep it empty" the copy becomes an empty table with its own
    columns."""
    store = _Store(_state(waive="zero_rows"))

    output, _ = _refresh(runner, store, read=_empty_service_copy)

    assert (store.result.outcome, store.result.rows) == ("ok", 0)
    assert store.result.source_version.startswith("0:0:")
    assert _count(lake) == 0
    assert [c for c, *_ in lake.execute(f"DESCRIBE {PATH}").fetchall()] == [
        "name",
        "betreiber",
        "geometry",
    ]
    assert output["updated"] is True


@pytest.mark.parametrize("state", [_state(entry_gone=True), None])
def test_a_gone_entry_is_skipped_before_the_read(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, state: Any
) -> None:
    snapshot = _snapshot(runner)
    store = _Store(state)

    output, mocks = _refresh(runner, store, read=None)

    assert (store.result.outcome, store.result.reason) == ("skipped", "source_trashed")
    assert store.result.message == (
        "Not refreshed: the layer is no longer a kept-updated copy."
        if state is None
        else "Not refreshed: the connection is in the trash or deleted."
    )
    mocks["load"].assert_not_awaited()
    mocks["copy"].assert_not_awaited()
    assert _snapshot(runner) == snapshot
    assert (output["outcome"], output["reason"], output["updated"]) == (
        "skipped",
        "source_trashed",
        False,
    )


def test_an_edited_copy_is_replaced_even_when_the_source_is_unchanged(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """Edits made in GOAT while Keep updated was off are replaced by the
    next read, also when the source has not changed since the last one."""
    read = _parquet(lake, tmp_path / "read.parquet", THREE_POINTS)
    store = _Store(
        _state(
            source_version=content_fingerprint(lake, read),
            layer_updated_at=STAMP + timedelta(seconds=1),
        )
    )

    _refresh(runner, store, read=read)

    assert store.result.outcome == "ok"
    assert _count(lake) == 3


def test_a_layer_deleted_during_the_read_gets_no_table(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    snapshot = _snapshot(runner)
    store = _Store(_state())
    store.swappable = False

    output, mocks = _refresh(
        runner, store, read=_parquet(lake, tmp_path / "read.parquet", THREE_POINTS)
    )

    assert (store.result.outcome, store.result.reason) == ("skipped", None)
    assert _snapshot(runner) == snapshot
    mocks["metadata"].assert_not_awaited()
    assert output["updated"] is False


def test_a_failure_after_the_swap_is_repaired_by_the_next_run(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """The metadata update fails after the swap committed: the run ends
    failed (redacted) with the new data live and the old fingerprint kept,
    so the next run swaps again and ends ok."""
    read = _parquet(lake, tmp_path / "read.parquet", THREE_POINTS)
    store = _Store(_state())

    output, _ = _refresh(
        runner,
        store,
        read=read,
        metadata_error=RuntimeError(f"connection lost while sending {SECRET}"),
    )

    assert (store.result.outcome, store.result.reason) == ("failed", "upstream_error")
    assert SECRET not in store.result.message and SECRET not in output["error"]
    assert _count(lake) == 3
    snapshot = _snapshot(runner)

    store.finished.clear()
    _refresh(runner, store, read=read)

    assert store.result.outcome == "ok"
    assert store.result.source_version == content_fingerprint(lake, read)
    assert _snapshot(runner) != snapshot


def test_an_outer_failure_is_redacted_with_the_sign_in(
    runner: LayerUpdateRunner,
    lake: duckdb.DuckDBPyConnection,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failure the job cannot record (finishing the run itself fails) is
    logged and returned without the sign-in, traceback included."""
    store = _Store(_state())

    async def broken_finish(*args: Any, **kw: Any) -> None:
        raise RuntimeError(f"could not write the run: {SECRET}")

    store.finish_run = broken_finish  # type: ignore[method-assign]
    with caplog.at_level("ERROR"):
        output, _ = _refresh(
            runner, store, read=_parquet(lake, tmp_path / "r.parquet", THREE_POINTS)
        )

    assert output["updated"] is False
    assert "could not write the run" in output["error"]
    assert SECRET not in output["error"]
    assert "Traceback" in caplog.text
    assert SECRET not in caplog.text


def test_an_edit_during_the_read_forces_the_swap(
    runner: LayerUpdateRunner, lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """The stamps are read again after the download: an edit made in GOAT
    while the source was read is replaced, not absorbed by Unchanged."""
    read = _parquet(lake, tmp_path / "read.parquet", THREE_POINTS)
    unchanged = content_fingerprint(lake, read)
    store = _Store(_state(source_version=unchanged))
    store.later = _state(
        source_version=unchanged, layer_updated_at=STAMP + timedelta(seconds=1)
    )

    _refresh(runner, store, read=read)

    assert store.reads == 2
    assert store.result.outcome == "ok"
    assert _count(lake) == 3


def test_the_import_and_the_job_fingerprint_alike(
    lake: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """The import fingerprints on a bare connection, the job on its lake
    connection (spatial and DuckLake loaded): if the two ever disagree, no
    first refresh is Unchanged, so this fails loudly instead."""
    read = _parquet(lake, tmp_path / "read.parquet", THREE_POINTS)
    with duckdb.connect() as bare:
        assert content_fingerprint(bare, read) == content_fingerprint(lake, read)
