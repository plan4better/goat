"""Separated catchments carry fields of their starting points.

The routing engine is stubbed: it answers each starting point with one band
polygon and its position as ``origin_idx``. What is tested is what the tool
makes of that: the starting points' fields next to ``origin`` under their own
names (``_2`` on a clash), the same columns, in the same order and types, in
``predict_output_schema``, and nothing carried for a step stored without the
setting.
"""

from pathlib import Path
from typing import Any

import duckdb
import pytest
from goatlib.analysis.accessibility import CatchmentAreaToolV2
from goatlib.tools.catchment_area_v2 import (
    CatchmentAreaV2ToolRunner,
    CatchmentAreaV2WindmillParams,
    carried_start_fields,
    name_like_field,
)

U = "00000000-0000-0000-0000-000000000001"
LAYER = {"layer_id": U}
SCHEMA = {
    "id": "INTEGER",
    "stop_id": "VARCHAR",
    "stop_name": "VARCHAR",
    "capacity": "DECIMAL(6,1)",
    "opened": "DATE",
    "geometry": "GEOMETRY",
}


def _params(**config: Any) -> CatchmentAreaV2WindmillParams:
    return CatchmentAreaV2WindmillParams(
        user_id=U,
        folder_id=U,
        routing_mode="walking",
        starting_points=config.pop("starting_points", LAYER),
        shape_style=config.pop("shape_style", "separated"),
        **config,
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    params: CatchmentAreaV2WindmillParams,
    where: str = "true",
) -> tuple[list[tuple[str, str]], list[tuple[Any, ...]]]:
    """The columns (with types) and rows a run of ``params`` writes, for a
    layer of three stops of which ``where`` keeps some."""
    runner = CatchmentAreaV2ToolRunner()
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute(
        f"""
        CREATE TABLE points AS SELECT * FROM (VALUES
            (1, 'S1', 'Central', 12.5::DECIMAL(6,1), DATE '2020-01-02',
             ST_Point(11.5, 48.1)::GEOMETRY('OGC:CRS84')),
            (2, 'S2', 'it''s North', NULL, NULL,
             ST_Point(11.6, 48.2)::GEOMETRY('OGC:CRS84')),
            (3, 'S3', 'Harbour', 3.0::DECIMAL(6,1), DATE '2021-05-06',
             ST_Point(11.7, 48.3)::GEOMETRY('OGC:CRS84'))
        ) t(id, stop_id, stop_name, capacity, opened, geometry)
        WHERE {where}
        """
    )
    runner._duckdb_con = con
    monkeypatch.setattr(runner, "get_layer_owner_id_sync", lambda layer_id: U)
    monkeypatch.setattr(runner, "resolve_layer_table_path", lambda layer_id: "points")

    def route(self: Any, analysis_params: Any) -> list[Any]:
        engine = tmp_path / "engine.parquet"
        count = con.execute("SELECT count(*) FROM points").fetchone()[0]
        con.execute(
            f"""
            COPY (
                SELECT 0::INTEGER AS id, 5::INTEGER AS cost_step,
                       i::INTEGER AS origin_idx,
                       ST_Point(0, 0)::GEOMETRY('OGC:CRS84') AS geometry
                FROM range({count}) t(i) ORDER BY i DESC
            ) TO '{engine}' (FORMAT PARQUET)
            """
        )
        return [(engine, type("M", (), {"path": str(engine)})())]

    monkeypatch.setattr(CatchmentAreaToolV2, "run", route)
    monkeypatch.setattr(CatchmentAreaToolV2, "cleanup", lambda self: None)
    try:
        out, _ = runner.process(params, tmp_path)
        described = con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{out}')"
        ).fetchall()
        names = [r[0] for r in described]
        select = ", ".join(f'"{n}"' for n in names)
        rows = con.execute(
            f"SELECT {select} FROM read_parquet('{out}') ORDER BY 3"
        ).fetchall()
    finally:
        con.close()
        runner._duckdb_con = None
    return [(r[0], r[1]) for r in described], rows


def _predicted(params: CatchmentAreaV2WindmillParams) -> list[tuple[str, str]]:
    return list(
        CatchmentAreaV2ToolRunner.predict_output_schema(
            {"starting_points": SCHEMA}, params.model_dump(mode="json")
        ).items()
    )


def _same_as_predicted(
    written: list[tuple[str, str]], params: CatchmentAreaV2WindmillParams
) -> None:
    """Names and order exactly; types where the run keeps them (the engine's
    own columns and the geometry are typed as the engine writes them)."""
    predicted = _predicted(params)
    assert [n for n, _ in predicted] == [n for n, _ in written]
    carried = {n for n, _ in written} - {"id", "cost_step", "geometry"}
    for (name, wanted), (_, got) in zip(predicted, written):
        if name in carried:
            assert got == wanted, name


def test_the_default_carries_the_reference_field_and_a_name_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(reference_field="stop_id", carry_starting_point_fields=True)
    written, rows = _run(tmp_path, monkeypatch, params)
    assert [n for n, _ in written] == [
        "id",
        "cost_step",
        "origin",
        "stop_id",
        "stop_name",
        "geometry",
    ]
    _same_as_predicted(written, params)
    # Each band carries the values of the point it came from.
    assert [(r[2], r[3], r[4]) for r in rows] == [
        ("S1", "S1", "Central"),
        ("S2", "S2", "it's North"),
        ("S3", "S3", "Harbour"),
    ]


def test_picked_fields_keep_their_own_names_and_types(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(
        reference_field="stop_id",
        carry_starting_point_fields=True,
        starting_point_fields=["capacity", "opened"],
    )
    written, rows = _run(tmp_path, monkeypatch, params)
    assert dict(written)["capacity"] == "DECIMAL(6,1)"
    assert dict(written)["opened"] == "DATE"
    _same_as_predicted(written, params)
    assert [(str(r[3]), str(r[4])) for r in rows] == [
        ("12.5", "2020-01-02"),
        ("None", "None"),
        ("3.0", "2021-05-06"),
    ]


def test_picked_fields_match_the_layer_regardless_of_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(
        carry_starting_point_fields=True,
        starting_point_fields=["STOP_NAME", "Capacity", "stop_id"],
    )
    written, rows = _run(tmp_path, monkeypatch, params)
    # The layer's spelling, not the picked one, in the result and the prediction.
    assert [n for n, _ in written] == [
        "id",
        "cost_step",
        "origin",
        "stop_name",
        "capacity",
        "stop_id",
        "geometry",
    ]
    _same_as_predicted(written, params)
    assert [(r[3], r[5]) for r in rows] == [
        ("Central", "S1"),
        ("it's North", "S2"),
        ("Harbour", "S3"),
    ]


def test_a_name_the_result_has_gets_the_suffix_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(
        carry_starting_point_fields=True,
        starting_point_fields=["id", "stop_name"],
    )
    written, _ = _run(tmp_path, monkeypatch, params)
    assert [n for n, _ in written] == [
        "id",
        "cost_step",
        "origin",
        "id_2",
        "stop_name",
        "geometry",
    ]
    _same_as_predicted(written, params)


def test_a_field_called_origin_is_numbered_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = {**SCHEMA, "origin": "VARCHAR", "cost_step": "INTEGER"}
    predicted = CatchmentAreaV2ToolRunner.predict_output_schema(
        {"starting_points": schema},
        _params(
            carry_starting_point_fields=True,
            starting_point_fields=["origin", "cost_step"],
        ).model_dump(mode="json"),
    )
    assert list(predicted) == [
        "id",
        "cost_step",
        "origin",
        "origin_2",
        "cost_step_2",
        "geometry",
    ]


def test_without_a_reference_field_the_default_is_the_name_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(carry_starting_point_fields=True)
    written, rows = _run(tmp_path, monkeypatch, params)
    assert [n for n, _ in written] == [
        "id",
        "cost_step",
        "origin",
        "stop_name",
        "geometry",
    ]
    _same_as_predicted(written, params)
    # The values come through without a reference field too: each band has the
    # name of its own point, and the origin is the point's number.
    assert [(r[2], r[3]) for r in rows] == [
        (1, "Central"),
        (2, "it's North"),
        (3, "Harbour"),
    ]


def test_picked_fields_carry_their_values_without_a_reference_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(
        carry_starting_point_fields=True,
        starting_point_fields=["stop_id", "capacity"],
    )
    _, rows = _run(tmp_path, monkeypatch, params)
    assert [(r[2], r[3], str(r[4])) for r in rows] == [
        (1, "S1", "12.5"),
        (2, "S2", "None"),
        (3, "S3", "3.0"),
    ]


def test_a_step_stored_without_the_setting_carries_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(reference_field="stop_id")
    assert "carry_starting_point_fields" not in params.model_fields_set
    written, _ = _run(tmp_path, monkeypatch, params)
    assert [n for n, _ in written] == ["id", "cost_step", "origin", "geometry"]
    _same_as_predicted(written, params)


def test_combined_shapes_have_no_origin_to_carry_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(shape_style="combined", carry_starting_point_fields=True)
    written, _ = _run(tmp_path, monkeypatch, params)
    assert [n for n, _ in written] == ["id", "cost_step", "geometry"]
    _same_as_predicted(written, params)


def test_map_clicks_have_no_fields_to_carry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(
        starting_points={"latitude": [48.1], "longitude": [11.5]},
        carry_starting_point_fields=True,
    )
    assert [n for n, _ in _predicted(params)] == [
        "id",
        "cost_step",
        "origin",
        "geometry",
    ]


def test_a_layer_without_a_point_keeps_the_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(
        reference_field="stop_id",
        carry_starting_point_fields=True,
        starting_point_fields=["capacity", "stop_name"],
    )
    written, rows = _run(tmp_path, monkeypatch, params, where="false")
    assert rows == []
    assert dict(written)["capacity"] == "DECIMAL(6,1)"
    _same_as_predicted(written, params)


def test_the_form_starts_new_steps_with_the_fields_carried() -> None:
    props = CatchmentAreaV2WindmillParams.model_json_schema()["properties"]
    assert props["carry_starting_point_fields"]["default"] is True
    assert _params().carry_starting_point_fields is False


@pytest.mark.parametrize(
    ("columns", "expected"),
    [
        ({"id": "INTEGER", "name": "VARCHAR"}, "name"),
        ({"stop_name": "VARCHAR", "Title": "VARCHAR"}, "Title"),
        ({"stop_name": "VARCHAR", "city_name": "VARCHAR"}, "stop_name"),
        ({"name": "INTEGER", "x": "VARCHAR"}, None),
        ({"id": "INTEGER"}, None),
    ],
)
def test_name_like_field(columns: dict[str, str], expected: str | None) -> None:
    assert name_like_field(columns) == expected


def test_carried_start_fields_never_take_geometry_or_nested_types() -> None:
    columns = {**SCHEMA, "tags": "VARCHAR[]", "meta": "STRUCT(a INTEGER)"}
    picked = ["geometry", "tags", "meta", "missing", "capacity", "capacity"]
    assert carried_start_fields(columns, None, True, picked) == [
        ("capacity", "DECIMAL(6,1)")
    ]
    assert carried_start_fields(columns, "stop_id", False, picked) == []
