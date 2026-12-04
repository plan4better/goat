"""The generated Windmill script enters the job's grant before anything else.

The grant's id and key travel as the hidden job arguments ``_grant_id`` and
``_grant_key``; the script takes them out of the arguments, so they never
reach the tool's parameter model, and redeems the grant before it builds the
model. A grant that expired while the job waited in the queue, or that
housekeeping already deleted, ends the job as skipped.
"""

from typing import Any

import pytest
from goatlib import grants
from goatlib.grants import GrantError, GrantExpired, GrantUnavailable
from goatlib.tools.buffer import BufferParams, BufferToolParams
from goatlib.tools.codegen import generate_windmill_script

pytestmark = pytest.mark.unit

U = "00000000-0000-0000-0000-000000000001"


def _main(monkeypatch: pytest.MonkeyPatch, enter: Any) -> tuple[Any, list[Any]]:
    """The generated buffer script's ``main``, with ``enter_grant`` faked and
    the tool's own ``main`` returning the parameters it was given."""
    import goatlib.tools.buffer as buffer

    built: list[Any] = []

    def tool_main(params: Any) -> dict[str, Any]:
        built.append(params)
        return {"ran": True}

    monkeypatch.setattr(grants, "enter_grant", enter)
    monkeypatch.setattr(buffer, "main", tool_main)
    namespace: dict[str, Any] = {}
    script = generate_windmill_script("goatlib.tools.buffer", BufferToolParams)
    exec(compile(script, "<buffer script>", "exec"), namespace)
    return namespace["main"], built


def test_generated_script_enters_grant() -> None:
    src = generate_windmill_script("goatlib.tools.buffer", BufferParams)
    assert (
        'enter_grant(kwargs.pop("_grant_id", None), kwargs.pop("_grant_key", None))'
        in src
    )
    main = src[src.index("def main") :]
    # Inside main, before the parameters are built.
    assert main.index("enter_grant(") < main.index("params = ")


def test_grant_arguments_never_reach_the_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered: list[tuple[Any, Any]] = []
    main, built = _main(monkeypatch, lambda i, k: entered.append((i, k)))
    result = main(
        user_id=U,
        input_layer_id=U,
        distances=[100],
        _grant_id="g-1",
        _grant_key="key-1",
    )
    assert result == {"ran": True}
    assert entered == [("g-1", "key-1")]
    [params] = built
    dumped = params.model_dump()
    assert "_grant_id" not in dumped
    assert "_grant_key" not in dumped
    assert "key-1" not in repr(params)


@pytest.mark.parametrize("error", [GrantExpired, GrantUnavailable])
def test_generated_script_queue_wait(
    monkeypatch: pytest.MonkeyPatch, error: type[GrantError]
) -> None:
    def enter(grant_id: Any, grant_key: Any) -> None:
        raise error("gone")

    main, built = _main(monkeypatch, enter)
    result = main(user_id=U, input_layer_id=U, _grant_id="g", _grant_key="k")
    assert result == {
        "error": "The job waited too long in the queue.",
        "outcome": "skipped",
        "reason": "queue_wait",
    }
    assert built == []


def test_a_refused_grant_fails_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    def enter(grant_id: Any, grant_key: Any) -> None:
        raise grants.GrantRefused("bound to another job")

    main, built = _main(monkeypatch, enter)
    with pytest.raises(grants.GrantRefused):
        main(user_id=U, input_layer_id=U, _grant_id="g")
    assert built == []
