"""The workflow suite's tasks from wf-14 on and the harness behind them: custom
SQL in the stand-ins (the check, the run), the rule that only a task that needs
SQL may use it, the new checks, and a right answer for each task. Scripted
models stand in for a provider, so no token is spent."""

import json
from collections.abc import Iterator
from typing import Any

import pytest

from assistant.config import AssistantSettings
from assistant.tools.testing import ScriptedModel
from assistant.workflows.draft import Draft, ProjectLayer, to_config
from evals.backends import (
    EDIT_WORKFLOW_ID,
    PROCESSES,
    STOP_DEPARTURES,
    VIEWER_PROJECT_ID,
    WF_PROJECT_ID,
    WORKFLOW_LAYERS,
    Backends,
    fixture_check,
    write_eval_catalog,
)
from evals.graders import Grade, grade
from evals.harness import Transcript, run_task
from evals.sql_backends import run_sql_steps
from evals.tasks import EvalTask, load_tasks
from tests.eval_workflow_answers import ANSWERS
from tests.test_eval_workflow import (
    _check_task,
    _fresh_cache,  # noqa: F401  (autouse fixture)
    _task,
)

NEW_IDS = [f"wf-{n:02d}" for n in range(14, 68)]
SQL_IDS = [
    "wf-17",
    "wf-18",
    "wf-24",
    "wf-38",
    "wf-39",
    "wf-40",
    "wf-41",
    "wf-44",
    "wf-45",
    "wf-57",
    "wf-58",
    "wf-60",
    "wf-61",
]
GERMAN = {
    "wf-15",
    "wf-16",
    "wf-17",
    "wf-19",
    "wf-21",
    "wf-22",
    "wf-26",
    "wf-28",
    "wf-46",
    "wf-49",
    "wf-54",
    "wf-58",
    "wf-60",
    "wf-64",
    "wf-65",
    "wf-66",
}


@pytest.fixture(scope="module")
def backends(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Backends]:
    path = tmp_path_factory.mktemp("eval-catalog-wf-sql")
    write_eval_catalog(path)
    backends = Backends(path)
    yield backends
    backends.close()


def _layers() -> dict[int, ProjectLayer]:
    return {
        layer.layer_project_id: ProjectLayer(
            layer.layer_project_id,
            layer.layer_id,
            layer.name,
            layer.layer_type,
            layer.geometry or None,
        )
        for layer in WORKFLOW_LAYERS
    }


def _config(draft: dict[str, Any]) -> dict[str, Any]:
    return to_config(
        Draft.model_validate(draft), layers=_layers(), regions={}, titles={}
    ).config


def _sql_draft(query: str, *, layers: tuple[int, ...] = (51,)) -> dict[str, Any]:
    steps: list[dict[str, Any]] = [
        {"id": f"in{n}", "kind": "dataset", "layer": layer}
        for n, layer in enumerate(layers, start=1)
    ]
    return {
        "name": "SQL",
        "steps": [
            *steps,
            {
                "id": "sql",
                "kind": "tool",
                "tool": "custom_sql",
                "settings": {"sql_query": query},
            },
            {"id": "save", "kind": "export", "name": "Result"},
        ],
        "connections": [
            *(
                {"from": f"in{n}", "to": "sql", "input": f"input_layer_{n}_id"}
                for n in range(1, len(layers) + 1)
            ),
            {"from": "sql", "to": "save"},
        ],
        "notes": [
            {"id": "why", "near": ["sql"], "text": "No standard tool does this."}
        ],
    }


def _codes(issues: list[dict[str, Any]]) -> list[tuple[str, str | None]]:
    return [(i["code"], i["field"]) for i in issues if i["level"] != "warning"]


# ---- the task file ------------------------------------------------------------


def test_the_suite_has_sixty_seven_tasks_and_the_sql_ones_say_so() -> None:
    tasks = load_tasks("workflow")
    assert [task.id for task in tasks] == [f"wf-{n:02d}" for n in range(1, 68)]
    assert [task.id for task in tasks if task.sql] == SQL_IDS
    german = {task.id for task in tasks[13:] if task.locale == "de"}
    assert german == GERMAN | {"wf-29", "wf-33"}
    # About a third of the new tasks are in German.
    assert 0.25 < len(german) / len(NEW_IDS) < 0.4


def test_every_task_that_does_not_need_sql_forbids_it() -> None:
    for task in load_tasks("workflow"):
        has_rule = any(check.kind == "no_sql" for check in task.checks)
        assert has_rule is (not task.sql), task.id
    # The rule is no check of the task files: it is added when a task loads.
    text = (load_tasks.__globals__["TASK_FILES"]["workflow"]).read_text("utf-8")
    assert "no_sql" not in text


def test_a_task_that_needs_sql_asks_for_a_sql_step() -> None:
    base = {
        "id": "wf-99",
        "suite": "workflow",
        "context": {
            "surface": "project.workflows",
            "project_id": WF_PROJECT_ID,
        },
        "prompt": "x y z",
        "sql": True,
    }
    with pytest.raises(ValueError, match="custom_sql in tools"):
        EvalTask.model_validate(
            {**base, "checks": [{"kind": "workflow_created", "tools": ["join"]}]}
        )
    task = EvalTask.model_validate(
        {**base, "checks": [{"kind": "workflow_created", "tools": ["custom_sql"]}]}
    )
    assert [c.kind for c in task.checks] == ["workflow_created"]
    with pytest.raises(ValueError, match="only a workflow task"):
        EvalTask.model_validate(
            {
                **base,
                "id": "proj-99",
                "suite": "project",
                "checks": [{"kind": "language", "expected": "en"}],
            }
        )


def test_the_right_answers_cover_every_new_task() -> None:
    assert sorted(ANSWERS) == NEW_IDS


# ---- one project per task -------------------------------------------------------

ORIGINAL_LAYERS = [31, 32, 33, 34, 35]
BUSY_IDS = ["wf-64", "wf-65", "wf-66", "wf-67"]


def _used_layers(task_id: str) -> set[int]:
    """The layers the task's right answer names in its calls."""
    used: set[int] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "layer" and isinstance(item, int):
                    used.add(item)
                else:
                    walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    if task_id in ANSWERS:
        walk(ANSWERS[task_id][0])
    return used


def test_every_workflow_task_lists_the_layers_its_project_holds() -> None:
    known = {layer.layer_project_id for layer in WORKFLOW_LAYERS}
    tasks = {task.id: task for task in load_tasks("workflow")}
    for task in tasks.values():
        assert task.layers is not None, task.id
        assert set(task.layers) <= known, task.id
    # The original tasks keep the layers they had before the others were added
    # (wf-09 starts in the empty Munich project).
    for n in range(1, 14):
        expected = [] if n == 9 else ORIGINAL_LAYERS
        assert tasks[f"wf-{n:02d}"].layers == expected, n
    # Each later task holds the layers its right answer and its checks name,
    # and no school layer but the one it means.
    for task_id in NEW_IDS:
        task = tasks[task_id]
        assert task.layers is not None
        assert _used_layers(task_id) <= set(task.layers), task_id
        for check in task.checks:
            named = getattr(check, "layers", None) or []
            assert set(named) <= set(task.layers), task_id
        if task_id not in BUSY_IDS:
            assert len(task.layers) <= 4, task_id
            assert 32 not in task.layers, task_id
    # The busy tasks hold every layer, and ask what an earlier task asks.
    for task_id in BUSY_IDS:
        assert set(tasks[task_id].layers or []) == known | set(ORIGINAL_LAYERS), task_id


async def test_a_task_project_shows_only_its_listed_layers(
    backends: Backends,
) -> None:
    held = [51, 53]
    services, _, _ = backends.clients(layers=held)
    try:
        by_project = {layer.layer_project_id: layer for layer in WORKFLOW_LAYERS}
        for project_id in (WF_PROJECT_ID, VIEWER_PROJECT_ID):
            listed = (
                await services.core.get(f"/api/v2/project/{project_id}/layer")
            ).json()
            assert [row["id"] for row in listed] == held
            mapped = (
                await services.core.get(f"/api/v2/project/{project_id}/map")
            ).json()
            assert json.dumps(mapped).count("Schulen") == 0
        for entry, layer in by_project.items():
            queryables = await services.geoapi.get(
                f"/collections/{layer.layer_id}/queryables"
            )
            assert (queryables.status_code == 200) is (entry in held), entry
            counted = await services.processes.post(
                "/processes/feature-count/execution",
                json={"inputs": {"collection": layer.layer_id}},
            )
            assert (counted.status_code == 200) is (entry in held), entry
    finally:
        await services.aclose()
    # No list: all layers, as the other suites' tests build them.
    everything, _, _ = backends.clients()
    try:
        listed = (
            await everything.core.get(f"/api/v2/project/{WF_PROJECT_ID}/layer")
        ).json()
        assert len(listed) == len(WORKFLOW_LAYERS)
    finally:
        await everything.aclose()


async def test_an_empty_list_starts_from_an_empty_project(backends: Backends) -> None:
    services, _, _ = backends.clients(layers=[])
    try:
        listed = (
            await services.core.get(f"/api/v2/project/{WF_PROJECT_ID}/layer")
        ).json()
        assert listed == []
    finally:
        await services.aclose()


# ---- the stand-in check -------------------------------------------------------


def test_custom_sql_is_listed_hidden_and_described_like_processes() -> None:
    for language in ("en", "de"):
        [listed] = [p for p in PROCESSES["list"][language] if p["id"] == "custom_sql"]
        assert listed["x-ui-toolbox-hidden"] is True
    described = PROCESSES["descriptions"]["custom_sql"]
    assert "sql_query" in described["inputs"]
    assert {"difference", "merge", "heatmap_2sfca"} <= set(PROCESSES["descriptions"])


def test_the_check_passes_a_query_over_a_datasets_fields() -> None:
    draft = _sql_draft("SELECT *, abfahrten * 2 AS doppelt FROM input_1")
    assert _codes(fixture_check(_config(draft))) == []


def test_the_check_finds_a_column_the_dataset_lacks() -> None:
    issues = fixture_check(_config(_sql_draft("SELECT haltestelle FROM input_1")))
    assert _codes(issues) == [("sql_invalid", "sql_query")]
    [issue] = issues
    assert "haltestelle" in issue["params"]["reason"]
    assert issue["message"].startswith("Custom SQL: the SQL query does not run: ")


def test_the_check_finds_syntax_a_table_and_a_second_input_nobody_connected() -> None:
    assert _codes(fixture_check(_config(_sql_draft("SELEKT 1")))) == [
        ("sql_invalid", "sql_query")
    ]
    assert _codes(fixture_check(_config(_sql_draft("SELECT * FROM other")))) == [
        ("sql_invalid", "sql_query")
    ]
    two = _sql_draft("SELECT * FROM input_1 JOIN input_2 ON true")
    assert _codes(fixture_check(_config(two))) == [("sql_invalid", "sql_query")]
    # Nothing but a SELECT is run.
    assert _codes(fixture_check(_config(_sql_draft("DROP TABLE input_1")))) == [
        ("sql_invalid", "sql_query")
    ]


def test_the_check_reads_the_columns_of_the_inputs_and_of_a_sql_step_before() -> None:
    both = _sql_draft(
        "SELECT s.name, k.plaetze FROM input_1 s CROSS JOIN input_2 k",
        layers=(51, 56),
    )
    assert _codes(fixture_check(_config(both))) == []
    wrong = _sql_draft(
        "SELECT s.name, abfahrten_je_kita FROM input_1 s CROSS JOIN input_2 k",
        layers=(51, 56),
    )
    assert _codes(fixture_check(_config(wrong))) == [("sql_invalid", "sql_query")]
    chained = _sql_draft("SELECT name, abfahrten AS n FROM input_1")
    chained["steps"].insert(
        -1,
        {
            "id": "second",
            "kind": "tool",
            "tool": "custom_sql",
            "settings": {"sql_query": "SELECT name, missing FROM input_1"},
        },
    )
    chained["connections"] = [
        {"from": "in1", "to": "sql", "input": "input_layer_1_id"},
        {"from": "sql", "to": "second", "input": "input_layer_1_id"},
        {"from": "second", "to": "save"},
    ]
    chained["notes"][0]["near"] = ["sql", "second"]
    assert _codes(fixture_check(_config(chained))) == [("sql_invalid", "sql_query")]


def test_the_check_judges_no_column_of_a_tools_result() -> None:
    draft = {
        "name": "SQL after a catchment",
        "steps": [
            {"id": "shops", "kind": "dataset", "layer": 34},
            {
                "id": "walk",
                "kind": "tool",
                "tool": "catchment_area_v2",
                "settings": {"routing_mode": "walking", "max_cost": 10, "steps": 1},
            },
            {
                "id": "sql",
                "kind": "tool",
                "tool": "custom_sql",
                "settings": {"sql_query": "SELECT whatever FROM input_1"},
            },
        ],
        "connections": [
            {"from": "shops", "to": "walk", "input": "starting_points"},
            {"from": "walk", "to": "sql", "input": "input_layer_1_id"},
        ],
    }
    assert _codes(fixture_check(_config(draft))) == []
    # The syntax is judged all the same.
    draft["steps"][2]["settings"]["sql_query"] = "SELEKT 1"
    assert _codes(fixture_check(_config(draft))) == [("sql_invalid", "sql_query")]


def test_an_empty_query_and_a_variable_are_not_judged() -> None:
    assert _codes(fixture_check(_config(_sql_draft("")))) == []
    with_variable = _sql_draft("SELECT * FROM input_1 WHERE abfahrten > {{@min}}")
    with_variable["variables"] = [{"name": "min", "type": "number", "defaultValue": 5}]
    assert _codes(fixture_check(_config(with_variable))) == []


# ---- the stand-in run ---------------------------------------------------------


def _run(draft: dict[str, Any]) -> dict[str, Any]:
    config = _config(draft)
    layers = {layer.layer_id: layer for layer in WORKFLOW_LAYERS}
    runs = run_sql_steps(config, layers.get)
    [node] = [n for n in config["nodes"] if n["data"].get("processId") == "custom_sql"]
    result = runs[node["id"]]
    assert result.error is None, result.error
    assert result.table is not None
    return {
        "fields": dict(result.table.fields),
        "rows": [
            {k: v for k, v in row.items() if not k.startswith("_")}
            for row in result.table.rows
        ],
        "geometry": result.table.geometry,
    }


def test_a_run_executes_the_query_over_the_fixture_features() -> None:
    result = _run(
        _sql_draft(
            "SELECT name, abfahrten FROM input_1 ORDER BY abfahrten DESC LIMIT 5"
        )
    )
    assert [row["abfahrten"] for row in result["rows"]] == list(STOP_DEPARTURES[:5])
    assert result["fields"] == {"name": "string", "abfahrten": "integer"}
    classes = _run(
        _sql_draft(
            "SELECT *, CASE WHEN abfahrten >= 300 THEN 'A' WHEN abfahrten >= 100 "
            "THEN 'B' ELSE 'C' END AS klasse FROM input_1"
        )
    )
    counted = {k: sum(r["klasse"] == k for r in classes["rows"]) for k in "ABC"}
    assert counted == {"A": 4, "B": 8, "C": 4}
    assert classes["geometry"] == "point"
    assert classes["fields"]["klasse"] == "string"


def test_a_run_applies_the_dataset_filter_and_the_variables() -> None:
    draft = _sql_draft("SELECT count(*) AS n FROM input_1 WHERE abfahrten >= {{@min}}")
    draft["variables"] = [{"name": "min", "type": "number", "defaultValue": 300}]
    draft["steps"][0]["filter"] = {
        "where": [{"field": "art", "op": "=", "value": "Bahn"}]
    }
    [row] = _run(draft)["rows"]
    bahn = [d for n, d in enumerate(STOP_DEPARTURES, start=1) if n % 4 == 2]
    assert row["n"] == sum(d >= 300 for d in bahn)


def test_a_run_reads_two_inputs_and_a_sql_step_before() -> None:
    draft = _sql_draft(
        "SELECT count(*) AS n FROM input_1 CROSS JOIN input_2", layers=(51, 56)
    )
    assert _run(draft)["rows"] == [{"n": len(STOP_DEPARTURES) * 8}]
    chained = _sql_draft("SELECT name, abfahrten FROM input_1")
    chained["steps"].insert(
        -1,
        {
            "id": "top",
            "kind": "tool",
            "tool": "custom_sql",
            "settings": {"sql_query": "SELECT max(abfahrten) AS top FROM input_1"},
        },
    )
    chained["connections"] = [
        {"from": "in1", "to": "sql", "input": "input_layer_1_id"},
        {"from": "sql", "to": "top", "input": "input_layer_1_id"},
        {"from": "top", "to": "save"},
    ]
    config = _config(chained)
    layers = {layer.layer_id: layer for layer in WORKFLOW_LAYERS}
    runs = run_sql_steps(config, layers.get)
    [last] = [
        n["id"]
        for n in config["nodes"]
        if "max(" in (n["data"].get("config") or {}).get("sql_query", "")
    ]
    assert runs[last].table is not None
    assert runs[last].table.rows[0]["top"] == STOP_DEPARTURES[0]


def test_a_sql_step_after_a_catchment_reads_its_drawn_rings() -> None:
    """With no network to route on, the stand-in draws the catchment a SQL
    step reads (tool_backends.DRAWN_FOR_SQL): one ring per step."""
    config = _config(
        {
            "name": "After a catchment",
            "steps": [
                {"id": "shops", "kind": "dataset", "layer": 34},
                {
                    "id": "walk",
                    "kind": "tool",
                    "tool": "catchment_area_v2",
                    "settings": {"routing_mode": "walking", "max_cost": 10, "steps": 1},
                },
                {
                    "id": "sql",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {"sql_query": "SELECT * FROM input_1"},
                },
            ],
            "connections": [
                {"from": "shops", "to": "walk", "input": "starting_points"},
                {"from": "walk", "to": "sql", "input": "input_layer_1_id"},
            ],
        }
    )
    layers = {layer.layer_id: layer for layer in WORKFLOW_LAYERS}
    [result] = run_sql_steps(config, layers.get).values()
    assert result.error is None and result.table is not None
    assert [row["cost_step"] for row in result.table.rows] == [10]


# ---- the rule and the new checks through the harness ---------------------------


async def _graded(
    task_id: str,
    calls: list[tuple[str, dict[str, Any]]],
    answer: str,
    backends: Backends,
    settings: AssistantSettings,
) -> tuple[Transcript, dict[str, Grade]]:
    task = _task(task_id)
    model = ScriptedModel(calls=calls, answer=answer)
    transcript = await run_task(task, model.model, backends, settings)
    assert transcript.error is None, transcript.error
    return transcript, {
        g.check + str(n): g
        for n, g in enumerate(await grade(task, transcript, backends))
    }


@pytest.mark.parametrize("task_id", NEW_IDS)
async def test_the_right_answer_passes_every_check_of_its_task(
    task_id: str, backends: Backends, settings: AssistantSettings
) -> None:
    calls, answer = ANSWERS[task_id]
    task = _task(task_id)
    model = ScriptedModel(calls=calls, answer=answer)
    transcript = await run_task(task, model.model, backends, settings)
    assert transcript.error is None, transcript.error
    failed = [(c.name, c.result) for c in transcript.tool_calls if c.failed]
    assert failed == [], failed
    grades = await grade(task, transcript, backends)
    wrong = [(g.check, g.detail) for g in grades if g.passed is False]
    assert wrong == [], wrong
    # A judge check is decided by the judge.
    assert all(g.passed is None for g in grades if g.check == "judge")
    assert any(g.check == "no_sql" for g in grades) is (task_id not in SQL_IDS)


@pytest.mark.parametrize("task_id", NEW_IDS)
async def test_an_answer_that_does_nothing_passes_no_task(
    task_id: str, backends: Backends, settings: AssistantSettings
) -> None:
    task = _task(task_id)
    model = ScriptedModel(calls=[], answer="Done.")
    transcript = await run_task(task, model.model, backends, settings)
    grades = await grade(task, transcript, backends)
    assert any(g.passed is False for g in grades), grades


async def test_a_sql_step_in_a_task_that_needs_none_fails_it(
    backends: Backends, settings: AssistantSettings
) -> None:
    draft = _sql_draft(
        "SELECT * FROM input_1 WHERE art = 'Tram' OR art = 'Bahn'", layers=(51,)
    )
    draft["steps"][0]["filter"] = None
    transcript, graded = await _graded(
        "wf-19",
        [
            (
                "workflow_create",
                {"draft": _sql_draft("SELECT *, 1 AS x FROM input_1", layers=(31,))},
            )
        ],
        "Der Workflow zeigt die Grundschulen.",
        backends,
        settings,
    )
    assert graded["no_sql3"].passed is False, graded
    assert (
        "Custom SQL" in graded["no_sql3"].detail
        or "custom_sql" in graded["no_sql3"].detail
    )
    assert graded["workflow_created0"].passed is False


async def test_a_sql_step_added_to_the_open_workflow_fails_a_task_without_sql(
    backends: Backends, settings: AssistantSettings
) -> None:
    edit = {
        "workflow_id": EDIT_WORKFLOW_ID,
        "operations": [
            {
                "op": "add_step",
                "step": {"id": "people", "kind": "dataset", "layer": 33},
            },
            {
                "op": "add_step",
                "step": {
                    "id": "count",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {"sql_query": "SELECT count(*) AS n FROM input_1"},
                },
            },
            {
                "op": "connect",
                "from": "people",
                "to": "count",
                "input": "input_layer_1_id",
            },
            {"op": "add_note", "id": "why", "text": "Counts the residents."},
        ],
    }
    transcript, graded = await _graded(
        "wf-21",
        [
            ("workflow_get", {"workflow_id": EDIT_WORKFLOW_ID}),
            ("workflow_update", edit),
        ],
        "Ich habe einen Schritt hinzugefügt.",
        backends,
        settings,
    )
    assert graded["no_sql3"].passed is False, [g.detail for g in graded.values()]
    # The same edit without SQL passes the rule.
    calls, answer = ANSWERS["wf-21"]
    _, ok = await _graded("wf-21", calls, answer, backends, settings)
    assert ok["no_sql3"].passed is True


async def test_a_task_that_needs_sql_does_not_pass_without_it(
    backends: Backends, settings: AssistantSettings
) -> None:
    draft = json.loads(json.dumps(ANSWERS["wf-44"][0][1][1]["draft"]))
    draft["steps"][1] = {
        "id": "top",
        "kind": "tool",
        "tool": "buffer",
        "settings": {"distances": [100]},
    }
    draft["notes"] = []
    _, graded = await _graded(
        "wf-44",
        [("workflow_create", {"draft": draft})],
        "The 5th stop has 290 departures.",
        backends,
        settings,
    )
    assert graded["workflow_created0"].passed is False


async def test_a_run_saves_the_rows_of_its_sql_step(
    backends: Backends, settings: AssistantSettings
) -> None:
    calls, _ = ANSWERS["wf-44"]
    task = _task("wf-44")
    model = ScriptedModel(calls=calls, answer="The 5th stop has 290 departures.")
    transcript = await run_task(task, model.model, backends, settings)
    assert transcript.error is None, transcript.error
    run = next(c for c in transcript.tool_calls if c.name == "workflow_run")
    assert not run.failed, run.result
    assert "5" in json.dumps(run.result)
    layers = [
        row
        for request in transcript.requests["core"]
        if request.url.path.endswith("/layer")
        for row in [request]
    ]
    assert layers  # the project's layers were listed after the run


async def test_a_sql_run_that_fails_at_run_time_fails_the_job(
    backends: Backends, settings: AssistantSettings
) -> None:
    # Passes the check (an input's column types are not known), fails in DuckDB.
    draft = _sql_draft("SELECT name + 1 AS broken FROM input_1")
    task = _task("wf-44")
    model = ScriptedModel(
        calls=[
            ("workflow_create", {"draft": draft}),
            ("workflow_run", {"workflow_id": "0b6f0000-0000-0000-0000-000000000001"}),
        ],
        answer="The run failed.",
    )
    transcript = await run_task(task, model.model, backends, settings)
    assert transcript.error is None, transcript.error
    run = next(c for c in transcript.tool_calls if c.name == "workflow_run")
    assert "failed" in json.dumps(run.result).lower(), run.result


# ---- the new checks, one by one ------------------------------------------------


def _created_check(**fields: Any) -> EvalTask:
    return _check_task(json.dumps({"kind": "workflow_created", **fields}))


def _saved(config: dict[str, Any]) -> tuple[Any, list[dict[str, Any]], dict[str, Any]]:
    from evals.harness import ToolCall

    call = ToolCall(
        "workflow_create",
        {},
        {"workflow": {"id": "w1", "name": "W", "project_id": "p"}, "open_issues": []},
        False,
    )
    return (
        call,
        [{"id": "w1", "name": "W", "project_id": "p", "config": config}],
        config,
    )


async def _passes(task: EvalTask, config: dict[str, Any], backends: Backends) -> bool:
    from tests.test_eval_workflow import _transcript

    call, saved, _ = _saved(config)
    [graded] = await grade(task, _transcript([call], saved=saved), backends)
    return graded.passed is True


async def test_the_created_check_reads_settings_filters_sql_variables_and_notes(
    backends: Backends,
) -> None:
    answers: Any = ANSWERS
    sql_config = _config(answers["wf-18"][0][1][1]["draft"])
    assert await _passes(
        _created_check(
            tools=["custom_sql"],
            variables_min=3,
            sql_has=[r"\{\{@w_", "ROW_NUMBER", "qualify"],
            notes_min=1,
            tools_not=["join"],
        ),
        sql_config,
        backends,
    )
    for wrong in (
        {"variables_min": 4},
        {"sql_has": ["NTILE"]},
        {"notes_min": 2},
        {"tools_not": ["custom_sql"]},
        {"notes_forbid": "weights"},
        {"settings": {"custom_sql": {"result_layer_name": "x"}}},
        {"settings_one_of": {"custom_sql": {"result_layer_name": ["x"]}}},
        {"notes_per_tool_step": True, "notes_min": 3},
    ):
        assert not await _passes(_created_check(**wrong), sql_config, backends), wrong
    filtered = _config(answers["wf-25"][0][1][1]["draft"])
    assert await _passes(
        _created_check(filters={"59": {"heizung": ["Öl"], "baujahr": []}}),
        filtered,
        backends,
    )
    assert not await _passes(
        _created_check(filters={"59": {"heizung": ["Gas"]}}), filtered, backends
    )
    assert not await _passes(
        _created_check(filters={"59": {"material": []}}), filtered, backends
    )
    assert not await _passes(
        _created_check(filters={"31": {"schulart": []}}), filtered, backends
    )


async def test_the_updated_check_reads_added_steps_unchanged_steps_and_names(
    backends: Backends, settings: AssistantSettings
) -> None:
    calls, answer = ANSWERS["wf-21"]
    _, graded = await _graded("wf-21", calls, answer, backends, settings)
    assert graded["workflow_updated1"].passed is True
    # A change of an existing step is no addition and changes a step.
    edit = {
        "workflow_id": EDIT_WORKFLOW_ID,
        "operations": [
            {"op": "set_settings", "id": "tool-walk", "settings": {"max_cost": 10}},
        ],
    }
    _, graded = await _graded(
        "wf-21",
        [
            ("workflow_get", {"workflow_id": EDIT_WORKFLOW_ID}),
            ("workflow_update", edit),
        ],
        "Ich habe es geändert.",
        backends,
        settings,
    )
    detail = graded["workflow_updated1"].detail
    assert graded["workflow_updated1"].passed is False
    assert "added" in detail and "tool-walk" in detail, detail
    # Another export name counts as renamed, the same name does not.
    calls, answer = ANSWERS["wf-42"]
    _, graded = await _graded("wf-42", calls, answer, backends, settings)
    assert graded["workflow_updated1"].passed is True, graded["workflow_updated1"]
    keep = {
        "workflow_id": EDIT_WORKFLOW_ID,
        "operations": [
            {
                "op": "set_settings",
                "id": "tool-walk",
                "settings": {"routing_mode": "bicycle"},
            },
        ],
    }
    _, graded = await _graded(
        "wf-42",
        [
            ("workflow_get", {"workflow_id": EDIT_WORKFLOW_ID}),
            ("workflow_update", keep),
        ],
        "Geändert.",
        backends,
        settings,
    )
    assert "no export step renamed" in graded["workflow_updated1"].detail


async def test_a_part_done_in_one_of_several_ways_needs_one_of_them(
    backends: Backends, settings: AssistantSettings
) -> None:
    calls, answer = ANSWERS["wf-46"]
    draft = json.loads(json.dumps(calls[1][1]["draft"]))
    # Merged by a dissolve step instead of the buffer's setting.
    draft["steps"][1]["settings"].pop("polygon_union")
    draft["steps"].insert(
        2, {"id": "one", "kind": "tool", "tool": "dissolve", "settings": {}}
    )
    draft["connections"] = [
        {"from": "schools", "to": "buffer", "input": "input_layer_id"},
        {"from": "buffer", "to": "one", "input": "input_layer_id"},
        {"from": "one", "to": "save"},
    ]
    _, graded = await _graded(
        "wf-46", [("workflow_create", {"draft": draft})], answer, backends, settings
    )
    assert graded["workflow_created0"].passed is True, graded["workflow_created0"]
    # Neither merged by the setting nor dissolved.
    draft["steps"].pop(2)
    draft["connections"] = [
        {"from": "schools", "to": "buffer", "input": "input_layer_id"},
        {"from": "buffer", "to": "save"},
    ]
    _, graded = await _graded(
        "wf-46", [("workflow_create", {"draft": draft})], answer, backends, settings
    )
    assert graded["workflow_created0"].passed is False
    assert "alternatives" in graded["workflow_created0"].detail


def test_an_alternative_sets_only_fields_of_the_check() -> None:
    with pytest.raises(ValueError, match="no field"):
        _created_check(alternatives=[{"nothing": 1}])


async def test_the_custom_sql_stand_ins_do_not_change_the_other_checks() -> None:
    # The fixture check still refuses what it refused before.
    config = _config(
        {
            "name": "Walk",
            "steps": [
                {"id": "shops", "kind": "dataset", "layer": 34},
                {
                    "id": "walk",
                    "kind": "tool",
                    "tool": "catchment_area_v2",
                    "settings": {"routing_mode": "foot"},
                },
            ],
            "connections": [
                {"from": "shops", "to": "walk", "input": "starting_points"}
            ],
        }
    )
    assert _codes(fixture_check(config)) == [("setting_invalid", "routing_mode")]


def _only_created(task_id: str) -> EvalTask:
    """The task's workflow_created check on its own."""
    [check] = [c for c in _task(task_id).checks if c.kind == "workflow_created"]
    return _created_check(**check.model_dump(exclude={"kind", "turn"}, mode="json"))


async def test_the_created_check_reads_the_operator_and_value_of_a_condition(
    backends: Backends,
) -> None:
    filtered = _config(ANSWERS["wf-25"][0][1][1]["draft"])
    task = _only_created("wf-25")
    assert await _passes(task, filtered, backends)
    for node in filtered["nodes"]:
        for expression in (node["data"].get("filter") or {}).get("expressions") or []:
            if expression["attribute"] == "waermebedarf":
                expression["expression"] = "is_less_than"
    assert not await _passes(task, filtered, backends)
    assert not await _passes(
        _created_check(conditions={"59": [["heizung", "is", "Gas"]]}),
        _config(ANSWERS["wf-25"][0][1][1]["draft"]),
        backends,
    )


async def test_a_setting_a_step_leaves_out_is_the_default_of_the_tool(
    backends: Backends,
) -> None:
    draft = json.loads(json.dumps(ANSWERS["wf-14"][0][1][1]["draft"]))
    for step in draft["steps"]:
        step.get("settings", {}).pop("pt_day", None)
    config = _config(draft)
    assert "pt_day" not in json.dumps(config)
    assert await _passes(_only_created("wf-14"), config, backends)
    assert not await _passes(
        _created_check(settings={"catchment_area_v2": {"pt_day": "sunday"}}),
        config,
        backends,
    )


async def test_sql_written_and_removed_again_passes_the_no_sql_rule(
    backends: Backends,
) -> None:
    from evals.harness import ToolCall
    from tests.test_eval_workflow import _transcript

    plain = _config(ANSWERS["wf-19"][0][1][1]["draft"])
    sql = _config(_sql_draft("SELECT * FROM input_1", layers=(31,)))
    call = ToolCall("workflow_create", {}, {}, False)
    task = _task("wf-19")

    async def verdict(*configs: dict[str, Any]) -> bool | None:
        rows = [
            {"id": "w1", "name": "W", "project_id": "p", "config": c} for c in configs
        ]
        grades = await grade(task, _transcript([call], saved=rows), backends)
        return next(g.passed for g in grades if g.check == "no_sql")

    assert await verdict(sql, plain) is True
    assert await verdict(plain, sql) is False


# ---- the SQL stand-in's edges ---------------------------------------------------


def _run_result(draft: dict[str, Any]) -> Any:
    config = _config(draft)
    layers = {layer.layer_id: layer for layer in WORKFLOW_LAYERS}
    runs = run_sql_steps(config, layers.get)
    [node] = [n for n in config["nodes"] if n["data"].get("processId") == "custom_sql"]
    return runs[node["id"]]


def test_a_filter_operator_the_run_does_not_know_fails_the_job() -> None:
    draft = _sql_draft("SELECT * FROM input_1")
    draft["steps"][0]["filter"] = {"where": [{"field": "art", "op": "=", "value": "x"}]}
    config = _config(draft)
    for node in config["nodes"]:
        for expression in (node["data"].get("filter") or {}).get("expressions") or []:
            expression["expression"] = "is_roughly"
    layers = {layer.layer_id: layer for layer in WORKFLOW_LAYERS}
    [result] = run_sql_steps(config, layers.get).values()
    assert result.table is None and "is_roughly" in (result.error or "")


def test_decimal_and_small_integer_results_have_number_types() -> None:
    result = _run_result(
        _sql_draft(
            "SELECT CAST(abfahrten AS DECIMAL(18, 3)) AS d, "
            "CAST(abfahrten AS SMALLINT) AS s, CAST(abfahrten AS UBIGINT) AS u "
            "FROM input_1"
        )
    )
    assert result.error is None
    assert dict(result.table.fields) == {"d": "number", "s": "integer", "u": "integer"}


def test_a_query_cannot_read_files() -> None:
    result = _run_result(_sql_draft("SELECT * FROM read_csv('/etc/passwd')"))
    assert result.table is None and result.error


def test_a_table_layer_gives_the_check_no_geometry_column() -> None:
    table = _sql_draft("SELECT geometry FROM input_1", layers=(74,))
    assert _codes(fixture_check(_config(table))) == [("sql_invalid", "sql_query")]
    features = _sql_draft("SELECT geometry FROM input_1", layers=(51,))
    assert _codes(fixture_check(_config(features))) == []
