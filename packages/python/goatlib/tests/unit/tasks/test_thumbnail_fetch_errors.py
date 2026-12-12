"""A thumbnail run whose item query fails is a failed job, not an empty one.

The scheduled run looks for changed projects, layers and bundles. When one of
those queries fails (a missing grant on a new table, a broken join), the run
must end red in Windmill, after rendering whatever the other queries found.
"""

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from goatlib.tasks.generate_thumbnails import (
    ItemToProcess,
    ThumbnailGeneratorTask,
    ThumbnailResult,
    ThumbnailTaskParams,
)

pytestmark = pytest.mark.unit

DENIED = "permission denied for table connection_layer"


def layer_item() -> ItemToProcess:
    return ItemToProcess(
        type="layer",
        id=uuid.uuid4(),
        updated_at=datetime.now(timezone.utc),
        old_thumbnail_url=None,
        layer_type="feature",
    )


def task_with(
    projects: Any = (), layers: Any = (), tables: Any = (), bundles: Any = ()
) -> tuple[ThumbnailGeneratorTask, list[ItemToProcess]]:
    """A task whose four item queries return the given items, or raise the
    given exception; rendering is stubbed and records what it was given."""
    task = ThumbnailGeneratorTask()
    rendered: list[ItemToProcess] = []

    def fetcher(result: Any) -> Any:
        async def fetch(*_args: Any, **_kwargs: Any) -> list[ItemToProcess]:
            if isinstance(result, Exception):
                raise result
            return list(result)

        return fetch

    async def render(item: ItemToProcess, force: bool = False) -> ThumbnailResult:
        rendered.append(item)
        return ThumbnailResult(item_type=item.type, item_id=str(item.id), success=True)

    task._fetch_projects_to_update = fetcher(projects)  # type: ignore[method-assign]
    task._fetch_layers_to_update = fetcher(layers)  # type: ignore[method-assign]
    task._fetch_table_layers_to_update = fetcher(tables)  # type: ignore[method-assign]
    task._fetch_bundles_to_update = fetcher(bundles)  # type: ignore[method-assign]
    task._process_item = render  # type: ignore[method-assign]
    task._process_table_item = render  # type: ignore[method-assign]
    return task, rendered


async def test_a_failed_query_with_nothing_else_found_fails_the_run() -> None:
    task, _ = task_with(projects=RuntimeError(DENIED), layers=RuntimeError(DENIED))

    with pytest.raises(RuntimeError, match=DENIED):
        await task.run_async(ThumbnailTaskParams())


async def test_a_failed_query_still_renders_what_the_others_found() -> None:
    item = layer_item()
    task, rendered = task_with(projects=RuntimeError(DENIED), layers=[item])

    with pytest.raises(RuntimeError, match="projects"):
        await task.run_async(ThumbnailTaskParams())

    assert rendered == [item]


async def test_a_run_with_nothing_changed_succeeds() -> None:
    task, rendered = task_with()

    output = await task.run_async(ThumbnailTaskParams())

    assert output.total_processed == 0
    assert output.error_count == 0
    assert rendered == []


async def test_a_run_whose_queries_work_reports_its_renders() -> None:
    task, rendered = task_with(layers=[layer_item(), layer_item()])

    output = await task.run_async(ThumbnailTaskParams())

    assert output.success_count == 2
    assert len(rendered) == 2
