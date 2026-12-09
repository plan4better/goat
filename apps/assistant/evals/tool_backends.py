"""Tool steps of a workflow run, computed with goatlib's own tools.

A run of a saved workflow in the stand-ins (``backends._run_routes``) computes
the tools that keep or combine features with the code processes runs: clip,
intersection, difference, buffer, centroid, union, dissolve, join and merge.
Each step's arguments are built by the workflow runner's own
``tool_arguments`` and ``add_run_context`` and validated by the tool's
parameter model, and its runner's own ``process`` runs them, so the settings
mean what they mean in production. Only the export of a layer is replaced: the
inputs are written as GeoParquet from the fixture layers (or an earlier step's
rows) into a temporary directory, as the real export writes a layer's file.
The output is read back as a table (``sql_backends.Table``), which the next
step, a custom SQL step or the export after it takes.

A step whose input no stand-in computes (a catchment, a heatmap) is not
computed here; the run saves the fixed result for it.
"""

import importlib
import inspect
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import duckdb
from goatlib.analysis.schemas.catchment_area_v2 import DEFAULT_SPEED_KMH
from goatlib.tools.base import BaseToolRunner
from goatlib.tools.registry import get_tool
from goatlib.tools.workflow_arguments import PLACEHOLDER_ID
from goatlib.tools.workflow_runner import (
    add_run_context,
    passed_on_step,
    substitute_variables_in_config,
    tool_arguments,
    variable_map,
)
from pydantic import ValidationError

from evals.sql_backends import Table, _create_input, fetch_table

#: The tools a run computes.
COMPUTED = frozenset(
    {
        "clip",
        "intersection",
        "difference",
        "buffer",
        "centroid",
        "union",
        "dissolve",
        "join",
        "merge",
        "aggregate_points",
        "aggregate_polygon",
    }
)
#: Drawn, not routed (``_catchment``), and only for a SQL step that reads it:
#: a catchment's own export and an aggregation of it keep RESULT_LAYER, whose
#: numbers the tasks' answers are graded on.
DRAWN_FOR_SQL = frozenset({"catchment_area_v2"})
#: Speed of a mode without one in goatlib's table (car follows maxspeed there).
_CAR_KMH = 40.0
_GEOMETRY_NAMES = ("geometry", "geom")
_GEOMETRY_KINDS = {"POINT": "point", "LINESTRING": "line", "POLYGON": "polygon"}


def _runner_class(process_id: str) -> type[BaseToolRunner[Any]] | None:
    tool = get_tool(process_id)
    if tool is None:
        return None
    module = importlib.import_module(tool.module_path)
    for _, found in inspect.getmembers(module, inspect.isclass):
        if (
            issubclass(found, BaseToolRunner)
            and found.__module__ == module.__name__
            and not inspect.isabstract(found)
        ):
            return found
    return None


def _temp_id(node_id: str) -> str:
    """The shape a run's temp layer ids have, as the check's placeholders."""
    return f"{PLACEHOLDER_ID}:{node_id}:{PLACEHOLDER_ID}"


def _geometry_kind(con: duckdb.DuckDBPyConnection, relation: str, column: str) -> str:
    row = con.execute(
        f'SELECT ST_GeometryType("{column}")::VARCHAR FROM {relation} '
        f'WHERE "{column}" IS NOT NULL LIMIT 1'
    ).fetchone()
    kind = str(row[0]) if row else ""
    return _GEOMETRY_KINDS.get(kind.removeprefix("MULTI"), "")


def _read_output(path: Path, fallback: str) -> Table:
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial")
        relation = f"read_parquet('{path}')"
        described = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
        # A geometry the tool wrote as WKB (GeoParquet) reads as a blob.
        blobs = [
            str(r[0])
            for r in described
            if str(r[0]) in _GEOMETRY_NAMES and str(r[1]) == "BLOB"
        ]
        if blobs:
            replaced = ", ".join(f'ST_GeomFromWKB("{n}") AS "{n}"' for n in blobs)
            relation = f"(SELECT * REPLACE ({replaced}) FROM {relation}) _o"
            described = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
        # Geometry, a bounding box struct and the engine's id are not fields.
        types = {
            str(row[0]): str(row[1])
            for row in described
            if str(row[0]) not in ("id", "bbox")
            and not str(row[1]).startswith("STRUCT")
        }
        column = next((n for n, t in types.items() if t.startswith("GEOMETRY")), None)
        kind = _geometry_kind(con, relation, column) if column else ""
        table = fetch_table(con, relation, types, column, kind or fallback)
    finally:
        con.close()
    return table


def _catchment(config: Mapping[str, Any], start: Table) -> Table:
    """A catchment as the stand-in draws it, with no street network to route
    on: rings around the start points as the crow flies, at the mode's
    default speed (goatlib's ``DEFAULT_SPEED_KMH``), one per step, each with
    the ``cost_step`` (its minutes) the real tool writes. Plausible shapes, so
    a step after it (a share of parcels covered, the residents within a band)
    reads areas that fit the question; never the routed answer."""
    mode = str(config.get("routing_mode") or "walking")
    speed = float(config.get("speed") or DEFAULT_SPEED_KMH.get(mode, _CAR_KMH))
    minutes = float(config.get("max_cost") or 15)
    steps = max(1, int(config.get("steps") or 3))
    rings = config.get("polygon_difference", True) is not False
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial")
        _create_input(con, "start", start)
        # Metres in a metric projection of the fixture area (UTM 33, Leipzig).
        disks = " UNION ALL ".join(
            f"SELECT {k} AS id, {round(minutes * k / steps)} AS cost_step, "
            "ST_Transform(ST_Union_Agg(ST_Buffer(ST_Transform(geometry, "
            "'EPSG:4326', 'EPSG:25833', always_xy := true), "
            f"{speed * 1000 * minutes * k / steps / 60})), 'EPSG:25833', "
            "'EPSG:4326', always_xy := true) AS geometry FROM start"
            for k in range(1, steps + 1)
        )
        con.execute(f"CREATE TABLE disks AS {disks}")
        relation = (
            "(SELECT d.id, d.cost_step, CASE WHEN p.geometry IS NULL THEN d.geometry "
            "ELSE ST_Difference(d.geometry, p.geometry) END AS geometry "
            "FROM disks d LEFT JOIN disks p ON p.id = d.id - 1) _c"
            if rings
            else "disks"
        )
        return fetch_table(
            con,
            relation,
            {"id": "INTEGER", "cost_step": "INTEGER"},
            "geometry",
            "polygon",
        )
    finally:
        con.close()


def drawn_catchment(
    node: Mapping[str, Any],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    variables: list[dict[str, Any]],
    table_of: Callable[[str], Table | None],
) -> Table | None:
    """The catchment of ``node`` drawn from its start points (``_catchment``),
    with the workflow's variables in its settings as a run resolves them;
    None when the start points are not computed here."""
    into = [e for e in edges if str(e.get("target")) == str(node["id"])]
    edge = next(
        (e for e in into if e.get("targetHandle") == "starting_points"),
        into[0] if into else None,
    )
    source = next((n for n in nodes if edge and n["id"] == edge.get("source")), None)
    delivered = passed_on_step(source, edges, nodes) if source else None
    start = table_of(str(delivered["id"])) if delivered else None
    config = dict((node.get("data") or {}).get("config") or {})
    if var_map := variable_map(variables):
        config = substitute_variables_in_config(config, var_map)
    return _catchment(config, start) if start is not None else None


def run_tool(
    node: Mapping[str, Any],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    variables: list[dict[str, Any]],
    table_of: Callable[[str], Table | None],
) -> Table | None:
    """The result of one tool step, None when an input is not computed here
    (``table_of`` gives the table a step delivers, or None). Raises
    ``ValueError`` with the reason when the tool refuses its settings or its
    run fails, as a run's job would fail."""
    data = node.get("data") or {}
    process_id = str(data.get("processId") or "")
    runner_class = _runner_class(process_id)
    tool = get_tool(process_id)
    if runner_class is None or tool is None:
        return None
    tables: dict[str, Table] = {}
    for edge in edges:
        if str(edge.get("target")) != str(node["id"]):
            continue
        source = next((n for n in nodes if n["id"] == edge.get("source")), None)
        delivered = passed_on_step(source, edges, nodes) if source else None
        table = table_of(str(delivered["id"])) if delivered else None
        if delivered is None or table is None:
            return None
        tables[_temp_id(str(delivered["id"]))] = table

    def layer_for(source_node: dict[str, Any]) -> str | None:
        delivered = passed_on_step(source_node, edges, nodes) or source_node
        return _temp_id(str(delivered["id"]))

    arguments = add_run_context(
        tool_arguments(dict(node), edges, nodes, variables, layer_for),
        dict(node),
        user_id=PLACEHOLDER_ID,
        project_id=PLACEHOLDER_ID,
        folder_id=PLACEHOLDER_ID,
        workflow_id=PLACEHOLDER_ID,
    )
    arguments = {key: value for key, value in arguments.items() if value is not None}
    try:
        params = tool.get_params_class()(**arguments)
    except ValidationError as error:
        raise ValueError(
            "; ".join(
                f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
                for problem in error.errors(include_url=False)
            )
        ) from error

    with tempfile.TemporaryDirectory(prefix="eval-tool-") as directory:
        work = Path(directory)
        written: dict[str, str] = {}

        def export_layer(
            layer_id: str, user_id: str, cql_filter: dict[str, Any] | None = None
        ) -> str:
            # The filter of a dataset step is applied to the table already.
            if layer_id not in written:
                path = work / f"input_{len(written) + 1}.parquet"
                con = duckdb.connect()
                try:
                    con.execute("LOAD spatial")
                    _create_input(con, "layer", tables[layer_id])
                    con.execute(f"COPY layer TO '{path}' (FORMAT parquet)")
                finally:
                    con.close()
                written[layer_id] = str(path)
            return written[layer_id]

        runner = runner_class()
        # What a run reads from DuckLake is read from the files above.
        setattr(runner, "export_layer_to_parquet", export_layer)
        try:
            path, _ = runner.process(params, work)
            main = tables.get(str(arguments.get("input_layer_id"))) or next(
                iter(tables.values()), None
            )
            return _read_output(Path(path), main.geometry if main else "")
        except Exception as error:  # noqa: BLE001 - any failure fails the job, as in processes
            raise ValueError(" ".join(str(error).split())[:400]) from error
        finally:
            runner.cleanup()
