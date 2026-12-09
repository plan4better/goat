"""Custom SQL steps in a draft: the last resort of a workflow.

A workflow uses SQL only when no standard tool does the step. This module
holds what the assistant checks on a draft's SQL steps:

- ``sql_settings_problem``: version 1 takes only the connected inputs
  ``input_1`` to ``input_3``; the settings that add other layers or filter
  an input stay out of drafts.
- ``sql_note_issues``: each SQL step is named in a note that says why no
  standard tool fits.
- ``sql_advice``: a warning for a query a standard tool does, naming the
  tool. It reads DuckDB's parse tree (``json_serialize_sql``), never the
  text, and flags only the plain shapes below; anything else is left alone.

The shapes (each on one SELECT with no WITH, ORDER BY, LIMIT or DISTINCT):

``filter_only``  ``SELECT * FROM input_k WHERE ...`` where the conditions,
    joined by AND, compare a column with a constant (= != < <= > >=), take
    ``IN`` a list of constants, or ``ILIKE '%text%'``, and input_k comes from
    a dataset step with a layer: the dataset step's own filter does that.
``plain_union``  ``UNION ALL`` (also ``BY NAME``) of ``SELECT * FROM input_k``:
    the merge tool.
``plain_join``  an INNER or LEFT join of two inputs on spatial predicates or
    column equalities, selecting only columns and stars, with no WHERE,
    GROUP BY or computed column: the join tool.
``plain_aggregate``  that join on spatial predicates only, grouped by plain
    columns, selecting those columns and count, sum, min, max, avg or
    stddev of a column: aggregate_points or aggregate_polygon.

Not flagged on purpose: UNION without ALL (it removes duplicates, merge does
not), ``OR``, ``NOT IN``, ``IS NULL``, ``LIKE``, a variable in the query,
CASE, window functions, ranking, computed columns, several joins, a distance
join (its units follow the layer's CRS, the join tool's are metres).
"""

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from assistant.workflows.draft import DatasetStep, Draft, ToolStep
from assistant.workflows.issues import DraftIssue

SQL_TOOL = "custom_sql"
SQL_SETTING = "sql_query"
#: Version 1 reads the connected inputs only. These settings of the tool are
#: hidden from the form, so ``workflow_describe_tool`` does not list them.
REFUSED_SETTINGS: Mapping[str, str] = {
    "additional_layers": (
        "extra layers are not available in a draft yet; connect each layer the "
        "query reads to input_layer_1_id, input_layer_2_id or input_layer_3_id"
    ),
    "input_layer_1_filter": "filter the layer in its dataset step instead",
    "input_layer_2_filter": "filter the layer in its dataset step instead",
    "input_layer_3_filter": "filter the layer in its dataset step instead",
}
REPLACEABLE_CODE = "sql_replaceable"
NOTE_MISSING_CODE = "sql_note_missing"
#: ``{{@name}}`` variables in a query.
_VARIABLE = re.compile(r"\{\{@\w+\}\}")
_INPUT = re.compile(r"input_[123]")
_COMPARISONS = frozenset(
    {
        "COMPARE_EQUAL",
        "COMPARE_NOTEQUAL",
        "COMPARE_LESSTHAN",
        "COMPARE_LESSTHANOREQUALTO",
        "COMPARE_GREATERTHAN",
        "COMPARE_GREATERTHANOREQUALTO",
    }
)
_SPATIAL_PREDICATES = frozenset(
    {
        "st_intersects",
        "st_within",
        "st_contains",
        "st_covers",
        "st_coveredby",
        "st_touches",
        "st_overlaps",
        "st_disjoint",
        "st_equals",
    }
)
_AGGREGATES = frozenset(
    {
        "count_star",
        "count",
        "sum",
        "min",
        "max",
        "avg",
        "mean",
        "stddev",
        "stddev_samp",
        "stddev_pop",
    }
)

Tree = dict[str, Any]


def sql_settings_problem(tool: str | None, settings: Mapping[str, Any]) -> str | None:
    """What is wrong with a SQL step's settings in a draft, None when
    nothing is."""
    if tool != SQL_TOOL:
        return None
    named = [key for key in settings if key in REFUSED_SETTINGS]
    if not named:
        return None
    return "; ".join(f"{key}: {REFUSED_SETTINGS[key]}" for key in named)


def sql_steps(draft: Draft) -> list[ToolStep]:
    return [
        step
        for step in draft.steps
        if isinstance(step, ToolStep) and step.tool == SQL_TOOL
    ]


def sql_note_issues(draft: Draft, labels: Mapping[str, str]) -> list[DraftIssue]:
    """An error for each SQL step no note names: the note says why no
    standard tool fits, and is placed above the steps it names (``near``)."""
    noted = {step_id for note in draft.notes for step_id in note.near}
    return [
        note_issue(
            step.id,
            labels.get(step.id, step.id),
            "Add a short note (or a sentence in the workflow's note) that "
            f"names {step.id!r} in near and says why no standard tool does "
            "this step.",
        )
        for step in sql_steps(draft)
        if step.id not in noted
    ]


def _inputs(draft: Draft, step: ToolStep) -> dict[str, str]:
    """The step feeding each alias (``input_1`` to ``input_3``). The runner
    numbers the connected inputs from 1 in handle order."""
    handles = sorted(
        (connection.input, connection.source)
        for connection in draft.connections
        if connection.target == step.id
        and connection.input is not None
        and connection.input.startswith("input_layer_")
        and connection.input.endswith("_id")
    )
    return {f"input_{n}": source for n, (_, source) in enumerate(handles, start=1)}


def _plain(node: Tree) -> bool:
    """A SELECT with nothing besides its select list, FROM, WHERE and GROUP BY."""
    return (
        node.get("type") == "SELECT_NODE"
        and not node.get("modifiers")
        and not (node.get("cte_map") or {}).get("map")
        and node.get("having") is None
        and node.get("qualify") is None
        and node.get("sample") is None
        and node.get("aggregate_handling") == "STANDARD_HANDLING"
        # GROUP BY a, b is one set of all its expressions; ROLLUP or CUBE
        # make several.
        and len(node.get("group_sets") or []) <= 1
    )


def _table(node: Tree | None) -> str | None:
    """The input a FROM item reads, None for anything else."""
    if (
        isinstance(node, dict)
        and node.get("type") == "BASE_TABLE"
        and not node.get("schema_name")
        and not node.get("catalog_name")
        and not node.get("sample")
        and not node.get("at_clause")
        and _INPUT.fullmatch(str(node.get("table_name")))
    ):
        return str(node["table_name"])
    return None


def _is_star(item: Tree, *, relation: bool = True) -> bool:
    return (
        item.get("class") == "STAR"
        and not item.get("exclude_list")
        and not item.get("replace_list")
        and not item.get("rename_list")
        and not item.get("qualified_exclude_list")
        and not item.get("columns")
        and item.get("expr") is None
        and (relation or not item.get("relation_name"))
    )


def _column(node: Tree | None) -> bool:
    return (
        isinstance(node, dict)
        and node.get("class") == "COLUMN_REF"
        and 1 <= len(node.get("column_names") or []) <= 2
    )


def _constant(node: Tree | None) -> bool:
    return (
        isinstance(node, dict)
        and node.get("class") == "CONSTANT"
        and not (node.get("value") or {}).get("is_null")
    )


def _conjuncts(node: Tree | None) -> list[Tree]:
    if isinstance(node, dict) and node.get("type") == "CONJUNCTION_AND":
        return [leaf for child in node["children"] for leaf in _conjuncts(child)]
    return [node] if isinstance(node, dict) else []


def _filter_term(term: Tree) -> bool:
    """A condition the dataset filter has: column against a constant."""
    kind = term.get("type")
    if kind in _COMPARISONS:
        return _column(term.get("left")) and _constant(term.get("right"))
    if kind == "COMPARE_IN":
        first, *values = term.get("children") or []
        return _column(first) and bool(values) and all(_constant(v) for v in values)
    if kind == "FUNCTION" and term.get("function_name") == "~~*":
        column, pattern = (term.get("children") or [None, None])[:2]
        text = ((pattern or {}).get("value") or {}).get("value")
        return (
            _column(column)
            and _constant(pattern)
            and isinstance(text, str)
            and len(text) > 2
            and text.startswith("%")
            and text.endswith("%")
            and not re.search(r"[%_\\]", text[1:-1])
        )
    return False


def _filter_only(node: Tree) -> str | None:
    """The input a ``SELECT * FROM input_k WHERE ...`` filters, when the
    conditions are the dataset filter's."""
    if not _plain(node) or node.get("group_expressions"):
        return None
    items = node.get("select_list") or []
    table = _table(node.get("from_table"))
    where = node.get("where_clause")
    if table is None or where is None or len(items) != 1:
        return None
    if not _is_star(items[0], relation=False):
        return None
    if not all(_filter_term(term) for term in _conjuncts(where)):
        return None
    return table


def _union_leaves(node: Tree) -> list[str] | None:
    """The inputs of a UNION ALL of plain ``SELECT * FROM input_k``."""
    if node.get("type") == "SET_OPERATION_NODE":
        if node.get("setop_type") not in ("UNION", "UNION_BY_NAME"):
            return None
        if not node.get("setop_all") or node.get("modifiers"):
            return None
        left, right = _union_leaves(node["left"]), _union_leaves(node["right"])
        return left + right if left is not None and right is not None else None
    if not _plain(node) or node.get("group_expressions"):
        return None
    items = node.get("select_list") or []
    table = _table(node.get("from_table"))
    if table is None or node.get("where_clause") is not None or len(items) != 1:
        return None
    return [table] if _is_star(items[0], relation=False) else None


def _join_inputs(node: Tree) -> tuple[str, str] | None:
    """The two inputs of an INNER or LEFT join of two input tables."""
    source = node.get("from_table") or {}
    if (
        source.get("type") != "JOIN"
        or source.get("join_type") not in ("INNER", "LEFT")
        or source.get("ref_type") != "REGULAR"
        or source.get("using_columns")
    ):
        return None
    left, right = _table(source.get("left")), _table(source.get("right"))
    if left is None or right is None or left == right:
        return None
    return left, right


def _spatial_term(term: Tree) -> bool:
    return (
        term.get("type") == "FUNCTION"
        and term.get("function_name") in _SPATIAL_PREDICATES
        and len(term.get("children") or []) == 2
        and all(_column(child) for child in term["children"])
    )


def _equality_term(term: Tree) -> bool:
    return (
        term.get("type") == "COMPARE_EQUAL"
        and _column(term.get("left"))
        and _column(term.get("right"))
    )


def _plain_join(node: Tree) -> bool:
    if not _plain(node) or node.get("group_expressions"):
        return False
    if node.get("where_clause") is not None or _join_inputs(node) is None:
        return False
    terms = _conjuncts((node["from_table"]).get("condition"))
    if not terms or not all(_spatial_term(t) or _equality_term(t) for t in terms):
        return False
    items = node.get("select_list") or []
    return bool(items) and all(
        _is_star(item)
        or (_column(item) and item.get("alias") in (None, "", item["column_names"][-1]))
        for item in items
    )


#: The predicates the aggregate tools have, by the argument that is the area
#: (the polygon the other geometry lies in): ``ST_Contains(area, thing)``,
#: ``ST_Within(thing, area)``. ``ST_Intersects`` is left out: it does not say
#: which side is the area, and counting areas per point is no aggregate tool.
_AREA_ARGUMENT = {
    "st_contains": 0,
    "st_covers": 0,
    "st_within": 1,
    "st_coveredby": 1,
}


def _names(table: Tree) -> str:
    """The name a FROM item's columns are qualified by."""
    return str(table.get("alias") or table.get("table_name") or "").lower()


def _plain_aggregate(node: Tree) -> bool:
    """A join of two inputs on one of ``_AREA_ARGUMENT``'s predicates
    (INNER, or LEFT with the area on the left, so areas without a match
    stay), grouped by plain columns of the area side, selecting those
    columns and count, sum, min, max, avg or stddev of a column of the
    other side."""
    if not _plain(node) or node.get("where_clause") is not None:
        return False
    if _join_inputs(node) is None:
        return False
    source = node["from_table"]
    terms = _conjuncts(source.get("condition"))
    if not terms or not all(_spatial_term(term) for term in terms):
        return False
    areas = set()
    for term in terms:
        argument = _AREA_ARGUMENT.get(str(term.get("function_name")))
        if argument is None:
            return False
        names = term["children"][argument]["column_names"]
        if len(names) != 2:
            return False
        areas.add(names[0].lower())
    left, right = _names(source["left"]), _names(source["right"])
    if len(areas) != 1 or not areas <= {left, right} or left == right:
        return False
    [area] = areas
    if source.get("join_type") == "LEFT" and area != left:
        return False
    groups = node.get("group_expressions") or []
    if not groups or not all(_column(group) for group in groups):
        return False
    if any(
        len(group["column_names"]) != 2 or group["column_names"][0].lower() != area
        for group in groups
    ):
        return False
    grouped = {tuple(group["column_names"]) for group in groups}
    aggregates = 0
    for item in node.get("select_list") or []:
        if _column(item):
            if tuple(item["column_names"]) not in grouped or item.get("alias"):
                return False
            continue
        children = item.get("children") or []
        if not (
            item.get("class") == "FUNCTION"
            and item.get("function_name") in _AGGREGATES
            and not item.get("distinct")
            and item.get("filter") is None
            and not (item.get("order_bys") or {}).get("orders")
            and len(children) <= 1
            and all(_column(child) for child in children)
        ):
            return False
        # What is summed is a column of the thing counted, not of the area.
        for child in children:
            names = child["column_names"]
            if len(names) != 2 or names[0].lower() == area:
                return False
        aggregates += 1
    return aggregates > 0


def replacement(sql: Any, datasets: Mapping[str, str]) -> str | None:
    """The advice for a query a standard tool does, None when none does or
    when that cannot be told. ``datasets`` maps each alias (``input_1``) fed
    by a dataset step with a layer to that step's name."""
    if not isinstance(sql, str) or not sql.strip() or _VARIABLE.search(sql):
        return None
    # DuckDB parses the query; the service imports it only when it does
    # (tests/test_production_imports.py).
    from goatlib.utils.sql_validation import parse_select

    try:
        node = parse_select(sql)
    except ValueError:
        return None

    table = _filter_only(node)
    if table is not None:
        source = datasets.get(table)
        if source is not None:
            return (
                f"it only filters the rows of dataset step {source!r}. Set "
                "that step's filter instead (filter.where, and filter.area for "
                "a region) and connect the dataset to the next step directly."
            )
        return None
    leaves = _union_leaves(node)
    if leaves is not None and len(set(leaves)) == len(leaves) > 1:
        return (
            "it only stacks its inputs (UNION ALL). Use the merge tool, which "
            "aligns the fields by name."
        )
    if _plain_join(node):
        return (
            "it only attaches columns of one input to another with a spatial "
            "or attribute match. Use the join tool."
        )
    if _plain_aggregate(node):
        return (
            "it only counts or summarises one input per feature of the other. "
            "Use aggregate_points (points per polygon) or aggregate_polygon "
            "(polygons per polygon)."
        )
    return None


def advice_issue(step: str, label: str, reason: str) -> DraftIssue:
    return DraftIssue(
        code=REPLACEABLE_CODE,
        level="warning",
        steps=[step],
        field=SQL_SETTING,
        message=(
            f"{label}: a standard tool does this step: {reason} SQL is the "
            "last resort, for what no standard tool does; replace the SQL step."
        ),
    )


def note_issue(step: str, label: str, how: str) -> DraftIssue:
    return DraftIssue(
        code=NOTE_MISSING_CODE,
        level="error",
        steps=[step],
        field=SQL_SETTING,
        message=f"{label}: no note explains the SQL step. {how}",
    )


def sql_advice(draft: Draft, labels: Mapping[str, str]) -> list[DraftIssue]:
    """A warning for each SQL step a standard tool does."""
    sources = {step.id: step for step in draft.steps}
    outgoing = Counter(connection.source for connection in draft.connections)
    found: list[DraftIssue] = []
    for step in sql_steps(draft):
        # A dataset step that feeds other steps too keeps its rows for them:
        # its filter would change theirs.
        datasets = {
            alias: source.id
            for alias, source_id in _inputs(draft, step).items()
            if isinstance(source := sources.get(source_id), DatasetStep)
            and source.layer is not None
            and outgoing[source_id] == 1
        }
        reason = replacement(step.settings.get(SQL_SETTING), datasets)
        if reason is not None:
            found.append(advice_issue(step.id, labels.get(step.id, step.id), reason))
    return found


# -- stored workflows (workflow_update) ---------------------------------------------


def _items(value: Any) -> list[dict[str, Any]]:
    return [item for item in value or [] if isinstance(item, dict)]


def sql_nodes(config: Mapping[str, Any]) -> dict[str, Any]:
    """Each custom SQL node of an editor config by id, with its query."""
    found: dict[str, Any] = {}
    for node in _items(config.get("nodes")):
        data: dict[str, Any] = (
            node["data"] if isinstance(node.get("data"), dict) else {}
        )
        if data.get("processId") == SQL_TOOL and node.get("id") is not None:
            settings = data.get("config")
            query = settings.get(SQL_SETTING) if isinstance(settings, dict) else None
            found[str(node["id"])] = query
    return found


def touched_sql_steps(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """The SQL nodes an edit adds or whose query it changes, by node id. A
    SQL step the edit leaves as it is, however it was made, is not judged:
    an unrelated edit of the user's own workflow never fails on it."""
    old = sql_nodes(before)
    return [
        node_id
        for node_id, query in sql_nodes(after).items()
        if node_id not in old or old[node_id] != query
    ]


def stored_sql_advice(
    config: Mapping[str, Any], touched: list[str], names: Mapping[str, str]
) -> list[DraftIssue]:
    """The warning of ``sql_advice`` for the touched SQL nodes of a stored
    config: each alias fed by a dataset node with a layer is a dataset step."""
    nodes = {str(n["id"]): n for n in _items(config.get("nodes")) if "id" in n}
    queries = sql_nodes(config)
    outgoing = Counter(str(edge.get("source")) for edge in _items(config.get("edges")))
    found: list[DraftIssue] = []
    for node_id in touched:
        handles = sorted(
            (str(edge["targetHandle"]), str(edge["source"]))
            for edge in _items(config.get("edges"))
            if str(edge.get("target")) == node_id
            and str(edge.get("targetHandle") or "").startswith("input_layer_")
            and str(edge["targetHandle"]).endswith("_id")
        )
        datasets: dict[str, str] = {}
        for number, (_, source) in enumerate(handles, start=1):
            data = (nodes.get(source) or {}).get("data") or {}
            if (
                data.get("type") == "dataset"
                and data.get("layerId")
                and outgoing[source] == 1
            ):
                datasets[f"input_{number}"] = names.get(source, source)
        reason = replacement(queries[node_id], datasets)
        if reason is not None:
            found.append(advice_issue(node_id, names.get(node_id, node_id), reason))
    return found


def stored_note_issues(
    touched_added: list[str], names: Mapping[str, str], has_note: bool
) -> list[DraftIssue]:
    """An error for each SQL step an edit adds when the edit adds or rewrites
    no note. A stored note is tied to no step, so the explanation is the
    note the same edit writes (add_note or set_note_text)."""
    if has_note:
        return []
    return [
        note_issue(
            node_id,
            names.get(node_id, node_id),
            "Add a short note in this edit (add_note) saying why no standard "
            "tool does this step.",
        )
        for node_id in touched_added
    ]
