"""Custom SQL steps in the workflow builder: the tool is offered although the
web toolbox hides it, a draft with a SQL step converts to a valid node, SQL the
assistant must not accept is refused, a standard tool's job is flagged, and
each SQL step needs a note saying why."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant.context import parse_context
from assistant.tools.runtime import InputInvalid, ToolEnv, execute
from assistant.tools.testing import Recorder, fake_clients, tool_env
from assistant.tools.workflow_tools import (
    DESCRIBE_TOOL,
    WORKFLOW_TOOL_LIST,
    clear_description_cache,
)
from assistant.tools.workflows import CHECK_DRAFT, CREATE
from assistant.workflows.draft import Draft
from assistant.workflows.sql_steps import sql_advice, sql_note_issues

FIXTURES = Path(__file__).parent / "fixtures"
PROCESSES: dict[str, Any] = json.loads(
    (FIXTURES / "process_descriptions.json").read_text(encoding="utf-8")
)
SQL: dict[str, Any] = json.loads(
    (FIXTURES / "custom_sql_description.json").read_text(encoding="utf-8")
)
PROJECT = "00000000-0000-0000-0000-0000000005e4"
PAGE = parse_context({"surface": "project.workflows", "project_id": PROJECT})
LAYERS = [
    {
        "id": 31,
        "layer_id": "e2000000-0000-0000-0000-000000000031",
        "name": "Schools",
        "type": "feature",
    },
    {
        "id": 33,
        "layer_id": "e2000000-0000-0000-0000-000000000033",
        "name": "Districts",
        "type": "feature",
    },
]
#: Hidden from the toolbox, and not the one exception.
OTHER_HIDDEN = {"id": "layer_copy", "title": "Layer Copy", "x-ui-toolbox-hidden": True}


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    clear_description_cache()
    yield
    clear_description_cache()


def _services() -> tuple[Recorder, Recorder, Recorder, Recorder]:
    core = Recorder(
        {
            ("GET", f"/api/v2/project/{PROJECT}/layer"): LAYERS,
            ("POST", f"/api/v2/project/{PROJECT}/workflow"): lambda request: (
                httpx.Response(
                    201,
                    json={
                        **json.loads(request.content),
                        "id": "0b6f0000-0000-0000-0000-00000000f10f",
                        "project_id": PROJECT,
                    },
                )
            ),
        }
    )
    processes = Recorder(
        {
            ("GET", "/processes"): {
                "processes": [*PROCESSES["list"]["en"], SQL["list"], OTHER_HIDDEN],
                "links": [],
            },
            ("GET", "/processes/custom_sql"): SQL["description"],
            **{
                ("GET", f"/processes/{tool}"): described
                for tool, described in PROCESSES["descriptions"].items()
            },
            ("POST", "/workflows/check"): {"issues": []},
        }
    )
    return core, processes, Recorder({}), Recorder({})


def _env(
    core: Recorder, processes: Recorder, geoapi: Recorder, catalog: Recorder
) -> ToolEnv:
    return tool_env(
        fake_clients(core=core, processes=processes, geoapi=geoapi, catalog=catalog),
        page=PAGE,
    )


def draft(
    sql: str = "SELECT *, CASE WHEN pupils > 100 THEN 'big' ELSE 'small' END AS size FROM input_1",
    *,
    notes: bool = True,
    settings: dict[str, Any] | None = None,
    first: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Schools into a SQL step, saved."""
    return {
        "name": "Schools by size",
        "steps": [
            {
                "id": "schools",
                "kind": "dataset",
                "label": "Schools",
                "layer": 31,
                **(first or {}),
            },
            {
                "id": "sql",
                "kind": "tool",
                "tool": "custom_sql",
                "label": "Size class",
                "settings": {"sql_query": sql, **(settings or {})},
            },
            {"id": "save", "kind": "export", "name": "Schools by size"},
        ],
        "connections": [
            {"from": "schools", "to": "sql", "input": "input_layer_1_id"},
            {"from": "sql", "to": "save"},
        ],
        "notes": [
            {
                "id": "why",
                "near": ["sql"],
                "text": "No standard tool classifies rows by a threshold.",
            }
        ]
        if notes
        else [],
    }


# -- the tool is offered ----------------------------------------------------------


async def test_the_tool_list_has_custom_sql_with_its_inputs_and_no_other_hidden_tool() -> (
    None
):
    env = _env(*_services())

    result = await execute(WORKFLOW_TOOL_LIST, env, {})

    tools = {tool["id"]: tool for tool in result["tools"]}
    assert "layer_copy" not in tools
    assert set(tools) == {*PROCESSES["descriptions"], "custom_sql"}
    assert [i["name"] for i in tools["custom_sql"]["layer_inputs"]] == [
        "input_layer_1_id",
        "input_layer_2_id",
        "input_layer_3_id",
    ]
    assert not any(i["required"] for i in tools["custom_sql"]["layer_inputs"])


async def test_describe_gives_the_query_setting_and_none_of_the_hidden_ones() -> None:
    env = _env(*_services())

    result = await execute(
        DESCRIBE_TOOL, env, {"tool_ids": ["custom_sql", "layer_copy"]}
    )

    [sql, other] = result["tools"]
    assert [setting["name"] for setting in sql["settings"]] == ["sql_query"]
    assert other["id"] == "layer_copy" and "settings" not in other


# -- a draft with a SQL step ------------------------------------------------------


async def test_a_draft_with_a_sql_step_becomes_a_node_fed_by_its_numbered_handles() -> (
    None
):
    core, processes, geoapi, catalog = _services()
    two = draft()
    two["steps"].insert(1, {"id": "districts", "kind": "dataset", "layer": 33})
    two["connections"].append(
        {"from": "districts", "to": "sql", "input": "input_layer_2_id"}
    )

    result = await execute(
        CHECK_DRAFT, _env(core, processes, geoapi, catalog), {"draft": two}
    )

    assert result["checked"] and result["blocking"] == 0, result
    [request] = [r for r in processes.requests if r.url.path == "/workflows/check"]
    body = json.loads(request.content)
    [node] = [n for n in body["nodes"] if n["data"].get("processId") == "custom_sql"]
    assert node["data"]["config"]["sql_query"].startswith("SELECT *, CASE")
    handles = sorted(
        e["targetHandle"] for e in body["edges"] if e["target"] == node["id"]
    )
    assert handles == ["input_layer_1_id", "input_layer_2_id"]


@pytest.mark.parametrize("name", ["additional_layers", "input_layer_2_filter"])
async def test_extra_layers_and_input_filters_stay_out_of_a_draft(name: str) -> None:
    extra = {
        name: [{"layerId": "x", "alias": "x"}] if name == "additional_layers" else {}
    }
    with pytest.raises(InputInvalid) as caught:
        await execute(CHECK_DRAFT, _env(*_services()), {"draft": draft(settings=extra)})

    assert name in caught.value.message
    assert "sql" in caught.value.message


async def test_a_sql_step_without_a_note_blocks_the_create() -> None:
    core, processes, geoapi, catalog = _services()
    env = _env(core, processes, geoapi, catalog)

    checked = await execute(CHECK_DRAFT, env, {"draft": draft(notes=False)})

    [issue] = [i for i in checked["issues"] if i["code"] == "sql_note_missing"]
    assert issue["level"] == "error" and issue["steps"] == ["sql"]
    assert checked["blocking"] == 1
    with pytest.raises(Exception) as caught:
        await execute(CREATE, env, {"draft": draft(notes=False)})
    assert "no note explains the SQL step" in str(caught.value)
    assert not [r for r in core.requests if r.method == "POST"]


async def test_a_sql_step_with_a_note_creates_without_a_warning() -> None:
    result = await execute(CREATE, _env(*_services()), {"draft": draft()})

    assert result["workflow"]["name"] == "Schools by size"
    assert not result.get("warnings")


async def test_the_advice_comes_back_with_the_check_and_the_create() -> None:
    plain = draft("SELECT * FROM input_1 WHERE pupils > 100")
    env = _env(*_services())

    checked = await execute(CHECK_DRAFT, env, {"draft": plain})
    created = await execute(CREATE, env, {"draft": plain})

    [issue] = [i for i in checked["issues"] if i["code"] == "sql_replaceable"]
    assert issue["level"] == "warning" and "filter" in issue["message"]
    assert checked["blocking"] == 0
    assert [w["code"] for w in created["warnings"]] == ["sql_replaceable"]


# -- which SQL a standard tool does -----------------------------------------------


def two_inputs(sql: str, *, second: str = "dataset") -> Draft:
    """Two datasets (the second may be a tool's result) into a SQL step."""
    steps: list[dict[str, Any]] = [
        {"id": "a", "kind": "dataset", "label": "A", "layer": 31},
        {"id": "b", "kind": "dataset", "label": "B", "layer": 33},
        {
            "id": "sql",
            "kind": "tool",
            "tool": "custom_sql",
            "settings": {"sql_query": sql},
        },
    ]
    return Draft.model_validate(
        {
            "name": "Two inputs",
            "steps": steps,
            "connections": [
                {"from": "a", "to": "sql", "input": "input_layer_1_id"},
                {"from": "b", "to": "sql", "input": "input_layer_2_id"},
            ],
        }
    )


def one_input(sql: str, source: dict[str, Any] | None = None) -> Draft:
    start = source or {"id": "a", "kind": "dataset", "label": "A", "layer": 31}
    return Draft.model_validate(
        {
            "name": "One input",
            "steps": [
                start,
                {
                    "id": "sql",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {"sql_query": sql},
                },
            ],
            "connections": [
                {"from": start["id"], "to": "sql", "input": "input_layer_1_id"}
            ],
        }
    )


def advice(model: Draft) -> list[str]:
    return [issue.message for issue in sql_advice(model, {"sql": "Step"})]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM input_1 WHERE pupils > 100",
        "SELECT * FROM input_1 WHERE kind = 'primary' AND pupils >= 100 AND district IN ('a', 'b')",
        "SELECT * FROM input_1 WHERE name ILIKE '%school%'",
    ],
)
def test_a_plain_filter_of_a_dataset_points_to_the_datasets_filter(sql: str) -> None:
    [message] = advice(one_input(sql))

    assert "dataset step 'a'" in message and "filter" in message
    assert message.startswith("Step: a standard tool does this step")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM input_1 WHERE pupils > {{@min}}",
        "SELECT * FROM input_1 WHERE kind = 'a' OR pupils > 5",
        "SELECT * FROM input_1 WHERE pupils > capacity",
        "SELECT * FROM input_1 WHERE kind NOT IN ('a')",
        "SELECT * FROM input_1 WHERE kind IS NOT NULL",
        "SELECT id, geometry FROM input_1 WHERE pupils > 5",
        "SELECT * FROM input_1 WHERE pupils > 5 ORDER BY pupils",
        "SELECT * FROM input_1 WHERE pupils > 5 LIMIT 10",
        "SELECT DISTINCT * FROM input_1 WHERE pupils > 5",
        "SELECT * FROM input_1 WHERE name LIKE '%school%'",
    ],
)
def test_a_filter_the_dataset_filter_cannot_do_is_left_alone(sql: str) -> None:
    assert advice(one_input(sql)) == []


def test_a_filter_after_a_tool_step_is_left_alone() -> None:
    model = Draft.model_validate(
        {
            "name": "After a buffer",
            "steps": [
                {"id": "a", "kind": "dataset", "label": "A", "layer": 31},
                {"id": "buf", "kind": "tool", "tool": "buffer"},
                {
                    "id": "sql",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {
                        "sql_query": "SELECT * FROM input_1 WHERE cost_step = 5"
                    },
                },
            ],
            "connections": [
                {"from": "a", "to": "buf", "input": "input_layer_id"},
                {"from": "buf", "to": "sql", "input": "input_layer_1_id"},
            ],
        }
    )

    assert advice(model) == []


def test_a_filter_of_a_dataset_left_open_is_left_alone() -> None:
    open_step = {"id": "a", "kind": "dataset", "label": "A", "layer": None}

    assert advice(one_input("SELECT * FROM input_1 WHERE pupils > 5", open_step)) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM input_1 UNION ALL SELECT * FROM input_2",
        "SELECT * FROM input_1 UNION ALL BY NAME SELECT * FROM input_2",
    ],
)
def test_a_plain_union_all_points_to_merge(sql: str) -> None:
    [message] = advice(two_inputs(sql))

    assert "merge" in message


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM input_1 UNION SELECT * FROM input_2",
        "SELECT *, 'a' AS src FROM input_1 UNION ALL SELECT *, 'b' AS src FROM input_2",
        "SELECT geometry FROM input_1 UNION ALL SELECT geometry FROM input_2",
        "SELECT * FROM input_1 WHERE pupils > 5 UNION ALL SELECT * FROM input_2",
        "SELECT * FROM input_1 UNION ALL SELECT * FROM input_1",
    ],
)
def test_a_union_that_does_more_than_stack_is_left_alone(sql: str) -> None:
    assert advice(two_inputs(sql)) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.*, b.name AS name FROM input_1 a JOIN input_2 b ON ST_Intersects(a.geometry, b.geometry)",
        "SELECT a.*, b.district FROM input_1 AS a LEFT JOIN input_2 AS b ON ST_Within(a.geometry, b.geometry)",
        "SELECT input_1.*, input_2.col FROM input_1 LEFT JOIN input_2 ON input_1.id = input_2.join_id",
    ],
)
def test_a_join_that_only_attaches_columns_points_to_the_join_tool(sql: str) -> None:
    [message] = advice(two_inputs(sql))

    assert "join tool" in message


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.*, b.name FROM input_1 a JOIN input_2 b ON ST_Intersects(a.geometry, b.geometry) WHERE b.x > 1",
        "SELECT a.*, b.v * 2 AS v2 FROM input_1 a JOIN input_2 b ON ST_Intersects(a.geometry, b.geometry)",
        "SELECT a.*, b.name AS district FROM input_1 a JOIN input_2 b ON ST_Intersects(a.geometry, b.geometry)",
        "SELECT a.* FROM input_1 a JOIN input_2 b ON a.v >= b.low AND a.v < b.high",
        "SELECT a.*, b.name FROM input_1 a JOIN input_2 b ON ST_DWithin(a.geometry, b.geometry, 0.01)",
        "SELECT a.*, b.name FROM input_1 a FULL JOIN input_2 b ON ST_Intersects(a.geometry, b.geometry)",
        "SELECT a.*, b.name FROM input_1 a JOIN input_2 b ON ST_Area(ST_Intersection(a.geometry, b.geometry)) > 5",
    ],
)
def test_a_join_with_a_filter_a_computed_column_or_a_range_is_left_alone(
    sql: str,
) -> None:
    assert advice(two_inputs(sql)) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT p.id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY p.id",
        "SELECT p.id, count(*), sum(c.pop), avg(c.age) FROM input_1 p LEFT JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY p.id",
        "SELECT p.id, count(*) FROM input_1 c JOIN input_2 p ON ST_Within(c.geometry, p.geometry) GROUP BY p.id",
    ],
)
def test_counts_and_sums_per_polygon_point_to_the_aggregate_tools(sql: str) -> None:
    [message] = advice(two_inputs(sql))

    assert "aggregate_points" in message and "aggregate_polygon" in message


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT p.id, sum(CASE WHEN c.x > 1 THEN c.pop END) AS n FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY p.id",
        "SELECT p.id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY p.id HAVING count(*) > 2",
        "SELECT p.id, count(DISTINCT c.kind) AS n FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY p.id",
        "SELECT p.id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) WHERE c.kind = 'a' GROUP BY p.id",
        "SELECT p.id, median(c.pop) AS m FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY p.id",
        # ST_Intersects does not say which side is the area.
        "SELECT p.id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Intersects(p.geometry, c.geometry) GROUP BY p.id",
        # Predicates the aggregate tools do not have.
        "SELECT p.id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Touches(p.geometry, c.geometry) GROUP BY p.id",
        "SELECT p.id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Overlaps(p.geometry, c.geometry) GROUP BY p.id",
        # Zones counted per point: the grouped side is not the area.
        "SELECT c.id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY c.id",
        # A LEFT join that keeps the points, not the areas.
        "SELECT p.id, count(*) AS n FROM input_1 c LEFT JOIN input_2 p ON ST_Within(c.geometry, p.geometry) GROUP BY p.id",
        # Unqualified columns do not say which side they belong to.
        "SELECT id, count(*) AS n FROM input_1 p JOIN input_2 c ON ST_Contains(p.geometry, c.geometry) GROUP BY id",
    ],
)
def test_an_aggregation_the_tools_cannot_do_is_left_alone(sql: str) -> None:
    assert advice(two_inputs(sql)) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT *, CASE WHEN pupils > 100 THEN 'big' WHEN pupils > 50 THEN 'mid' ELSE 'small' END AS size FROM input_1",
        "SELECT *, ROW_NUMBER() OVER (PARTITION BY district ORDER BY pupils DESC) AS rank FROM input_1",
        "SELECT * FROM input_1 QUALIFY ROW_NUMBER() OVER (PARTITION BY district ORDER BY pupils DESC) = 1",
        "SELECT *, NTILE(5) OVER (ORDER BY pupils) AS quintile FROM input_1",
        "WITH s AS (SELECT * FROM input_1) SELECT * FROM s WHERE pupils > 5",
        "SELECT *, pupils / NULLIF(capacity, 0) AS fill FROM input_1",
        "SELECT * FROM input_1 WHERE",
    ],
)
def test_scoring_ranking_and_computed_columns_are_never_flagged(sql: str) -> None:
    assert advice(one_input(sql)) == []


def test_a_step_without_a_query_is_not_judged() -> None:
    model = one_input("SELECT * FROM input_1")
    model.steps[1].settings.clear()  # type: ignore[union-attr]

    assert advice(model) == []


def test_a_lone_connected_input_counts_as_input_1() -> None:
    model = Draft.model_validate(
        {
            "name": "Second handle only",
            "steps": [
                {"id": "a", "kind": "dataset", "label": "A", "layer": 31},
                {
                    "id": "sql",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {"sql_query": "SELECT * FROM input_1 WHERE pupils > 5"},
                },
            ],
            "connections": [{"from": "a", "to": "sql", "input": "input_layer_2_id"}],
        }
    )

    assert len(advice(model)) == 1


# -- the note ---------------------------------------------------------------------


def test_each_sql_step_must_be_named_in_a_note() -> None:
    model = Draft.model_validate(
        {
            "name": "Two SQL steps",
            "steps": [
                {"id": "a", "kind": "dataset", "label": "A", "layer": 31},
                {
                    "id": "one",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {"sql_query": "SELECT 1"},
                },
                {
                    "id": "two",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {"sql_query": "SELECT 2"},
                },
            ],
            "connections": [
                {"from": "a", "to": "one", "input": "input_layer_1_id"},
                {"from": "one", "to": "two", "input": "input_layer_1_id"},
            ],
            "notes": [{"id": "why", "near": ["one"], "text": "Why SQL."}],
        }
    )

    [issue] = sql_note_issues(model, {"one": "One", "two": "Two"})

    assert issue.steps == ["two"] and issue.level == "error"
    assert issue.message.startswith("Two: no note explains the SQL step")


def test_a_dataset_that_feeds_other_steps_keeps_its_filter_out_of_the_advice() -> None:
    model = Draft.model_validate(
        {
            "name": "Shared dataset",
            "steps": [
                {"id": "a", "kind": "dataset", "label": "A", "layer": 31},
                {"id": "buf", "kind": "tool", "tool": "buffer"},
                {
                    "id": "sql",
                    "kind": "tool",
                    "tool": "custom_sql",
                    "settings": {"sql_query": "SELECT * FROM input_1 WHERE pupils > 5"},
                },
            ],
            "connections": [
                {"from": "a", "to": "buf", "input": "input_layer_id"},
                {"from": "a", "to": "sql", "input": "input_layer_1_id"},
            ],
        }
    )

    assert advice(model) == []
