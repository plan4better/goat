"""``CustomSqlToolRunner.check_query``: what is wrong with a query before it
runs, without false errors from what the mock tables cannot know."""

import time
from pathlib import Path

import duckdb
import pytest
from goatlib.tools.custom_sql import CustomSqlToolRunner

COLUMNS = {
    "id": "VARCHAR",
    "geometry": "GEOMETRY",
    "name": "VARCHAR",
    "pupils": "VARCHAR",
}
ONE = {"input_layer_1_id": COLUMNS}


def check(sql: str, inputs: dict | None = None) -> str | None:
    return CustomSqlToolRunner.check_query(ONE if inputs is None else inputs, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id, ST_Area(geometry) AS area FROM input_1",
        "SELECT *, NTILE(5) OVER (ORDER BY pupils) AS q FROM input_1",
        "SELECT id, CASE WHEN pupils > {{@limit}} THEN 1 ELSE 0 END AS s FROM input_1",
        "SELECT pupils + pupils AS twice FROM input_1",
        "WITH s AS (SELECT * FROM input_1) SELECT id FROM s",
    ],
)
def test_a_query_that_binds_passes(sql: str) -> None:
    assert check(sql) is None


def test_the_error_is_duckdbs_in_plain_words() -> None:
    message = check("SELECT students FROM input_1")
    assert message is not None
    assert message.startswith('Referenced column "students" not found')
    assert "LINE 1" not in message and "Binder Error" not in message


def test_an_empty_query_is_not_judged() -> None:
    assert check("  ") is None


def test_a_table_outside_the_inputs_is_refused() -> None:
    assert check("SELECT * FROM schools") is not None
    assert check("SELECT * FROM read_parquet('x.parquet')") is not None


def test_columns_are_not_judged_while_an_input_is_unknown() -> None:
    assert check("SELECT students FROM input_1", {"input_layer_1_id": None}) is None


def test_an_input_nothing_feeds() -> None:
    message = check("SELECT * FROM input_3")
    assert message is not None and "input_3" in message


def test_a_lone_input_is_input_1_whatever_its_handle() -> None:
    assert check("SELECT id FROM input_1", {"input_layer_3_id": COLUMNS}) is None


def test_a_column_missing_from_the_group_by() -> None:
    message = check("SELECT name, count(*) FROM input_1")
    assert message is not None and "GROUP BY" in message


def test_the_prediction_numbers_the_inputs_like_the_runner() -> None:
    """A lone input_layer_2_id is input_1 in the run, so it is in the prediction."""
    sql = "SELECT id, name FROM input_1"

    predicted = CustomSqlToolRunner.predict_output_schema(
        {"input_layer_2_id": COLUMNS}, {"sql_query": sql}
    )

    assert list(predicted) == ["id", "name"]
    both = CustomSqlToolRunner.predict_output_schema(
        {"input_layer_3_id": {"x": "INTEGER"}, "input_layer_1_id": COLUMNS},
        {"sql_query": "SELECT id, x FROM input_1 CROSS JOIN input_2"},
    )
    assert list(both) == ["id", "x"]


def test_an_additional_layer_may_be_read_and_none_of_its_columns_is_judged() -> None:
    sql = "SELECT input_1.*, buildings.height FROM input_1 JOIN buildings ON true"

    assert CustomSqlToolRunner.check_query(ONE, sql, ["buildings"]) is None
    assert (
        CustomSqlToolRunner.check_query(ONE, "SELECT nope FROM input_1", ["b"]) is None
    )
    assert check(sql) is not None  # without the alias it is an unknown table


def test_a_syntax_error_is_still_reported_with_additional_layers() -> None:
    assert CustomSqlToolRunner.check_query(ONE, "SELECT id frm input_1", ["b"])


def test_a_column_name_cannot_carry_a_second_statement(tmp_path: Path) -> None:
    target = tmp_path / "pwn.txt"
    evil = f'a" VARCHAR); COPY (SELECT 42) TO \'{target}\'; CREATE TABLE "z" ("b'
    inputs = {"input_layer_1_id": {evil: "VARCHAR", "geometry": "GEOMETRY"}}

    CustomSqlToolRunner.check_query(inputs, "SELECT * FROM input_1")
    predicted = CustomSqlToolRunner.predict_output_schema(
        inputs, {"sql_query": "SELECT * FROM input_1"}
    )

    assert not target.exists()
    assert evil in predicted


def test_a_column_type_cannot_carry_a_second_statement(tmp_path: Path) -> None:
    target = tmp_path / "pwn2.txt"
    inputs = {"input_layer_1_id": {"a": f"INT); COPY (SELECT 1) TO '{target}'; --"}}

    CustomSqlToolRunner.check_query(inputs, "SELECT a FROM input_1")

    assert not target.exists()


def test_a_query_cannot_read_or_write_files(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    # Refused by validation, and by the connection if validation were passed.
    assert CustomSqlToolRunner.check_query(ONE, "SELECT * FROM read_csv('/etc/passwd')")
    assert not target.exists()


def _unit_seconds() -> float:
    """What this machine takes to compute ``sha256(repeat('a', 100000000))``
    once. The check of the 900 MB one below costs about three of these with
    its interrupt (DuckDB stops between the passes that fold the constant)
    and about nine and a half without it, on any CPU: a bound in seconds held
    on a laptop and failed on a busy CI runner (14 s)."""
    con = duckdb.connect()
    con.execute("SET threads=1")
    started = time.monotonic()
    con.execute("SELECT sha256(repeat('a', 100000000))").fetchall()
    con.close()
    return time.monotonic() - started


def test_an_expensive_query_is_stopped_and_not_judged() -> None:
    # The first check installs spatial, which a fresh CI runner downloads: the
    # time measured is the interrupt's alone.
    check("SELECT 1 AS warm FROM input_1")
    unit = _unit_seconds()
    started = time.monotonic()

    message = check("SELECT sha256(repeat('a', 900000000)) FROM input_1")

    assert message is None
    # Stopped: well under the nine and a half units it costs uninterrupted.
    assert time.monotonic() - started < 6 * unit
