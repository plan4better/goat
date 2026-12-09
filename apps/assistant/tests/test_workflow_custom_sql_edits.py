"""workflow_update and SQL steps: the rules of a new draft hold for a SQL step
an edit adds or rewrites (advice naming the standard tool; a note written by
the same edit for an added step), and never for one the edit leaves alone."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.exceptions import ToolFailed

from assistant.tools.runtime import execute
from assistant.tools.workflow_edits import UPDATE
from tests.test_workflow_edits import (
    CONFIG,
    ROW,
    WF,
    _env,
    _puts,
    _services,
)

SQL: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "custom_sql_description.json").read_text(
        encoding="utf-8"
    )
)
FILTER = "SELECT * FROM input_1 WHERE pupils > 100"
SCORE = (
    "SELECT *, CASE WHEN pupils > 100 THEN 'big' ELSE 'small' END AS size FROM input_1"
)
NOTE = {"op": "add_note", "id": "why", "text": "No standard tool classifies rows."}


def add_sql(query: str) -> dict[str, Any]:
    return {
        "op": "add_step",
        "step": {
            "id": "sql",
            "kind": "tool",
            "tool": "custom_sql",
            "settings": {"sql_query": query},
        },
    }


FEED = {"op": "connect", "from": "dataset-a", "to": "sql", "input": "input_layer_1_id"}
OWN_DATASET = {
    "op": "add_step",
    "step": {"id": "own", "kind": "dataset", "label": "Own schools", "layer": 31},
}
FEED_OWN = {"op": "connect", "from": "own", "to": "sql", "input": "input_layer_1_id"}


def with_sql(query: str) -> dict[str, Any]:
    """The stored workflow with a SQL step of the user's own already in it."""
    config = copy.deepcopy(CONFIG)
    config["nodes"].append(
        {
            "id": "sql-old",
            "type": "tool",
            "position": {"x": 360, "y": 300},
            "data": {
                "type": "tool",
                "processId": "custom_sql",
                "label": "Own SQL",
                "config": {"sql_query": query},
            },
        }
    )
    config["nodes"].append(
        {
            "id": "dataset-b",
            "type": "dataset",
            "position": {"x": 0, "y": 300},
            "data": {
                "type": "dataset",
                "label": "Schools B",
                "projectLayerId": 31,
                "layerId": "e2000000-0000-0000-0000-000000000031",
            },
        }
    )
    config["edges"].append(
        {
            "id": "e3",
            "source": "dataset-b",
            "target": "sql-old",
            "targetHandle": "input_layer_1_id",
        }
    )
    return {**ROW, "config": config}


async def update(
    operations: list[dict[str, Any]], row: Any = ROW
) -> tuple[dict[str, Any], Any]:
    core, processes, geoapi = _services(row=row)
    listed: Any = processes.routes[("GET", "/processes")]
    processes.routes[("GET", "/processes")] = {
        "processes": [*listed["processes"], SQL["list"]],
        "links": [],
    }
    processes.routes[("GET", "/processes/custom_sql")] = SQL["description"]
    result = await execute(
        UPDATE,
        _env(core, processes, geoapi),
        {"workflow_id": WF, "operations": operations},
    )
    return result, core


def codes(result: dict[str, Any]) -> list[str]:
    return [issue["code"] for issue in result["issues"]]


async def test_an_added_filter_only_step_saves_with_the_advice() -> None:
    result, core = await update([OWN_DATASET, add_sql(FILTER), FEED_OWN, NOTE])

    [issue] = [i for i in result["issues"] if i["code"] == "sql_replaceable"]
    assert issue["level"] == "warning" and not issue["blocking"]
    assert "filter" in issue["message"] and "Own schools" in issue["message"]
    assert len(_puts(core)) == 1


async def test_a_filter_of_a_dataset_that_feeds_other_steps_is_not_flagged() -> None:
    # dataset-a also feeds the catchment: its own filter would change that too.
    result, _ = await update([add_sql(FILTER), FEED, NOTE])

    assert "sql_replaceable" not in codes(result)


async def test_an_added_scoring_step_with_a_note_saves_without_advice() -> None:
    result, core = await update([add_sql(SCORE), FEED, NOTE])

    assert "sql_replaceable" not in codes(result) and len(_puts(core)) == 1


async def test_an_added_sql_step_without_a_note_in_the_edit_is_not_saved() -> None:
    with pytest.raises(ToolFailed) as failed:
        await update([add_sql(SCORE), FEED])

    assert "no note explains the SQL step" in str(failed.value)
    assert "add_note" in str(failed.value)


async def test_a_note_rewritten_by_the_edit_counts() -> None:
    rewrite = {"op": "set_note_text", "id": "text-n1", "text": "Why SQL: scoring."}

    result, core = await update([add_sql(SCORE), FEED, rewrite])

    assert len(_puts(core)) == 1


async def test_a_sql_step_the_edit_leaves_alone_is_not_judged() -> None:
    row = with_sql(FILTER)
    unrelated = {"op": "set_settings", "id": "tool-walk", "settings": {"max_cost": 10}}

    result, core = await update([unrelated], row)

    assert "sql_replaceable" not in codes(result)
    assert "sql_note_missing" not in codes(result)
    assert len(_puts(core)) == 1


async def test_a_rewritten_query_gets_the_advice_and_needs_no_new_note() -> None:
    row = with_sql(SCORE)
    rewrite = {
        "op": "set_settings",
        "id": "sql-old",
        "settings": {"sql_query": FILTER},
    }

    result, core = await update([rewrite], row)

    assert "sql_replaceable" in codes(result) and len(_puts(core)) == 1
