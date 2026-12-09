"""Workflow runs as the assistant reads them (spec 2026-10-23 §3.2, §4).

A run's summary comes from processes' job status of a ``workflow_runner`` job,
read against the workflow's stored config: the steps are the config's tool and
export steps, their state the job's per-step results, statuses and errors.
A tool step's settings are those the run was sent, the nodes and variables
processes keeps in the job's inputs, with the stored config for what the job
lacks; its defaults are the settings it left out, at the tool's default as
the tool's process description gives it, so the answer can state the method
as it ran. ``ConversationRuns`` is what a conversation did with workflows,
the ones it created and the runs it started, read from its stored parts the
way ``assistant.asks.AskHistory`` reads its cards.
"""

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from goatlib.filter.area_layers import is_area_row, row_geometry, row_layers
from goatlib.workflows.visibility import is_shown
from pydantic import BaseModel, Field

from assistant.asks import AskHistory, chosen_cards
from assistant.workflows import tool_info
from assistant.workflows.draft import EXPRESSIONS
from assistant.workflows.result_checks import RunCheck
from assistant.workflows.tool_info import JOINED_PREFIX

#: The data part a run's progress travels in, one part id per job.
RUN_PART = "workflow-run"
RUNNER = "workflow_runner"
#: The value of the Run option in the card that asks before a run.
RUN_VALUE = "run:{workflow_id}"
CREATE_TOOLS = frozenset({"workflow_create", "workflow_create_from_template"})
MAX_SAVED_FIELDS = 30
MAX_ISSUES = 10
_TEXT_CHARS = 500
#: Settings a tool step lists at most, and the characters of a text one.
MAX_STEP_SETTINGS = 15
_SETTING_CHARS = 80
#: A tool setting that only steers the editor's form.
_FORM_SETTINGS = frozenset({"show_advanced"})
#: A workflow variable in a setting, as the runner replaces it.
_VARIABLE = re.compile(r"\{\{@([a-zA-Z_][a-zA-Z0-9_]*)\}\}")

Setting = str | int | float | bool

RunStatus = Literal["running", "succeeded", "failed", "cancelled", "refused"]
#: ``unknown``: the run reported nothing for the step. processes attaches the
#: steps' results to a successful run only and their statuses while it runs,
#: so a failed or cancelled run names its failing step alone.
StepStatus = Literal["done", "skipped", "failed", "running", "pending", "unknown"]

_JOB_STATUS: dict[str, RunStatus] = {
    "accepted": "running",
    "running": "running",
    "successful": "succeeded",
    "failed": "failed",
    "dismissed": "cancelled",
}
_NODE_STATUS: dict[str, StepStatus] = {
    "completed": "done",
    "running": "running",
    "failed": "failed",
}
_ENDED: frozenset[str] = frozenset({"done", "skipped", "failed"})

SUCCEEDED = (
    "The run finished. Read each saved layer with the project tools "
    "(project_group_statistics for results per group, such as per district and "
    "band) before you answer: every number in your answer comes from those results."
)
CHECKED = (
    " The result check found something (checks): put each finding in your "
    "answer in one plain sentence, what looks wrong and what it means, and do "
    "not present a number a finding doubts as fact."
)
#: The tool inputs that take the places a question is about: destinations or
#: start points (heatmaps, catchments, the travel time matrix).
PLACE_INPUTS = re.compile(
    r"^(opportunity_layer(_\d+)?|starting_points_layer|origin_layer|destination_layer)_id$"
)


@dataclass(frozen=True)
class Place:
    """A project layer that feeds a tool as its destinations or start points:
    its step label and the step's filter as a map_update filter operation's
    rows and area (``filter_change``), None without one; ``filtered`` says
    the step had a filter at all, also one the map cannot copy."""

    layer_project_id: int
    label: str
    filter_change: dict[str, Any] | None = None
    filtered: bool = False


#: The dataset step's row comparisons (the web's filter panel) as the map
#: filter's operators; another comparison makes the filter one the map cannot
#: copy. A date's day comparisons (is_on) are left out: the runner reads them
#: as a day's range, the map's "=" as one moment.
ROW_OPS: dict[str, str] = {
    **{expression: op for op, expression in EXPRESSIONS.items()},
    "is_before": "<",
    "is_after": ">",
    "is_blank": "is_null",
    "is_not_blank": "is_not_null",
}
#: The conditions one filter row operation and one area layer's filter take.
MAX_PLACE_CONDITIONS = 10


def _conditions(rows: Any) -> list[dict[str, Any]] | None:
    """Logical rows as the map filter's conditions; None for a row it has no
    operator for, an unfinished row (no value) or more rows than it takes."""
    found: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            return None
        op = ROW_OPS.get(str(row.get("expression")))
        field = row.get("attribute")
        if op is None or not isinstance(field, str):
            return None
        condition: dict[str, Any] = {"field": field, "op": op}
        if op not in ("is_null", "is_not_null"):
            value = row.get("value")
            if value is None or value == "" or value == []:
                return None
            if (op == "in") != isinstance(value, list):
                return None
            condition["value"] = value
        found.append(condition)
    return found if len(found) <= MAX_PLACE_CONDITIONS else None


def _area(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """A spatial row as the map filter's area: the features of one project
    layer, or a region the draft recorded; None for any other area (several
    layers, a layer and a shape together, a drawn shape, a bounding box)."""
    refs = row_layers(dict(row))
    try:
        geometry = row_geometry(dict(row))
    except ValueError:
        return None
    if refs:
        if geometry is not None or len(refs) != 1:
            return None
        layer = refs[0].get("projectLayerId")
        if not isinstance(layer, int):
            return None
        features: dict[str, Any] = {"layer_project_id": layer}
        ref_filter = refs[0].get("filter")
        if isinstance(ref_filter, dict) and ref_filter.get("expressions"):
            conditions = _conditions(ref_filter.get("expressions"))
            if not conditions:
                return None
            features["filter"] = {
                "match": "any" if ref_filter.get("op") == "or" else "all",
                "conditions": conditions,
            }
        return {"features_of": features}
    properties = (geometry or {}).get("properties")
    nuts_id = properties.get("nuts_id") if isinstance(properties, dict) else None
    return {"regions": [nuts_id]} if isinstance(nuts_id, str) else None


def filter_change(step_filter: Any) -> dict[str, Any] | None:
    """A dataset step's filter as a map_update filter operation's ``rows``
    and ``area`` that make the layer's filter the step's, its own rows and
    area replaced; None when it has a part the map filter cannot hold
    (another comparison, an area of several layers or of a drawn shape, a
    region matched with "or" beside other rows)."""
    if not isinstance(step_filter, dict):
        return None
    expressions = step_filter.get("expressions")
    if not isinstance(expressions, list) or not expressions:
        return None
    matched_any = step_filter.get("op") == "or"
    spatial = [
        row
        for row in expressions
        if is_area_row(row) or (isinstance(row, dict) and row.get("type") == "spatial")
    ]
    logical = [row for row in expressions if row not in spatial]
    if len(spatial) > 1:
        return None
    # The area row holds for every other row together; any other spatial row
    # is matched like a row, which the map's area cannot be.
    if spatial and not is_area_row(spatial[0]) and matched_any and logical:
        return None
    conditions = _conditions(logical) if logical else []
    if conditions is None or (logical and not conditions):
        return None
    rows: list[dict[str, Any]] = [{"do": "clear"}]
    if conditions:
        rows.append({"do": "add", "conditions": conditions})
    rows.append({"do": "set_match", "match": "any" if matched_any else "all"})
    area: dict[str, Any] | str = "clear"
    if spatial:
        found = _area(spatial[0])
        if found is None:
            return None
        area = found
    return {"rows": rows, "area": area}


#: The inputs a tool passes its features on through (a merge's paths, a
#: buffer's input): the places before such a step are the places after it.
PASS_THROUGH_INPUTS = re.compile(r"^(input_path(_\d+)?|input_layer_id|input)$")
#: Tools that cut or rewrite the features of their input: what comes out
#: is not the input's places, so nothing is followed through them.
NOT_PASSED_ON = frozenset({"clip", "intersection", "difference", "custom_sql"})
#: Steps followed upstream from a place input, at most.
MAX_PLACE_DEPTH = 4


def _any_of(change: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """The conditions of a filter that keeps a feature matching any of them
    (one condition, or several matched with "any"), without an area of its
    own beyond the shared one; None for any other filter."""
    if change is None or len(change["rows"]) != 3:
        return None
    conditions = change["rows"][1].get("conditions") or []
    match = change["rows"][2].get("match")
    if len(conditions) == 1 or (conditions and match == "any"):
        return list(conditions)
    return None


def _either(first: Place, second: Place) -> Place:
    """One layer read by several steps: unfiltered when one step read it
    whole; a map filter that keeps what any step kept when each kept the
    features of some conditions in the same area (metro, rail and tram
    stations); else none (the note then says the layer shows more than the
    run used)."""
    if not first.filtered:
        return first
    if not second.filtered:
        return second
    a, b = first.filter_change, second.filter_change
    if a == b:
        return first
    ours, theirs = _any_of(a), _any_of(b)
    if ours is None or theirs is None or a is None or b is None:
        return replace(first, filter_change=None)
    if a["area"] != b["area"]:
        return replace(first, filter_change=None)
    conditions = [*ours, *(c for c in theirs if c not in ours)]
    if len(conditions) > MAX_PLACE_CONDITIONS:
        return replace(first, filter_change=None)
    merged = {
        "rows": [
            {"do": "clear"},
            {"do": "add", "conditions": conditions},
            {"do": "set_match", "match": "any"},
        ],
        "area": a["area"],
    }
    return replace(first, filter_change=merged)


def place_layers(config: Mapping[str, Any]) -> list[Place]:
    """The project layers that feed a tool of ``config`` as its destinations
    or start points, directly or through steps that pass their features on
    (a merge of two station layers), each with its step's filter."""
    nodes = {
        node.get("id"): node
        for node in config.get("nodes") or []
        if isinstance(node, dict)
    }
    edges = [edge for edge in config.get("edges") or [] if isinstance(edge, dict)]
    into: dict[Any, list[Mapping[str, Any]]] = {}
    for edge in edges:
        into.setdefault(edge.get("target"), []).append(edge)

    def datasets(node_id: Any, depth: int) -> list[Mapping[str, Any]]:
        raw = (nodes.get(node_id) or {}).get("data")
        data: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        if data.get("type") == "dataset":
            return [data]
        if depth >= MAX_PLACE_DEPTH or data.get("processId") in NOT_PASSED_ON:
            return []
        return [
            found
            for edge in into.get(node_id, [])
            if PASS_THROUGH_INPUTS.match(str(edge.get("targetHandle") or ""))
            for found in datasets(edge.get("source"), depth + 1)
        ]

    found: list[Place] = []
    for edge in edges:
        if not PLACE_INPUTS.match(str(edge.get("targetHandle") or "")):
            continue
        for data in datasets(edge.get("source"), 0):
            layer = data.get("projectLayerId")
            if not isinstance(layer, int):
                continue
            step_filter = data.get("filter")
            place = Place(
                layer_project_id=layer,
                label=_label(data.get("label")) or f"layer {layer}",
                filter_change=filter_change(step_filter),
                filtered=bool(
                    isinstance(step_filter, dict) and step_filter.get("expressions")
                ),
            )
            known = next(
                (n for n, seen in enumerate(found) if seen.layer_project_id == layer),
                None,
            )
            if known is None:
                found.append(place)
            else:
                found[known] = _either(found[known], place)
    return found


#: A step label in the note is the user's text: one line, this long at most.
MAX_LABEL_CHARS = 60


def _label(raw: Any) -> str:
    """A step label as the note quotes it: one line, cut to MAX_LABEL_CHARS."""
    text = " ".join(str(raw or "").split())
    return text[:MAX_LABEL_CHARS]


def _place_text(place: Place) -> str:
    text = f"{place.label!r} (layer_project_id {place.layer_project_id})"
    if place.filter_change is not None:
        operation = {
            "op": "filter",
            "layer_project_id": place.layer_project_id,
            **place.filter_change,
        }
        text += (
            ", filtered to what the run used (its own filter replaced) with map_update "
            + json.dumps(operation, ensure_ascii=False, separators=(",", ":"))
        )
    elif place.filtered:
        text += (
            ", whose step had a filter the map cannot copy: say that the layer "
            "shows more than the run used"
        )
    return text


def compose_note(places: Sequence[Place]) -> str:
    """What the note of a succeeded run on the Map page asks: compose the map
    in the same answer, the places the question is about kept as small dots,
    filtered as the run's steps filtered them."""
    note = (
        " You are on the Map page and the saved layers came with default styles: "
        "before you answer, load style-a-map and compose the map as its house "
        "style says: the layer that answers the question as the focus, styled by "
        "the measure asked (a limit the question names, such as 10 minutes, is a "
        "class limit; when the question asks who or where is not reached "
        "or not served, the gaps are the focus), the inputs hidden, the other "
        "saved layers in the intermediate group, the view framed on the result. "
        "Of results that cover the same areas, one is visible at a time."
    )
    if places:
        named = "; ".join(_place_text(place) for place in places)
        note += (
            f" Keep the places the question is about visible as small dots: {named}."
        )
    return note


SUCCEEDED_UNSAVED = (
    "The run finished but saved no layer, so its results are only on the "
    "Workflows canvas. Say so; each step's rows tell what it produced."
)
FAILED = (
    "The run failed. Name the failing step and its error in plain words and say "
    "what to change in the Workflows editor. Steps marked unknown may have "
    "finished: a failed run reports its failing step only. On request, change "
    "the workflow: read it with workflow_get, then change it with workflow_update."
)
RUNNING = (
    "The run is still going. Tell the user, end your answer, and read it later "
    "with workflow_last_run."
)
CANCELLED = "The run was cancelled before it finished."
REFUSED = (
    "The run was refused before it started, for these issues. Explain them and "
    "what to change in the Workflows editor; nothing ran."
)


class RunStep(BaseModel):
    name: str
    #: The tool's id; left out for an export step.
    tool: str | None = None
    status: StepStatus
    #: The features the step produced.
    rows: int | None = None
    error: str | None = None
    #: A tool step's settings in the workflow, as the run used them
    #: (``step_settings``); left out for an export step and a tool without any.
    settings: dict[str, Setting] | None = None
    #: The settings the step left out, at the tool's default
    #: (``step_defaults``); left out when there are none or the tool's
    #: description could not be read.
    defaults: dict[str, Setting] | None = None


class SavedField(BaseModel):
    name: str
    type: str


class SavedLayer(BaseModel):
    name: str
    layer_project_id: int
    rows: int | None = None
    #: Left out when the layer's fields could not be read (it was removed).
    fields: list[SavedField] | None = None
    #: Every row's values, without geometry, for a layer of a few rows (a
    #: table per district): read here, not sampled ten at a time.
    features: list[dict[str, Any]] | None = None


class RunSummary(BaseModel):
    workflow_id: str
    #: Left out for a run refused before it started.
    job_id: str | None = None
    status: RunStatus
    started: str | None = None
    finished: str | None = None
    steps: list[RunStep]
    saved: list[SavedLayer]
    #: What looks wrong in the saved layers (``result_checks``); left out when
    #: nothing does.
    checks: list[RunCheck] | None = None
    #: Why a refused run did not start.
    issues: list[str] | None = None
    note: str
    #: The result names the run's steps write (``_result_names``), to list a
    #: saved layer's fields the run added first (``first_added``); never
    #: serialized.
    added: frozenset[str] = Field(default=frozenset(), exclude=True)
    #: The tool started this run (not refused, not a wait on a run already
    #: going); never serialized.
    started_here: bool = Field(default=False, exclude=True)

    def created(self) -> dict[str, Any] | None:
        """What the audit row keeps as created: the job of a run the tool
        started, None for one that started nothing (``undo_changes`` reads
        it to tell them apart)."""
        if not self.started_here or self.job_id is None:
            return None
        return {
            "kind": "workflow_run",
            "ids": [self.job_id],
            "workflow_id": self.workflow_id,
        }


def _clip(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value if len(value) <= _TEXT_CHARS else value[: _TEXT_CHARS - 1] + "…"


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def run_steps(config: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """The config's tool and export steps, in its order, with their node ids."""
    nodes = config.get("nodes")
    found: list[tuple[str, Mapping[str, Any]]] = []
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, Mapping) or not isinstance(node.get("id"), str):
            continue
        data = _mapping(node.get("data"))
        if data.get("type") in ("tool", "export"):
            found.append((node["id"], data))
    return found


def overwrites(config: Mapping[str, Any]) -> bool:
    """Whether an export step replaces the layer an earlier run saved."""
    return any(
        data.get("type") == "export" and bool(data.get("overwritePrevious"))
        for _, data in run_steps(config)
    )


def _name(data: Mapping[str, Any]) -> str:
    for key in ("label", "datasetName", "processId"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "step"


def _variables(config: Mapping[str, Any]) -> dict[str, Any]:
    """Each workflow variable's value by its name, as the runner reads them."""
    variables = config.get("variables")
    return {
        variable["name"]: variable.get("defaultValue")
        for variable in (variables if isinstance(variables, list) else [])
        if isinstance(variable, Mapping) and isinstance(variable.get("name"), str)
    }


def _sent_nodes(inputs: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """The data of the nodes a run was sent, by node id: processes keeps them
    with the job, in its inputs."""
    nodes = inputs.get("nodes")
    return {
        node["id"]: _mapping(node.get("data"))
        for node in (nodes if isinstance(nodes, list) else [])
        if isinstance(node, Mapping) and isinstance(node.get("id"), str)
    }


def _resolved(value: Any, variables: Mapping[str, Any]) -> Any:
    """``value`` with its workflow variables replaced: a whole reference by
    the variable's value, one inside a text by its text."""
    if isinstance(value, list):
        return [_resolved(item, variables) for item in value]
    if isinstance(value, Mapping):
        return {key: _resolved(item, variables) for key, item in value.items()}
    if not isinstance(value, str):
        return value
    whole = _VARIABLE.fullmatch(value)
    if whole is not None:
        return variables.get(whole.group(1), value)
    return _VARIABLE.sub(
        lambda match: str(variables.get(match.group(1), match.group(0))), value
    )


def _says_nothing(name: str) -> bool:
    """A setting that does not describe the method: a reference to a layer or
    another record by id, a filter, a geometry, SQL text (its literals can
    hold data values), the name a result layer or bundle is saved under, or
    one of the editor's own. Skipped before ``MAX_STEP_SETTINGS`` counts."""
    return (
        name.startswith("_")
        or name in _FORM_SETTINGS
        or name.endswith(("_id", "_ids", "_layer_name", "_bundle_name"))
        or "filter" in name
        or "geometry" in name
        or "sql" in name
    )


def _entry(item: Any) -> str | None:
    """One entry of a list setting: a plain value; a statistic as
    ``operation(field)``; another object by its name and its ``max_cost`` (an
    opportunity). None for an entry without any of these: its ids, nested
    objects and the rest are left out."""
    if isinstance(item, (str, int, float)):
        return str(item)
    if not isinstance(item, Mapping):
        return None
    operation, field = item.get("operation"), item.get("field")
    if isinstance(operation, str) and operation:
        return (
            f"{operation}({field})" if isinstance(field, str) and field else operation
        )
    name = next(
        (
            item[key].strip()
            for key in ("name", "label")
            if isinstance(item.get(key), str) and item[key].strip()
        ),
        None,
    )
    cost = item.get("max_cost")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        return name
    return f"{name} (max_cost {cost})" if name else f"max_cost {cost}"


def _setting(name: str, value: Any) -> Setting | None:
    """A setting as a step lists it: a text cut at ``_SETTING_CHARS``, a list
    joined by its entries (``_entry``), a time of day (seconds since midnight,
    a setting named ``*_time`` but not ``*_max_time``, which is a duration) as
    HH:MM; None for an empty value or one of another shape."""
    if isinstance(value, Mapping) and isinstance(value.get("operation"), str):
        # One statistic in place of a list, which the aggregate and join tools
        # also take.
        value = [value]
    if isinstance(value, list):
        entries = [entry for entry in map(_entry, value) if entry is not None]
        if not entries:
            return None
        value = ", ".join(entries)
    if isinstance(value, bool) or isinstance(value, float):
        return value
    if isinstance(value, int):
        if name.endswith("_time") and not name.endswith("_max_time") and value >= 0:
            return f"{value // 3600:02d}:{value % 3600 // 60:02d}"
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    return text if len(text) <= _SETTING_CHARS else text[: _SETTING_CHARS - 1] + "…"


def step_settings(
    data: Mapping[str, Any], variables: Mapping[str, Any]
) -> dict[str, Setting] | None:
    """A tool step's settings in its node ``data``, with the workflow's
    variables resolved, the plain ones that describe the method, in their
    order, at most ``MAX_STEP_SETTINGS``; None for a step without any."""
    config = data.get("config")
    if data.get("type") != "tool" or not isinstance(config, Mapping):
        return None
    found: dict[str, Setting] = {}
    for name, raw in config.items():
        if len(found) >= MAX_STEP_SETTINGS:
            break
        if not isinstance(name, str) or _says_nothing(name):
            continue
        value = _setting(name, _resolved(raw, variables))
        if value is not None:
            found[name] = value
    return found or None


def step_defaults(
    data: Mapping[str, Any],
    variables: Mapping[str, Any],
    description: Mapping[str, Any] | None,
) -> dict[str, Setting] | None:
    """The settings a tool step in node ``data`` left at the tool's default,
    from the tool's process ``description``: each one with a static default
    the tool applies (``tool_info.static_defaults``) that the step's config
    does not set (null counts as not set: the tool's script drops it) and
    that the editor shows for the step's values, its variables resolved.
    Advanced settings count as shown: they apply whether the form folds them
    away or not. In the description's order, the ones that describe the
    method, at most ``MAX_STEP_SETTINGS``; None for a step without any or a
    tool without its description."""
    if data.get("type") != "tool" or not description:
        return None
    raw = data.get("config")
    config = _resolved(raw, variables) if isinstance(raw, Mapping) else {}
    values = {**tool_info.form_values(description, config), "show_advanced": True}
    found: dict[str, Setting] = {}
    for name, default, ui in tool_info.static_defaults(description):
        if len(found) >= MAX_STEP_SETTINGS:
            break
        if (
            config.get(name) is not None
            or _says_nothing(name)
            or not is_shown(ui, values)
        ):
            continue
        value = _setting(name, default)
        if value is not None:
            found[name] = value
    return found or None


def _result_names(value: Any) -> set[str]:
    """The columns a tool step's resolved settings name for its results:
    each ``result_name``, and for a statistic without one the names the tools
    give it: ``count`` for a count, else ``{field}_{operation}`` (join,
    aggregate points) and ``{operation}_{field}`` (aggregate polygons,
    dissolve), both since the step's tool is not consulted; with
    ``calculate_statistics``, ``count`` and a join's ``match_count``. A name
    no saved layer has changes nothing."""
    found: set[str] = set()
    if isinstance(value, list):
        for item in value:
            found |= _result_names(item)
        return found
    if not isinstance(value, Mapping):
        return found
    if value.get("calculate_statistics") is True:
        found |= {"count", "match_count"}
    named = value.get("result_name")
    operation = value.get("operation")
    if isinstance(named, str) and named.strip():
        found.add(named.strip())
    elif isinstance(operation, str) and operation:
        column = value.get("field")
        if operation == "count":
            found.add("count")
        elif isinstance(column, str) and column:
            found |= {f"{column}_{operation}", f"{operation}_{column}"}
    for key, prefix_key in (
        ("join_fields", "join_fields_prefix"),
        ("overlay_fields", "overlay_fields_prefix"),
    ):
        # The fields a join, intersection or union carries keep their names
        # under ``original`` field naming, after the user's own prefix.
        carried = value.get(key)
        prefix = value.get(prefix_key)
        if isinstance(carried, list):
            found |= {
                f"{prefix if isinstance(prefix, str) else ''}{name}"
                for name in carried
                if isinstance(name, str) and name
            }
    for item in value.values():
        if isinstance(item, (list, Mapping)):
            found |= _result_names(item)
    return found


_NUMBERED = re.compile(r"_\d+$")


def first_added(names: Sequence[str], added: Collection[str]) -> list[str]:
    """A saved layer's field ``names`` as a summary lists them: the ones the
    run added first (joined fields named by the legacy ``JOINED_PREFIX``, the
    ``added`` result names and the fields a step carries under its original
    names, numbered or not), then the rest, each in their order, at most
    ``MAX_SAVED_FIELDS``. A join adds its fields after the target layer's,
    so a cut in the layer's own order would drop them first."""
    lead = [
        name
        for name in names
        if name.startswith(JOINED_PREFIX)
        or name in added
        # A carried field that met a taken name is numbered: ``name_2``.
        or _NUMBERED.sub("", name) in added
    ]
    chosen = set(lead)
    rest = [name for name in names if name not in chosen]
    return (lead + rest)[:MAX_SAVED_FIELDS]


def _step_status(
    node_id: str,
    result: Any,
    status: Any,
    errors: Mapping[str, Any],
    *,
    ended: bool,
) -> StepStatus:
    """``ended``: the run failed or was cancelled, so a step it reports
    nothing for may have run."""
    if node_id in errors:
        return "failed"
    if isinstance(result, Mapping):
        state = result.get("status")
        if state == "skipped":
            return "skipped"
        if state in ("failed", "error"):
            return "failed"
        if state == "success" or _int(result.get("layer_project_id")) is not None:
            return "done"
    if ended and result is None and status is None:
        return "unknown"
    state = status.get("status") if isinstance(status, Mapping) else None
    return _NODE_STATUS.get(str(state), "pending")


def _note(status: RunStatus, saved: Sequence[SavedLayer]) -> str:
    if status == "succeeded":
        return SUCCEEDED if saved else SUCCEEDED_UNSAVED
    return {
        "failed": FAILED,
        "running": RUNNING,
        "cancelled": CANCELLED,
        "refused": REFUSED,
    }[status]


def summarize(
    job: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    workflow_id: str,
    descriptions: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[RunSummary, dict[int, str]]:
    """The run ``job`` (processes' status of a workflow_runner job) of the
    workflow with ``config``, and each saved layer's layer id by its
    layer_project_id, to read its fields (not for the model)."""
    status = _JOB_STATUS.get(str(job.get("status")), "running")
    results = _mapping(_mapping(job.get("result")).get("node_results"))
    node_status = _mapping(job.get("node_status"))
    errors = _mapping(job.get("node_errors"))
    ended = status in ("failed", "cancelled")
    # A step's settings are those the run was sent: the toolbox sends other
    # variable values than the stored ones, and the editor its nodes as they
    # are, saved or not. The stored config stands in for what the job lacks.
    inputs = _mapping(job.get("inputs"))
    sent = _sent_nodes(inputs)
    variables = _variables(
        inputs if isinstance(inputs.get("variables"), list) else config
    )
    steps: list[RunStep] = []
    saved: list[SavedLayer] = []
    layer_ids: dict[int, str] = {}
    added: set[str] = set()
    for node_id, data in run_steps(config):
        result = results.get(node_id)
        own = _mapping(result)
        state = _mapping(node_status.get(node_id))
        node = sent.get(node_id, data)
        tool_id = node.get("processId")
        step = RunStep(
            name=_name(data),
            tool=_clip(data.get("processId")) if data.get("type") == "tool" else None,
            status=_step_status(
                node_id, result, node_status.get(node_id), errors, ended=ended
            ),
            rows=_int(own.get("feature_count")),
            error=_clip(errors.get(node_id)) or _clip(state.get("error")),
            settings=step_settings(node, variables),
            defaults=step_defaults(
                node,
                variables,
                (descriptions or {}).get(tool_id) if isinstance(tool_id, str) else None,
            ),
        )
        steps.append(step)
        if node.get("type") == "tool":
            added |= _result_names(_resolved(node.get("config"), variables))
        layer_project_id = _int(own.get("layer_project_id"))
        if data.get("type") == "export" and layer_project_id is not None:
            saved.append(
                SavedLayer(
                    name=_clip(own.get("layer_name")) or step.name,
                    layer_project_id=layer_project_id,
                    rows=_int(own.get("feature_count")),
                )
            )
            if isinstance(own.get("layer_id"), str):
                layer_ids[layer_project_id] = own["layer_id"]
    summary = RunSummary(
        workflow_id=workflow_id,
        job_id=_clip(job.get("jobID")),
        status=status,
        started=_clip(job.get("started")),
        finished=_clip(job.get("finished")),
        steps=steps,
        saved=saved,
        note=_note(status, saved),
        added=frozenset(added),
    )
    return summary, layer_ids


def refused_summary(
    workflow_id: str, issues: Sequence[Mapping[str, Any]]
) -> RunSummary:
    """A run processes refused before it started (422), with its issues."""
    messages = [
        message
        for issue in issues
        if (message := _clip(issue.get("message"))) is not None
    ]
    return RunSummary(
        workflow_id=workflow_id,
        status="refused",
        steps=[],
        saved=[],
        issues=messages[:MAX_ISSUES],
        note=REFUSED,
    )


def latest_job(jobs: Any, workflow_id: str) -> dict[str, Any] | None:
    """The newest workflow_runner job of ``workflow_id`` in processes' job list
    (``GET /jobs``: the user's jobs of the last three days)."""
    rows = jobs.get("jobs") if isinstance(jobs, Mapping) else None
    found = [
        row
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
        and row.get("processID") == RUNNER
        and isinstance(row.get("jobID"), str)
        and str(_mapping(row.get("inputs")).get("workflow_id")) == workflow_id
    ]
    if not found:
        return None
    return max(found, key=lambda row: str(row.get("created") or ""))


def is_active(job: Mapping[str, Any]) -> bool:
    return job.get("status") in ("accepted", "running")


def unnamed_active(jobs: Any) -> bool:
    """Whether processes' job list holds an active workflow_runner job without
    its inputs (processes leaves them out when it could not read the job's
    details), which may be a run of any workflow."""
    rows = jobs.get("jobs") if isinstance(jobs, Mapping) else None
    return any(
        isinstance(row, dict)
        and row.get("processID") == RUNNER
        and is_active(row)
        and not isinstance(row.get("inputs"), Mapping)
        for row in (rows if isinstance(rows, list) else [])
    )


def run_part(
    summary: RunSummary, *, project_id: str, started_here: bool, card_id: str | None
) -> dict[str, Any]:
    """The ``workflow-run`` data part of a run: what the dock shows and what
    ``ConversationRuns.from_stored`` reads back."""
    return {
        "workflow_id": summary.workflow_id,
        "project_id": project_id,
        "job_id": summary.job_id,
        "status": summary.status,
        "started": started_here,
        "card_id": card_id,
        "done": sum(1 for step in summary.steps if step.status in _ENDED),
        "total": len(summary.steps),
        "step": next((s.name for s in summary.steps if s.status == "running"), None),
        "started_at": summary.started,
        "saved": len(summary.saved),
    }


def started_part(
    *, workflow_id: str, project_id: str, job_id: str, total: int, card_id: str | None
) -> dict[str, Any]:
    """The part of a run this conversation just started, sent before its first
    status: the conversation records the job even if that read fails."""
    return {
        "workflow_id": workflow_id,
        "project_id": project_id,
        "job_id": job_id,
        "status": "running",
        "started": True,
        "card_id": card_id,
        "done": 0,
        "total": total,
        "step": None,
        "started_at": None,
        "saved": 0,
    }


def refused_part(
    *, workflow_id: str, project_id: str, total: int, card_id: str | None
) -> dict[str, Any]:
    """The part of a run processes refused before it started: no job, and the
    pick that allowed it, which ``ConversationRuns.from_stored`` reads as used."""
    return {
        "workflow_id": workflow_id,
        "project_id": project_id,
        "job_id": None,
        "status": "refused",
        "started": False,
        "card_id": card_id,
        "done": 0,
        "total": total,
        "step": None,
        "started_at": None,
        "saved": 0,
    }


@dataclass
class ConversationRuns:
    """What a conversation did with workflows. The tools add to it as they
    create and run, so later calls of the same answer see that too."""

    #: Workflows created in this conversation.
    created: set[str] = field(default_factory=set)
    #: Jobs this conversation started.
    started: set[str] = field(default_factory=set)
    #: Cards whose Run pick allowed a run already.
    used_cards: set[str] = field(default_factory=set)
    #: For each workflow created from a draft in this conversation, its
    #: draft's step and note ids -> their node ids: the node ids are derived
    #: with a salt of the create's own, so they cannot be derived again, and
    #: ``workflow_update`` takes either.
    step_ids: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def from_stored(cls, messages: Sequence[Mapping[str, Any]]) -> "ConversationRuns":
        """From ``Repository.list_messages`` rows: a create tool's part that
        returned names a created workflow, with its draft's ids when it was
        made from a draft; a ``workflow-run`` data part names a run, also for
        an answer stopped or interrupted while it waited."""
        runs = cls()
        for message in messages:
            if message.get("role") != "assistant":
                continue
            for part in message.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                if (
                    part.get("type") == "tool"
                    and part.get("tool_name") in CREATE_TOOLS
                    and part.get("state") == "output"
                ):
                    output = _mapping(part.get("output"))
                    workflow = _mapping(output.get("workflow"))
                    if isinstance(workflow.get("id"), str):
                        runs.created.add(workflow["id"])
                        ids = {
                            given: node
                            for given, node in _mapping(output.get("step_ids")).items()
                            if isinstance(given, str) and isinstance(node, str)
                        }
                        if ids:
                            runs.step_ids[workflow["id"]] = ids
                elif part.get("type") == "data" and part.get("name") == RUN_PART:
                    data = _mapping(part.get("data"))
                    if data.get("started") is True and isinstance(
                        data.get("job_id"), str
                    ):
                        runs.started.add(data["job_id"])
                    if isinstance(data.get("card_id"), str):
                        runs.used_cards.add(data["card_id"])
        return runs


def run_permission(
    runs: ConversationRuns,
    asks: AskHistory,
    workflow_id: str,
    config: Mapping[str, Any],
    latest_job_id: str | None,
) -> tuple[bool, str | None]:
    """Whether a run may start, and the card whose pick it uses up (None when
    there is none). Without asking: created in this conversation, and whose
    latest run, if any, this conversation started, since a run replaces the
    previous run's results: then an export that overwrites replaces only
    layers this conversation's own runs saved. Otherwise a pick of Run
    in a card that no run used yet: one pick, one run. A run that needs no
    card still uses up such a pick, so a pick never allows a later run it was
    not given for."""
    outstanding = next(
        (
            card_id
            for card_id in chosen_cards(asks, RUN_VALUE.format(workflow_id=workflow_id))
            if card_id not in runs.used_cards
        ),
        None,
    )
    if workflow_id in runs.created and (
        latest_job_id is None or latest_job_id in runs.started
    ):
        return True, outstanding
    if outstanding is not None:
        return True, outstanding
    return False, None
