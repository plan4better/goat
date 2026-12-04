"""Custom SQL tool for Windmill.

Allows users to execute custom SQL SELECT queries against workflow layers
and project/catalog layers, producing a new output table/layer.

Layers are loaded as named DuckDB views using fixed aliases:
- input_1, input_2, input_3: from connected workflow inputs
- User-defined aliases: from additional project/catalog layers

Security: Only SELECT statements (and WITH/CTEs) are allowed.
DDL/DML statements are rejected.
"""

import logging
import re
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Self

import duckdb
from pydantic import ConfigDict, Field

from goatlib.analysis.schemas.ui import (
    SECTION_OUTPUT,
    SECTION_RESULT,
    UISection,
    ui_field,
    ui_sections,
)
from goatlib.io.config import parquet_copy_options
from goatlib.models.io import DatasetMetadata
from goatlib.tools.base import BaseToolRunner
from goatlib.tools.schemas import ToolInputBase
from goatlib.utils.container_memory import JOB_WORK_MEMORY_SHARE, set_memory_share
from goatlib.utils.sql_validation import validate_sql_query

logger = logging.getLogger(__name__)

#: The aliases a step's connected inputs have in its SQL.
INPUT_ALIASES = ("input_1", "input_2", "input_3")
#: The most characters of DuckDB's message a check reports.
_MAX_ERROR_CHARS = 400
_MISSING_TABLE = re.compile(r'Table with name "?(\w+)"? does not exist')
_ALIAS = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
#: A column type a mock table takes; any other text becomes VARCHAR, so a type
#: string can never carry a second statement.
_COLUMN_TYPE = re.compile(r"[a-zA-Z0-9_ ()\[\],]+")
#: What a check or a prediction may spend on its mock tables.
CHECK_SECONDS = 2.0
CHECK_MEMORY = "256MB"


def _quoted(name: str) -> str:
    """``name`` as one DuckDB identifier, quotes doubled."""
    return '"' + name.replace('"', '""') + '"'


@contextmanager
def _mock_connection(
    seconds: float = CHECK_SECONDS,
) -> Iterator[tuple[duckdb.DuckDBPyConnection, bool]]:
    """An in-memory connection for mock tables and a query that is never
    run on data: spatial loaded when it can be, then no file or network
    access, one thread, a small memory limit, the configuration locked, and
    an interrupt after ``seconds``. Yields the connection and whether spatial
    is there."""
    con = duckdb.connect()
    set_memory_share(con, JOB_WORK_MEMORY_SHARE)
    timer = threading.Timer(seconds, con.interrupt)
    try:
        has_spatial = True
        try:
            con.execute("INSTALL spatial; LOAD spatial;")
            con.execute("SELECT ST_Point(0, 0)")
        except Exception:
            has_spatial = False
            logger.debug("Spatial extension not available for the mock tables")
        con.execute("SET threads=1")
        con.execute(f"SET memory_limit='{CHECK_MEMORY}'")
        con.execute("SET enable_external_access=false")
        con.execute("SET lock_configuration=true")
        timer.start()
        yield con, has_spatial
    finally:
        timer.cancel()
        con.close()


def _create_mock_tables(
    con: duckdb.DuckDBPyConnection,
    tables: Mapping[str, Mapping[str, str] | None],
    has_spatial: bool,
) -> None:
    """One table per alias with the given columns (name -> type), every
    identifier quoted; a table without columns gets a placeholder."""
    for alias, columns in tables.items():
        if not _ALIAS.fullmatch(alias):
            raise ValueError(f"Invalid table alias '{alias}'")
        defs = []
        for name, col_type in (columns or {}).items():
            if "GEOMETRY" in col_type.upper():
                kind = "GEOMETRY" if has_spatial else "BLOB"
            elif _COLUMN_TYPE.fullmatch(col_type):
                kind = col_type
            else:
                kind = "VARCHAR"
            defs.append(f"{_quoted(name)} {kind}")
        con.execute(
            f"CREATE TABLE {_quoted(alias)} ({', '.join(defs) or '_placeholder INTEGER'})"
        )


def _plain_message(error: duckdb.Error) -> str:
    """DuckDB's message without its error class and the echo of the query:
    the first paragraph, plus the candidate columns or functions it names."""
    text = str(error)
    text = re.sub(r"^\w+ Error:\s*", "", text)
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    kept = [p for p in paragraphs if not p.startswith("LINE ")]
    message = " ".join((kept[0] if kept else text).split())
    return message[:_MAX_ERROR_CHARS]


class CustomSqlToolParams(ToolInputBase):
    """Parameters for custom SQL tool.

    The 3 input layer fields are optional — users connect 0-3 upstream nodes.
    Additional layers can be added from project/catalog for more complex queries.
    """

    model_config = ConfigDict(
        json_schema_extra=ui_sections(
            UISection(
                id="input",
                order=1,
                icon="layers",
            ),
            UISection(
                id="sql",
                order=2,
                icon="table",
            ),
            SECTION_RESULT,
            SECTION_OUTPUT,
        )
    )

    # Connected workflow inputs (0-3 optional layer-selector handles)
    # Custom SQL accepts both vector (spatial) and table (non-spatial) data
    input_layer_1_id: str | None = Field(
        None,
        description="First input layer (connected from workflow)",
        json_schema_extra=ui_field(
            section="input",
            field_order=1,
            widget="layer-selector",
            label_key="input_layer_1",
            widget_options={"data_types": ["vector", "table"]},
        ),
    )
    input_layer_1_filter: dict[str, Any] | None = Field(
        None,
        description="CQL2-JSON filter for first input layer",
        json_schema_extra=ui_field(section="input", field_order=2, hidden=True),
    )
    input_layer_2_id: str | None = Field(
        None,
        description="Second input layer (connected from workflow)",
        json_schema_extra=ui_field(
            section="input",
            field_order=3,
            widget="layer-selector",
            label_key="input_layer_2",
            widget_options={"data_types": ["vector", "table"]},
        ),
    )
    input_layer_2_filter: dict[str, Any] | None = Field(
        None,
        description="CQL2-JSON filter for second input layer",
        json_schema_extra=ui_field(section="input", field_order=4, hidden=True),
    )
    input_layer_3_id: str | None = Field(
        None,
        description="Third input layer (connected from workflow)",
        json_schema_extra=ui_field(
            section="input",
            field_order=5,
            widget="layer-selector",
            label_key="input_layer_3",
            widget_options={"data_types": ["vector", "table"]},
        ),
    )
    input_layer_3_filter: dict[str, Any] | None = Field(
        None,
        description="CQL2-JSON filter for third input layer",
        json_schema_extra=ui_field(section="input", field_order=6, hidden=True),
    )

    # The SQL query
    sql_query: str = Field(
        "",
        description="SQL SELECT statement to execute against the input layers",
        json_schema_extra=ui_field(
            section="sql",
            field_order=1,
            label_key="sql_query",
        ),
    )

    # Additional layers from project/catalog (not connected via edges)
    additional_layers: list[dict[str, Any]] | None = Field(
        None,
        description="Additional layers from project/catalog: [{layerId, alias, layerName}]",
        json_schema_extra=ui_field(section="sql", field_order=2, hidden=True),
    )

    # Override result_layer_name default
    result_layer_name: str | None = Field(
        "Custom SQL",
        description="Name for the result layer.",
        json_schema_extra=ui_field(
            section="result",
            field_order=1,
            label_key="result_layer_name",
        ),
    )


class CustomSqlToolRunner(BaseToolRunner[CustomSqlToolParams]):
    """Custom SQL tool runner for Windmill.

    Loads input layers as DuckDB views and executes a user-provided
    SELECT statement, writing the result to a new layer.
    """

    tool_class = None  # type: ignore[assignment]
    output_geometry_type = None  # Dynamic — depends on SQL output
    default_output_name = "Custom SQL"

    @classmethod
    def _resolve_input_alias(
        cls: type["CustomSqlToolRunner"], input_key: str, index: int
    ) -> str:
        """Map an input schema key to the table alias used in SQL queries.

        Handles both correct keys (input_layer_1_id) and fallback keys
        (input, input_layer_id) that may occur when edge handles aren't
        fully resolved yet.
        """
        # Exact mapping for known keys
        alias_mapping = {
            "input_layer_1_id": "input_1",
            "input_layer_2_id": "input_2",
            "input_layer_3_id": "input_3",
        }
        if input_key in alias_mapping:
            return alias_mapping[input_key]

        # Fallback: if the key is already a valid alias, use it directly
        if input_key.startswith("input_") and input_key[-1].isdigit():
            return input_key

        # Last resort: derive alias from position (0-based index → input_1, etc.)
        return f"input_{index + 1}"

    @classmethod
    def predict_output_schema(
        cls,
        input_schemas: dict[str, dict[str, str]],
        params: dict[str, Any],
    ) -> dict[str, str]:
        """Predict output schema by executing SQL with LIMIT 0.

        Creates in-memory DuckDB tables from input schemas and runs the
        user's SQL with LIMIT 0 to determine output column types.
        """
        sql_query = params.get("sql_query", "")
        if not sql_query or not sql_query.strip():
            # No SQL yet, return empty schema
            return {}

        # Substitute workflow variable templates ({{@var_name}}) with a
        # neutral placeholder so DuckDB can parse the SQL. We only care
        # about column names/types, not actual values, so 1 is safe.
        sql_query = re.sub(r"\{\{@\w+\}\}", "1", sql_query)

        try:
            validate_sql_query(sql_query)
        except ValueError:
            return {}

        try:
            with _mock_connection() as (con, has_spatial):
                # The inputs by the alias the runner gives them (numbered from 1).
                _create_mock_tables(
                    con, cls._compact_inputs(input_schemas), has_spatial
                )
                # Execute the user's SQL with LIMIT 0 to get column types
                limited_sql = f"SELECT * FROM ({sql_query}) _pred LIMIT 0"
                result = con.execute(limited_sql)

                # Extract column names and types from the result description
                columns: dict[str, str] = {}
                if result.description:
                    for col_desc in result.description:
                        col_name = col_desc[0]
                        # DuckDB returns Python type objects in description[1]
                        # We need the actual DuckDB type string
                        columns[col_name] = "VARCHAR"  # Default

                    # Get actual types via DESCRIBE
                    describe_result = con.execute(
                        f"DESCRIBE SELECT * FROM ({sql_query}) _pred LIMIT 0"
                    )
                    for row in describe_result.fetchall():
                        col_name, col_type = row[0], row[1]
                        columns[col_name] = col_type

                return columns

        except Exception as e:
            logger.warning(f"Schema prediction failed for custom SQL: {e}")
            return {}

    @classmethod
    def check_query(
        cls: type["CustomSqlToolRunner"],
        input_schemas: Mapping[str, Mapping[str, str] | None],
        sql_query: str,
        extra_aliases: Iterable[str] = (),
    ) -> str | None:
        """What is wrong with a query before it runs, in DuckDB's words; None
        when nothing is, when it cannot be told, or when the query is empty
        (an unfilled step is the editor's to complete).

        ``input_schemas`` maps each connected input (as ``predict_output_schema``
        takes them) to its columns, or to None while they are not known.
        ``extra_aliases`` are the additional layers a step reads (editor
        workflows only): the query may read them, and neither their tables nor
        any column is judged while there are some. The query must be a single
        SELECT that reads only ``input_1`` to ``input_3`` and those aliases
        (``validate_sql_query``), and bind against the mock tables the columns
        make, the way ``predict_output_schema`` runs it. Only what the
        columns' names decide is reported: a syntax error, a table or function
        that does not exist, a column the inputs do not have (only when every
        input's columns are known), a column missing from the GROUP BY. The
        mock tables know only names, so an error that depends on a column's
        type (``No function matches``) is left to the run. ``{{@name}}``
        variables stand in as the number 1. The check runs on a locked
        connection without file access, and stops after ``CHECK_SECONDS``
        (then nothing is judged).
        """
        if not sql_query or not sql_query.strip():
            return None
        sql_query = re.sub(r"\{\{@\w+\}\}", "1", sql_query)
        extras = [alias for alias in extra_aliases if _ALIAS.fullmatch(alias)]
        try:
            validate_sql_query(sql_query, [*INPUT_ALIASES, *extras])
        except ValueError as exc:
            return str(exc)

        compact = cls._compact_inputs(input_schemas)
        columns_known = not extras and all(
            columns is not None for columns in compact.values()
        )
        tables: dict[str, Mapping[str, str] | None] = {
            **{alias: None for alias in extras},
            **compact,
        }
        try:
            with _mock_connection() as (con, has_spatial):
                try:
                    _create_mock_tables(con, tables, has_spatial)
                except (duckdb.Error, ValueError):
                    # Inputs the mock tables cannot be made of: nothing to judge.
                    return None
                try:
                    con.execute(f"SELECT * FROM ({sql_query}) _check LIMIT 0")
                except duckdb.ParserException as exc:
                    return _plain_message(exc)
                except duckdb.CatalogException as exc:
                    missing = _MISSING_TABLE.search(str(exc))
                    if missing:
                        alias = missing.group(1)
                        if alias in INPUT_ALIASES:
                            return (
                                f"The query reads {alias}, but no layer is connected "
                                f"to it. Connected: {', '.join(compact) or 'nothing'}."
                            )
                        return _plain_message(exc)
                    # Spatial functions only exist with the extension.
                    return _plain_message(exc) if has_spatial else None
                except duckdb.BinderException as exc:
                    text = str(exc)
                    if "must appear in the GROUP BY" in text:
                        return _plain_message(exc)
                    column_error = (
                        "not found in FROM clause" in text
                        or "Ambiguous reference" in text
                        or re.search(r'Referenced table ".*" not found', text)
                    )
                    if column_error and columns_known:
                        return _plain_message(exc)
                    return None
                except duckdb.Error:
                    # Also an interrupt: a query that takes too long is not judged.
                    return None
        except Exception:
            logger.warning("Checking a custom SQL query failed", exc_info=True)
        return None

    @classmethod
    def _compact_inputs(
        cls: type["CustomSqlToolRunner"],
        input_schemas: Mapping[str, Mapping[str, str] | None],
    ) -> dict[str, Mapping[str, str] | None]:
        """The inputs by the alias the SQL sees: the workflow runner numbers
        the connected inputs from 1 in handle order, so a step with only
        ``input_layer_2_id`` connected reads it as ``input_1``."""
        numbered = sorted(
            key
            for key in input_schemas
            if key.startswith("input_layer_") and key.endswith("_id")
        )
        others = [key for key in input_schemas if key not in numbered]
        aliases = {key: f"input_{index}" for index, key in enumerate(numbered, 1)}
        aliases.update(
            {key: cls._resolve_input_alias(key, i) for i, key in enumerate(others)}
        )
        return {aliases[key]: input_schemas[key] for key in input_schemas}

    def _register_layer_as_view(
        self: Self,
        con: duckdb.DuckDBPyConnection,
        alias: str,
        parquet_path: str,
    ) -> None:
        """Register a parquet file as a named view in DuckDB.

        Args:
            con: DuckDB connection
            alias: Table alias (e.g., "input_1", "buildings")
            parquet_path: Path to the parquet file
        """
        # Sanitize alias to prevent SQL injection (only allow alphanumeric + underscore)
        if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", alias):
            raise ValueError(
                f"Invalid table alias '{alias}': must contain only letters, "
                f"numbers, and underscores, and start with a letter or underscore"
            )

        # DuckDB writes no GeoParquet metadata for an empty table, so an empty
        # input (e.g. an intermediate workflow result without rows) reads back
        # with its geometry as WKB BLOB and spatial functions on it fail to
        # bind. Restore the geometry type.
        columns = con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{parquet_path}')"
        ).fetchall()
        select = "*"
        if any(c[0] == "geometry" and str(c[1]).upper() == "BLOB" for c in columns):
            select = '* REPLACE (ST_GeomFromWKB("geometry") AS "geometry")'

        con.execute(
            f'CREATE VIEW "{alias}" AS SELECT {select} '
            f"FROM read_parquet('{parquet_path}')"
        )
        logger.info(f"Registered view '{alias}' from {parquet_path}")

    def process(
        self: Self, params: CustomSqlToolParams, temp_dir: Path
    ) -> tuple[Path, DatasetMetadata]:
        """Execute the custom SQL query against input layers.

        1. Validate the SQL query
        2. Export and register each input layer as a DuckDB view
        3. Execute the user's SELECT statement
        4. Write result to parquet
        """
        # Step 1: Validate SQL: it may read only the inputs registered below
        aliases = {"input_1", "input_2", "input_3"} | {
            str(layer.get("alias"))
            for layer in params.additional_layers or []
            if isinstance(layer, dict) and layer.get("alias")
        }
        validate_sql_query(params.sql_query, aliases)

        # Create a fresh in-memory DuckDB for isolated execution
        con = duckdb.connect()
        set_memory_share(con, JOB_WORK_MEMORY_SHARE)
        try:
            con.execute("INSTALL spatial; LOAD spatial;")

            # Step 2: Register connected inputs as views
            layer_inputs = [
                ("input_1", params.input_layer_1_id, params.input_layer_1_filter),
                ("input_2", params.input_layer_2_id, params.input_layer_2_filter),
                ("input_3", params.input_layer_3_id, params.input_layer_3_filter),
            ]

            for alias, layer_id, layer_filter in layer_inputs:
                if not layer_id:
                    continue

                parquet_path = self.export_layer_to_parquet(
                    layer_id=layer_id,
                    user_id=params.user_id,
                    cql_filter=layer_filter,
                )
                self._register_layer_as_view(con, alias, parquet_path)

            # Step 3: Register additional layers
            if params.additional_layers:
                for layer_info in params.additional_layers:
                    layer_id = layer_info.get("layerId")
                    alias = layer_info.get("alias")
                    if not layer_id or not alias:
                        continue

                    parquet_path = self.export_layer_to_parquet(
                        layer_id=layer_id,
                        user_id=params.user_id,
                    )
                    self._register_layer_as_view(con, alias, parquet_path)

            # Step 4: Execute the user's SQL query
            logger.info(f"Executing custom SQL: {params.sql_query[:200]}...")
            output_path = temp_dir / "output.parquet"

            con.execute(
                f"COPY ({params.sql_query}) TO '{output_path}' "
                f"{parquet_copy_options('COMPRESSION ZSTD')}"
            )

            logger.info(f"Custom SQL result written to {output_path}")

            # Detect geometry to choose source_type
            has_geometry = False
            try:
                col_info = con.execute(
                    f"DESCRIBE SELECT * FROM read_parquet('{output_path}') LIMIT 0"
                ).fetchall()
                has_geometry = any("GEOMETRY" in row[1].upper() for row in col_info)
            except Exception:
                pass

            metadata = DatasetMetadata(
                path=str(output_path),
                source_type="vector" if has_geometry else "tabular",
            )

            return output_path, metadata

        finally:
            con.close()


def main(params: CustomSqlToolParams) -> dict:
    """Windmill entry point for custom SQL tool.

    Args:
        params: Parameters matching CustomSqlToolParams schema

    Returns:
        Dict with output layer metadata
    """
    runner = CustomSqlToolRunner()
    runner.init_from_env()

    try:
        return runner.run(params)
    finally:
        runner.cleanup()
