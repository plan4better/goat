"""Custom SQL in the workflow suite's stand-ins.

Processes lists ``custom_sql`` in its toolbox as hidden (``x-ui-toolbox-hidden``)
and describes it (``tests/fixtures/custom_sql_description.json``); the stand-ins
offer it the same way (``backends.PROCESSES``). Two things follow production:

- the check (``sql_issues``): the query of a SQL step is judged with goatlib's
  own ``CustomSqlToolRunner.check_query`` against the columns the steps before
  it give, as processes' check judges it, and a query that does not run is
  ``sql_invalid``. Columns are known for a dataset step (its fields, ``id`` and
  ``geometry``), for a join of two datasets (goatlib's prediction) and for
  another SQL step (its query run with LIMIT 0); any other tool's result has no
  predicted columns, so the step is not judged on them, as in processes.
- the run (``run_sql_steps``): a SQL step whose inputs are dataset steps (their
  filter applied) or other SQL steps is executed in DuckDB over the fixture
  layers' features, so the numbers of its result can be graded. A step that
  reads a tool's result is not computed (nothing here computes a catchment):
  the run then saves the fixed result as for any other tool.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import duckdb
from goatlib.tools.custom_sql import CustomSqlToolRunner
from goatlib.tools.workflow_runner import resolve_variables, variable_map
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

from evals.backends import (
    _BY_ID,
    FixtureLayer,
    _feature_geometry,
    matches,
)

if TYPE_CHECKING:
    from evals.backends import _StepCheck

SQL_TOOL = "custom_sql"
#: The editor's filter expressions as CQL2-JSON operators (the inverse of
#: ``assistant.workflows.draft.EXPRESSIONS``).
_OPERATORS = {
    "is": "=",
    "is_not": "<>",
    "is_less_than": "<",
    "is_at_most": "<=",
    "is_greater_than": ">",
    "is_at_least": ">=",
    "includes": "in",
    "contains_the_text": "like",
}
_SQL_TYPES = {
    "string": "VARCHAR",
    "integer": "BIGINT",
    "number": "DOUBLE",
    "boolean": "BOOLEAN",
}
_JSON_TYPES = {
    **dict.fromkeys(
        (
            "TINYINT",
            "SMALLINT",
            "INTEGER",
            "BIGINT",
            "HUGEINT",
            "UTINYINT",
            "USMALLINT",
            "UINTEGER",
            "UBIGINT",
            "UHUGEINT",
        ),
        "integer",
    ),
    **dict.fromkeys(("DOUBLE", "FLOAT", "REAL", "DECIMAL", "NUMERIC"), "number"),
    "BOOLEAN": "boolean",
}
_GEOMETRY = "geometry"
#: A layer's geometry column, by the names processes' check reads as one
#: (``workflow_checks.GEOMETRY_COLUMNS``).
_GEOMETRY_COLUMNS = frozenset({"geometry", "geom"})


# ---- the check ------------------------------------------------------------------


def _dataset_columns(
    check: "_StepCheck", node: Mapping[str, Any]
) -> dict[str, str] | None:
    layer_id = ((node.get("data") or {}).get("layerId")) or None
    known = check.fields(layer_id) if isinstance(layer_id, str) else None
    if known is None:
        return None
    layer = _BY_ID.get(layer_id) if isinstance(layer_id, str) else None
    # A table has no geometry column; a layer the fixture lacks (one a task
    # added from the catalog) is taken for a feature layer.
    has_geometry = layer is None or bool(layer.geometry)
    return {
        "id": "VARCHAR",
        **dict.fromkeys(known, "VARCHAR"),
        **({_GEOMETRY: "GEOMETRY"} if has_geometry else {}),
    }


def _columns_of(
    check: "_StepCheck", node: Mapping[str, Any] | None, seen: frozenset[str]
) -> dict[str, str] | None:
    """The columns a step gives the SQL step after it, None when they are not
    known (processes judges no column then)."""
    if node is None or str(node.get("id")) in seen:
        return None
    data = node.get("data") or {}
    if data.get("type") == "dataset":
        return _dataset_columns(check, node)
    if data.get("type") != "tool":
        return None
    if data.get("processId") == "join":
        joined = check._joined_columns(node)
        if joined is None:
            return None
        return {
            name: "GEOMETRY" if name in _GEOMETRY_COLUMNS else "VARCHAR"
            for name in sorted(joined)
        }
    if data.get("processId") != SQL_TOOL:
        return None
    seen = seen | {str(node["id"])}
    schemas = _input_columns(check, node, seen)
    if any(columns is None for columns in schemas.values()):
        return None
    settings = (data.get("config") or {}).get("sql_query")
    predicted = CustomSqlToolRunner.predict_output_schema(
        {handle: columns for handle, columns in schemas.items() if columns is not None},
        {"sql_query": settings or ""},
    )
    return predicted or None


def _input_columns(
    check: "_StepCheck", node: Mapping[str, Any], seen: frozenset[str]
) -> dict[str, dict[str, str] | None]:
    schemas: dict[str, dict[str, str] | None] = {}
    for edge in check.edges:
        if str(edge.get("target")) != str(node["id"]):
            continue
        handle = str(edge.get("targetHandle") or "input_layer_id")
        schemas[handle] = _columns_of(
            check, check.by_id.get(str(edge.get("source"))), seen
        )
    return schemas


def sql_issues(check: "_StepCheck", step: str) -> list[Any]:
    """``sql_invalid`` for the SQL step ``check`` judges: the query does not
    pass goatlib's check against the columns of the steps feeding it."""
    config = (check.node.get("data") or {}).get("config") or {}
    sql = config.get("sql_query")
    extras = config.get("additional_layers")
    aliases = [
        str(layer["alias"])
        for layer in extras or []
        if isinstance(layer, dict) and layer.get("alias")
    ]
    reason = CustomSqlToolRunner.check_query(
        _input_columns(check, check.node, frozenset({check.node_id})),
        sql if isinstance(sql, str) else "",
        aliases,
    )
    if reason is None:
        return []
    return [
        check.issue(
            "sql_invalid",
            f"{step}: the SQL query does not run: {reason}",
            "sql_query",
            step=step,
            reason=reason,
        )
    ]


# ---- the run --------------------------------------------------------------------


@dataclass(frozen=True)
class Table:
    """What a step hands the SQL step after it: one row per feature, with its
    fields, its id and its geometry as GeoJSON text."""

    geometry: str
    fields: Mapping[str, str]  # name -> JSON type
    rows: tuple[dict[str, Any], ...]  # fields, "_geojson", "_at"


@dataclass(frozen=True)
class SqlResult:
    """A SQL step's run: the result as a layer's rows, or the error."""

    table: Table | None
    error: str | None = None


def _area_of(
    item: Mapping[str, Any], layer_of: Callable[[str], FixtureLayer | None]
) -> dict[str, Any]:
    """The area of a spatial filter: the GeoJSON it holds, or the union of the
    shapes of the features of the layers it names (each with its own filter)."""
    layers = item.get("layers")
    if not layers:
        return json.loads(item["value"]) if isinstance(item["value"], str) else {}
    shapes = []
    for named in layers:
        layer = layer_of(str(named.get("layerId") or ""))
        if layer is None:
            raise ValueError(f"the layer {named.get('name')!r} of a filter is unknown")
        for row in _layer_table(layer, named.get("filter"), layer_of).rows:
            if row["_geojson"]:
                shapes.append(shape(json.loads(row["_geojson"])))
    return (
        dict(mapping(unary_union(shapes)))
        if shapes
        else {"type": "GeometryCollection", "geometries": []}
    )


def _expression(
    raw: Mapping[str, Any], layer_of: Callable[[str], FixtureLayer | None]
) -> dict[str, Any] | None:
    """The editor's filter of a dataset step as CQL2-JSON for ``matches``."""
    terms: list[dict[str, Any]] = []
    for item in raw.get("expressions") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "spatial":
            area = _area_of(item, layer_of)
            terms.append({"op": "s_intersects", "args": [{"property": "geom"}, area]})
            continue
        op = _OPERATORS.get(str(item.get("expression")))
        if op is None:
            # A filter the run cannot apply fails the job, as an operator the
            # stand-in did not know would otherwise let every row through.
            raise ValueError(
                f"the filter operator {item.get('expression')!r} is unknown"
            )
        value = item.get("value")
        if op == "like":
            value = f"%{value}%"
        terms.append(
            {
                "op": op,
                "args": [{"property": item.get("attribute")}, value],
            }
        )
    return {"op": "and", "args": terms} if terms else None


def _layer_table(
    layer: FixtureLayer,
    filter_: Mapping[str, Any] | None,
    layer_of: Callable[[str], FixtureLayer | None],
) -> Table:
    expression = _expression(filter_, layer_of) if filter_ else None
    rows = []
    for number, feature in enumerate(layer.features, start=1):
        geometry = _feature_geometry(layer, feature)
        if not matches(expression, feature, geometry):
            continue
        rows.append(
            {
                "id": str(number),
                **{name: feature.get(name) for name in layer.fields},
                "_geojson": json.dumps(geometry) if geometry else None,
                "_at": feature.get("_at"),
            }
        )
    return Table(layer.geometry, dict(layer.fields), tuple(rows))


def _create_input(con: duckdb.DuckDBPyConnection, name: str, table: Table) -> None:
    """``table`` as a DuckDB table ``name``: its fields, an ``id`` and, for a
    layer, its ``geometry``."""
    names = list(table.fields)
    # A result that selected an ``id`` brings its own.
    own_id = "id" in names
    columns = [
        *([] if own_id else ["id VARCHAR"]),
        *(f'"{n}" {_SQL_TYPES[table.fields[n]]}' for n in names),
    ]
    has_geometry = bool(table.geometry)
    if has_geometry:
        columns.append(f"{_GEOMETRY} GEOMETRY")
    con.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
    marks = ["?"] * (len(names) + (0 if own_id else 1)) + (
        ["ST_GeomFromGeoJSON(?)"] if has_geometry else []
    )
    for index, row in enumerate(table.rows, start=1):
        values = [
            *([] if own_id else [row.get("id", str(index))]),
            *(row.get(n) for n in names),
        ]
        if has_geometry:
            values.append(row["_geojson"])
        con.execute(f"INSERT INTO {name} VALUES ({', '.join(marks)})", values)


def _connect(inputs: Sequence[Table]) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("LOAD spatial")
    # After the extension is loaded: the query reads no file and no URL.
    con.execute("SET enable_external_access = false")
    for number, table in enumerate(inputs, start=1):
        _create_input(con, f"input_{number}", table)
    return con


def fetch_table(
    con: duckdb.DuckDBPyConnection,
    relation: str,
    types: Mapping[str, str],
    geometry_column: str | None,
    geometry: str,
) -> Table:
    """The rows of ``relation`` (columns and their DuckDB ``types``) as a
    table: every column but the geometry as a field, the geometry as GeoJSON
    and WKT, with the point it is represented by."""
    names = [name for name in types if name != geometry_column]
    selected = [f'"{name}"' for name in names]
    if geometry_column is not None:
        shape_ = f'"{geometry_column}"'
        selected += [
            f"ST_AsGeoJSON({shape_}) AS _geojson",
            f"ST_AsText({shape_}) AS _wkt",
            f"ST_X(ST_Centroid({shape_})) AS _lon",
            f"ST_Y(ST_Centroid({shape_})) AS _lat",
        ]
    fetched = con.execute(f"SELECT {', '.join(selected)} FROM {relation}")
    keys = [str(c[0]) for c in fetched.description]
    rows = []
    for values in fetched.fetchall():
        row = dict(zip(keys, values, strict=True))
        lon, lat = row.pop("_lon", None), row.pop("_lat", None)
        row["_at"] = (round(lon, 6), round(lat, 6)) if lon is not None else None
        row["_geom"] = row.pop("_wkt", None)
        row.setdefault("_geojson", None)
        rows.append(row)
    fields = {
        name: _JSON_TYPES.get(types[name].split("(")[0], "string") for name in names
    }
    return Table(geometry if geometry_column is not None else "", fields, tuple(rows))


def _run_query(
    sql: str, inputs: Sequence[Table]
) -> tuple[Table, None] | tuple[None, str]:
    """The query over the inputs, as one result table; the error of DuckDB
    in plain words when it does not run."""
    con = _connect(inputs)
    try:
        described = con.execute(f"DESCRIBE SELECT * FROM ({sql}) _r").fetchall()
        types = {str(row[0]): str(row[1]) for row in described}
        geometry = next((t.geometry for t in inputs if t.geometry), "")
        table = fetch_table(
            con,
            f"({sql}) _r",
            types,
            _GEOMETRY if _GEOMETRY in types else None,
            geometry,
        )
    except duckdb.Error as error:
        return None, " ".join(str(error).split())[:400]
    finally:
        con.close()
    return table, None


#: Steps that read a catchment's fixed result rather than a drawn one.
_READS_FIXED_CATCHMENT = frozenset({"aggregate_points", "aggregate_polygon"})


def run_sql_steps(
    config: Mapping[str, Any], layer_of: Callable[[str], FixtureLayer | None]
) -> dict[str, SqlResult]:
    """Each step of a stored config that can be computed, by node id: SQL
    steps (DuckDB), the tools of ``tool_backends.COMPUTED`` (goatlib's own
    code) and a dataset step an export takes as it is. A step that reads the
    result of a tool that is not computed (or a layer the fixture lacks) is
    left out."""
    # Imported here: tool_backends builds on this module.
    from evals.tool_backends import COMPUTED, DRAWN_FOR_SQL, drawn_catchment, run_tool

    nodes = {str(n["id"]): n for n in config.get("nodes") or [] if "id" in n}
    edges = [e for e in config.get("edges") or [] if isinstance(e, dict)]
    var_map = variable_map(config.get("variables") or [])
    done: dict[str, SqlResult | None] = {}

    def table_of(node_id: str) -> Table | None:
        node = nodes.get(node_id)
        data = (node or {}).get("data") or {}
        if data.get("type") == "dataset":
            layer = layer_of(str(data.get("layerId") or ""))
            return _layer_table(layer, data.get("filter"), layer_of) if layer else None
        if data.get("processId") == SQL_TOOL or data.get("processId") in COMPUTED:
            result = compute(node_id)
            return result.table if result is not None else None
        return None

    def from_catchment(node_id: str, seen: frozenset[str] = frozenset()) -> bool:
        """Whether the step is a catchment or reads one, at any depth."""
        if node_id in seen:
            return False
        if ((nodes.get(node_id) or {}).get("data") or {}).get(
            "processId"
        ) in DRAWN_FOR_SQL:
            return True
        return any(
            from_catchment(str(e["source"]), seen | {node_id})
            for e in edges
            if str(e.get("target")) == node_id
        )

    def table_for(reader: str) -> Callable[[str], Table | None]:
        """What a step running ``reader`` reads: as ``table_of``, and a
        catchment drawn from its start points (``DRAWN_FOR_SQL``). An
        aggregation of anything made from a catchment reads nothing: it keeps
        the fixed result (RESULT_LAYER) the tasks' numbers are graded on."""

        def read(node_id: str) -> Table | None:
            if reader in _READS_FIXED_CATCHMENT and from_catchment(node_id):
                return None
            node = nodes.get(node_id)
            if ((node or {}).get("data") or {}).get("processId") in DRAWN_FOR_SQL:
                return drawn_catchment(
                    node,  # type: ignore[arg-type]
                    list(nodes.values()),
                    edges,
                    config.get("variables") or [],
                    table_of,
                )
            return table_of(node_id)

        return read

    def compute(node_id: str) -> SqlResult | None:
        if node_id in done:
            return done[node_id]
        done[node_id] = None
        if (nodes[node_id].get("data") or {}).get("processId") in COMPUTED:
            try:
                table = run_tool(
                    nodes[node_id],
                    list(nodes.values()),
                    edges,
                    config.get("variables") or [],
                    table_for(str((nodes[node_id].get("data") or {}).get("processId"))),
                )
            except ValueError as error:
                done[node_id] = SqlResult(None, str(error))
            else:
                done[node_id] = SqlResult(table) if table is not None else None
            return done[node_id]
        incoming = sorted(
            (str(e.get("targetHandle") or ""), str(e["source"]))
            for e in edges
            if str(e.get("target")) == node_id
        )
        try:
            tables = [table_for(SQL_TOOL)(source) for _, source in incoming]
        except ValueError as error:
            done[node_id] = SqlResult(None, str(error))
            return done[node_id]
        if not incoming or any(t is None for t in tables):
            return None
        sql = (nodes[node_id]["data"].get("config") or {}).get("sql_query") or ""
        try:
            sql = resolve_variables(sql, var_map)
        except ValueError as error:
            done[node_id] = SqlResult(None, str(error))
            return done[node_id]
        table, failed = _run_query(sql, [t for t in tables if t is not None])
        done[node_id] = SqlResult(table, failed)
        return done[node_id]

    for node_id, node in nodes.items():
        if (node.get("data") or {}).get("processId") in (SQL_TOOL, *COMPUTED):
            compute(node_id)
    # An export that takes a dataset step as it is saves its (filtered) rows.
    for edge in edges:
        source, target = str(edge.get("source")), str(edge.get("target"))
        if (
            (nodes.get(target, {}).get("data") or {}).get("type") == "export"
            and (nodes.get(source, {}).get("data") or {}).get("type") == "dataset"
            and source not in done
        ):
            try:
                table = table_of(source)
            except ValueError as error:
                done[source] = SqlResult(None, str(error))
            else:
                done[source] = SqlResult(table) if table is not None else None
    return {k: v for k, v in done.items() if v is not None}


def result_layer(
    table: Table, template: FixtureLayer, name: str, layer_project_id: int
) -> FixtureLayer:
    """The layer a run saves for a SQL result: its fields and rows, in the
    place the features had (the centroid of the result's geometry)."""
    default = (12.37, 51.34)
    features = tuple(
        {
            **{n: row.get(n) for n in table.fields},
            "_at": tuple(row["_at"]) if row.get("_at") else default,
            **({"_geom": row["_geom"]} if row.get("_geom") else {}),
        }
        for row in table.rows
    )
    return replace(
        template,
        layer_project_id=layer_project_id,
        layer_id=f"e2000000-0000-0000-0000-{layer_project_id:012d}",
        name=name or template.name,
        geometry=table.geometry,
        fields=dict(table.fields),
        features=features,
        layer_type="feature" if table.geometry else "table",
    )
