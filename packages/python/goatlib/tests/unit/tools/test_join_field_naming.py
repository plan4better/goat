"""Field names of a join's result.

New steps keep the join layer's field names and number a clash (``name_2``).
A step stored without ``field_naming`` keeps the old ``join_`` prefix.
``predict_output_schema`` must give the written columns, in order, for either.
"""

from pathlib import Path
from typing import Any

import duckdb
import pytest
from goatlib.analysis.data_management.join import JoinTool
from goatlib.io.bbox_columns import is_bbox_struct
from goatlib.tools.join import JoinToolParams, JoinToolRunner

IDS = {
    "user_id": "00000000-0000-0000-0000-000000000001",
    "folder_id": "00000000-0000-0000-0000-000000000002",
    "target_layer_id": "00000000-0000-0000-0000-000000000003",
    "join_layer_id": "00000000-0000-0000-0000-000000000004",
}
BY_CODE = {
    "use_spatial_relationship": False,
    "use_attribute_relationship": True,
    "attribute_relationships": [{"target_field": "code", "join_field": "code"}],
    "join_type": "left",
}
NEW = {"field_naming": "original"}


def _write(path: Path, select: str) -> Path:
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    try:
        con.execute(f"COPY ({select}) TO '{path}' (FORMAT PARQUET)")
    finally:
        con.close()
    return path


@pytest.fixture
def layers(tmp_path: Path) -> dict[str, Path]:
    """Two areas with a name, joined by ``code`` to a table that has a name
    and a population of its own, and to one that has neither a clash nor a
    geometry."""
    target = _write(
        tmp_path / "target.parquet",
        """SELECT * FROM (VALUES
            (1, 'A', 'north', ST_Point(0, 0)),
            (2, 'B', 'south', ST_Point(1, 1))
        ) t(id, code, name, geometry)""",
    )
    join = _write(
        tmp_path / "join.parquet",
        """SELECT * FROM (VALUES
            ('A', 'Alpha', 10),
            ('B', 'Beta', 20)
        ) t(code, name, pop)""",
    )
    other = _write(
        tmp_path / "other.parquet",
        "SELECT * FROM (VALUES ('A', 5.5), ('B', 6.5)) t(code, area)",
    )
    return {"target": target, "join": join, "other": other}


def _schema(path: Path) -> dict[str, str]:
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    try:
        rows = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{path}')").fetchall()
    finally:
        con.close()
    return {r[0]: r[1] for r in rows if not is_bbox_struct(r[1])}


def _run(tmp_path: Path, target: Path, join: Path, config: dict[str, Any]) -> Path:
    out = tmp_path / f"out_{len(list(tmp_path.glob('out_*')))}.parquet"
    tool = JoinTool()
    try:
        (result, _), *_ = tool.run(
            JoinToolRunner.analysis_params(
                JoinToolParams(**IDS, **BY_CODE, **config), target, join, out
            )
        )
    finally:
        tool.cleanup()
    return Path(result)


def _predicted(target: Path, join: Path, config: dict[str, Any]) -> list[str]:
    return list(
        JoinToolRunner.predict_output_schema(
            {"target_layer_id": _schema(target), "join_layer_id": _schema(join)},
            {**BY_CODE, **config},
        )
    )


def _check(
    tmp_path: Path, target: Path, join: Path, config: dict[str, Any]
) -> list[str]:
    """The written names, after checking the prediction gives the same."""
    written = list(_schema(_run(tmp_path, target, join, config)))
    assert _predicted(target, join, config) == written
    return written


def test_names_without_a_clash_stay_as_they_are(tmp_path, layers) -> None:
    config = {**NEW, "join_fields": ["area"], "add_join_fields": True}
    assert _check(tmp_path, layers["target"], layers["other"], config) == [
        "id",
        "code",
        "name",
        "geometry",
        "area",
    ]


def test_a_name_the_target_has_gets_the_suffix_2(tmp_path, layers) -> None:
    written = _check(tmp_path, layers["target"], layers["join"], NEW)
    assert written == ["id", "code", "name", "geometry", "code_2", "name_2", "pop"]


def test_the_values_sit_under_the_new_names(tmp_path, layers) -> None:
    result = _run(tmp_path, layers["target"], layers["join"], NEW)
    con = duckdb.connect()
    try:
        rows = con.execute(
            f"SELECT name, name_2, pop FROM read_parquet('{result}') ORDER BY id"
        ).fetchall()
    finally:
        con.close()
    assert rows == [("north", "Alpha", 10), ("south", "Beta", 20)]


def test_chained_joins_number_each_clash_once_more(tmp_path, layers) -> None:
    first = _run(tmp_path, layers["target"], layers["join"], NEW)
    second = _check(tmp_path, first, layers["join"], NEW)
    assert second[-3:] == ["code_3", "name_3", "pop_2"]
    assert not any(name.startswith("join_") for name in second)


def test_a_prefix_of_the_users_own_goes_before_every_field(tmp_path, layers) -> None:
    config = {**NEW, "join_fields_prefix": "zone_"}
    assert _check(tmp_path, layers["target"], layers["join"], config)[4:] == [
        "zone_code",
        "zone_name",
        "zone_pop",
    ]


def test_a_prefixed_name_that_clashes_is_numbered(tmp_path, layers) -> None:
    first = _run(
        tmp_path, layers["target"], layers["join"], {**NEW, "join_fields_prefix": "z_"}
    )
    config = {**NEW, "join_fields_prefix": "z_"}
    assert _check(tmp_path, first, layers["join"], config)[-3:] == [
        "z_code_2",
        "z_name_2",
        "z_pop_2",
    ]


def test_a_clash_is_found_regardless_of_case(tmp_path, layers) -> None:
    upper = _write(
        tmp_path / "upper.parquet",
        "SELECT * FROM (VALUES ('A', 'x')) t(code, NAME)",
    )
    written = _check(tmp_path, layers["target"], upper, NEW)
    assert written[-2:] == ["code_2", "NAME_2"]


def test_statistic_columns_are_numbered_too(tmp_path, layers) -> None:
    config = {
        **NEW,
        "calculate_statistics": True,
        "column_statistics": [
            {"operation": "sum", "field": "pop", "result_name": "name"}
        ],
    }
    written = _check(tmp_path, layers["target"], layers["join"], config)
    assert written == ["id", "code", "name", "geometry", "match_count", "name_2"]


def test_a_step_stored_without_the_setting_keeps_the_join_prefix(
    tmp_path, layers
) -> None:
    config = {"join_fields": ["name", "pop"], "add_join_fields": True}
    assert "field_naming" not in config
    assert _check(tmp_path, layers["target"], layers["join"], config)[4:] == [
        "join_name",
        "join_pop",
    ]


def test_legacy_ignores_the_users_prefix(tmp_path, layers) -> None:
    config = {"field_naming": "legacy", "join_fields_prefix": "zone_"}
    assert _check(tmp_path, layers["target"], layers["join"], config)[4:] == [
        "join_code",
        "join_name",
        "join_pop",
    ]


def test_the_form_starts_new_steps_at_original_names() -> None:
    schema = JoinToolParams.model_json_schema()["properties"]["field_naming"]
    assert schema["default"] == "original"
    assert JoinToolParams(**IDS, **BY_CODE).field_naming == "legacy"
