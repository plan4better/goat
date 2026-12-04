"""core's client of processes' style-check: which answers are worth retrying."""

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from aiohttp import web
from core.core.config import settings
from core.services import processes
from core.services.processes import (
    StyleCheckRefused,
    StyleCheckUnavailable,
    style_check,
)

DOC = {"version": "1.0.0", "kind": "vector", "symbol": {"fill": {"color": "#111111"}}}


@pytest_asyncio.fixture
async def processes_answering(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[list[int]]:
    """A local processes that answers the status at the head of the list."""
    statuses: list[int] = []

    async def handle(_: web.Request) -> web.Response:
        return web.json_response({"detail": "x"}, status=statuses[0])

    app = web.Application()
    app.router.add_post("/processes/style-check/execution", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    monkeypatch.setattr(settings, "GOAT_PROCESSES_URL", f"http://127.0.0.1:{port}")
    yield statuses
    await runner.cleanup()


async def check() -> None:
    await style_check(
        layer_id=uuid4(),
        document=DOC,
        geometry="polygon",
        fingerprint="ducklake:1",
        access_token="t",
    )


@pytest.mark.asyncio
async def test_a_refusal_is_not_retryable_and_says_its_status(
    processes_answering: list[int],
) -> None:
    for status in (400, 401, 404, 422):
        processes_answering[:] = [status]
        with pytest.raises(StyleCheckRefused) as refused:
            await check()
        assert refused.value.status == status


@pytest.mark.asyncio
async def test_a_server_error_or_overload_is_retryable(
    processes_answering: list[int],
) -> None:
    for status in (429, 500, 503):
        processes_answering[:] = [status]
        with pytest.raises(StyleCheckUnavailable) as down:
            await check()
        assert not isinstance(down.value, StyleCheckRefused)


def test_the_refusal_is_a_kind_of_unavailable() -> None:
    """Readers answer the stored style for both; only saves tell them apart."""
    assert issubclass(processes.StyleCheckRefused, processes.StyleCheckUnavailable)


@pytest.mark.asyncio
async def test_core_asks_for_the_issues_params_with_a_query_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A processes from before `params` ignores the query parameter and answers
    as before; a newer one sends issues with `params` only on this ask."""
    queries: list[dict[str, str]] = []

    async def handle(request: web.Request) -> web.Response:
        queries.append(dict(request.query))
        return web.json_response({"document": DOC, "issues": []})

    app = web.Application()
    app.router.add_post("/processes/style-check/execution", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    monkeypatch.setattr(settings, "GOAT_PROCESSES_URL", f"http://127.0.0.1:{port}")
    try:
        await check()
    finally:
        await runner.cleanup()
    assert queries == [{"issue_params": "true"}]


FILTER = {"op": "=", "args": [{"property": "kind"}, "school"]}


@pytest.mark.asyncio
async def test_the_saved_filter_goes_to_processes_only_when_there_is_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict] = []

    async def handle(request: web.Request) -> web.Response:
        bodies.append(await request.json())
        return web.json_response({"document": DOC, "issues": []})

    app = web.Application()
    app.router.add_post("/processes/style-check/execution", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    monkeypatch.setattr(settings, "GOAT_PROCESSES_URL", f"http://127.0.0.1:{port}")
    try:
        await check()
        await style_check(
            layer_id=uuid4(),
            document=DOC,
            geometry="polygon",
            fingerprint="ducklake:1",
            access_token="t",
            filter_cql=FILTER,
        )
    finally:
        await runner.cleanup()
    assert "filter" not in bodies[0]["inputs"]
    assert bodies[1]["inputs"]["filter"] == FILTER


def test_only_a_project_layer_style_has_a_saved_filter() -> None:
    from core.services.style import StoredStyle

    def stored(layer_project_id: int | None, query: dict | None) -> StoredStyle:
        return StoredStyle(
            id=uuid4(),
            name="s",
            position=0,
            revision=1,
            document=DOC,
            layer_project_id=layer_project_id,
            dataset_id=uuid4(),
            layer_type="feature",
            geometry="polygon",
            data_snapshot=1,
            catalog_version=None,
            query=query,
        )

    assert stored(7, {"cql": FILTER}).filter_cql == FILTER
    assert stored(7, FILTER).filter_cql == FILTER
    assert stored(7, None).filter_cql is None
    # a dataset's own default style has no project layer, so no filter
    assert stored(None, {"cql": FILTER}).filter_cql is None
