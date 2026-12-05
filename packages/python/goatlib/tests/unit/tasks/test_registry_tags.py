"""Which workers GOAT's own scripts run on.

The `tools` workers run only jobs that processes submitted with a grant and
hold no credentials of their own; a job there that cannot enter a grant has
nothing to work with. Scheduled and manual tasks (`TASK_REGISTRY`) run on
the `maintenance` workers, which keep static credentials and run only
GOAT's own code; `print` stays as it is.
"""

from typing import Any
from unittest.mock import patch

import pytest
from goatlib.tasks.registry import TASK_REGISTRY, TaskDefinition
from goatlib.tasks.sync_windmill import WindmillTaskSyncer, generate_task_script
from goatlib.tools.registry import TOOL_REGISTRY
from goatlib.tools.sync_windmill import WindmillSyncer, windmill_script

pytestmark = pytest.mark.unit


def test_scheduled_tasks_run_on_maintenance() -> None:
    assert {t.worker_tag for t in TASK_REGISTRY} <= {"maintenance", "print"}


def test_a_new_task_runs_on_maintenance_by_default() -> None:
    task = TaskDefinition(
        name="x",
        display_name="X",
        description="",
        module_path="goatlib.tasks.x",
        params_class_name="XParams",
        windmill_path="f/goat/tasks/x",
    )
    assert task.worker_tag == "maintenance"


@pytest.mark.parametrize("task", TASK_REGISTRY, ids=lambda t: t.name)
def test_the_task_sync_deploys_each_task_with_its_tag(task: TaskDefinition) -> None:
    deployed: list[dict[str, Any]] = []

    def deploy(*args: Any, **kwargs: Any) -> str:
        deployed.append(kwargs)
        return "synced"

    syncer = WindmillTaskSyncer("http://windmill.test", "token")
    with (
        patch("goatlib.tasks.sync_windmill.deploy_script", deploy),
        patch("goatlib.tasks.sync_windmill.generate_task_script", lambda t: "x"),
        patch.object(
            WindmillTaskSyncer, "_create_or_update_schedule", lambda s, t: None
        ),
    ):
        assert syncer.sync_task(task)["status"] == "synced"
    [sent] = deployed
    assert sent["path"] == task.windmill_path
    assert sent["tag"] == task.worker_tag
    assert sent["tag"] != "tools"


def _deployed_tags() -> dict[str, str]:
    """Every script goatlib's syncs write, with the tag they deploy it on."""
    tags: dict[str, str] = {t.windmill_path: t.worker_tag for t in TOOL_REGISTRY}

    def capture(self: object, path: str, content: str, **kwargs: Any) -> dict:
        tags[path] = kwargs["tag"]
        return {}

    with patch.object(WindmillSyncer, "sync_special_script", capture):
        WindmillSyncer("http://windmill.test", "token").sync_workflow_scripts()
    tags |= {t.windmill_path: t.worker_tag for t in TASK_REGISTRY}
    return tags


def test_every_script_on_the_tools_workers_enters_a_grant() -> None:
    """Nothing lands on the tools workers that cannot redeem a grant: every
    script deployed there takes `_grant_id` and `_grant_key` and calls
    `enter_grant` before it runs anything."""
    on_tools = sorted(path for path, tag in _deployed_tags().items() if tag == "tools")
    assert "f/goat/tools/finalize_layer" in on_tools
    assert not [path for path in on_tools if path.startswith("f/goat/tasks/")]
    tasks = {t.windmill_path: t for t in TASK_REGISTRY}
    for path in on_tools:
        script = (
            generate_task_script(tasks[path])
            if path in tasks
            else windmill_script(path)
        )
        assert "_grant_id" in script and "_grant_key" in script, path
        assert "enter_grant(" in script, path
