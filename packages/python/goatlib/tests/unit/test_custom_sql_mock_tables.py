"""The mock tables of ``CustomSqlToolRunner.predict_output_schema``: identifiers
are quoted, column types cannot carry a statement, and the connection runs
without file access and stops a query that takes too long."""

import time
from pathlib import Path

from goatlib.tools.custom_sql import CustomSqlToolRunner

ONE = {"input_layer_1_id": {"id": "VARCHAR", "geometry": "GEOMETRY", "name": "VARCHAR"}}


def predict(sql: str, inputs: dict | None = None) -> dict[str, str]:
    return CustomSqlToolRunner.predict_output_schema(
        ONE if inputs is None else inputs, {"sql_query": sql}
    )


def test_the_prediction_gives_the_columns_of_a_query() -> None:
    assert predict("SELECT id, name FROM input_1") == {
        "id": "VARCHAR",
        "name": "VARCHAR",
    }


def test_a_column_name_cannot_carry_a_second_statement(tmp_path: Path) -> None:
    target = tmp_path / "pwn.txt"
    evil = f'a" VARCHAR); COPY (SELECT 42) TO \'{target}\'; CREATE TABLE "z" ("b'
    inputs = {"input_layer_1_id": {evil: "VARCHAR", "geometry": "GEOMETRY"}}

    predicted = predict("SELECT * FROM input_1", inputs)

    assert not target.exists()
    assert evil in predicted


def test_a_column_type_cannot_carry_a_second_statement(tmp_path: Path) -> None:
    target = tmp_path / "pwn2.txt"
    inputs = {"input_layer_1_id": {"a": f"INT); COPY (SELECT 1) TO '{target}'; --"}}

    predicted = predict("SELECT a FROM input_1", inputs)

    assert not target.exists()
    assert predicted == {"a": "VARCHAR"}


def test_a_query_cannot_read_or_write_files(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    assert predict("SELECT * FROM read_csv('/etc/passwd')") == {}
    assert predict(f"COPY (SELECT 1) TO '{target}'") == {}
    assert not target.exists()


def test_an_expensive_query_is_stopped() -> None:
    # The first prediction installs spatial, which a fresh CI runner
    # downloads: the time measured is the interrupt's alone.
    predict("SELECT 1 AS warm FROM input_1")
    started = time.monotonic()

    predicted = predict("SELECT sha256(repeat('a', 900000000)) FROM input_1")

    assert predicted == {}
    assert time.monotonic() - started < 8
