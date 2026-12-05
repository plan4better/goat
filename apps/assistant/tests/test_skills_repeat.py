"""A skill's text is loaded once per conversation: ``skills_load`` for a skill
or reference file the model's messages hold already returns a short note, and
brings the text again once they no longer hold it (``assistant.tools.skills``)."""

from dataclasses import replace
from typing import Any
from uuid import UUID

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from assistant.agent import RunDeps, build_agent
from assistant.budget import RunBudget
from assistant.context import parse_context
from assistant.login import StaticLogin
from assistant.prompt import render_note, with_note
from assistant.skills import BUILT_IN
from assistant.tools.runtime import ToolEnv
from assistant.tools.skills import already_loaded_note
from assistant.tools.testing import fake_clients

SKILL = "build-a-workflow"
FILE = "catchments.md"
PAGE = parse_context(
    {
        "surface": "project.map",
        "project_id": "00000000-0000-0000-0000-0000000000aa",
    }
)
Load = dict[str, Any]


def _model(loads: list[Load]) -> FunctionModel:
    """Loads each of ``loads`` in its own response, then answers. Counts the
    responses after the newest user message, so earlier answers in the
    history do not matter."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        start = max(
            i
            for i, m in enumerate(messages)
            if isinstance(m, ModelRequest)
            and any(isinstance(p, UserPromptPart) for p in m.parts)
        )
        step = sum(isinstance(m, ModelResponse) for m in messages[start:])
        if step < len(loads):
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="skills_load",
                        args=loads[step],
                        tool_call_id=f"c{len(messages)}-{step}",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content="done")])

    return FunctionModel(respond)


async def _answer(
    loads: list[Load], history: list[ModelMessage] | None = None
) -> tuple[list[Any], list[ModelMessage]]:
    """One answer that makes the loads: what each returned, and the messages
    the conversation holds after it."""

    async def emit(event: Any) -> None:
        return None

    env = ToolEnv(
        services=fake_clients(),
        login=StaticLogin(None),
        user_id=UUID(int=1),
        page=PAGE,
        skills=set(),
    )
    deps = RunDeps(
        message_id="m1",
        emit=emit,
        env=env,
        prompt_note=render_note(PAGE, None, "en"),
    )
    deps.budget = RunBudget(max_tokens=2_000_000, max_tool_calls=40)
    result = await build_agent(_model(loads)).run(
        with_note(deps.prompt_note, "load it"), deps=deps, message_history=history
    )
    messages = result.all_messages()
    returned = [
        part.content
        for message in messages[len(history or []) :]
        for part in message.parts
        if isinstance(part, ToolReturnPart) and part.tool_name == "skills_load"
    ]
    return returned, messages


def _full(content: Any, name: str, file: str | None = None) -> bool:
    text = BUILT_IN[name].files[file] if file else BUILT_IN[name].instructions
    return isinstance(content, dict) and content["text"] == text


def _short(content: Any, name: str, file: str | None = None) -> bool:
    return (
        isinstance(content, dict)
        and content["text"] == already_loaded_note(name, file)
        and content["already_loaded"] is True
    )


async def test_a_repeated_load_in_one_answer_returns_a_short_note() -> None:
    returned, _ = await _answer([{"name": SKILL}] * 3)
    assert _full(returned[0], SKILL)
    assert _short(returned[1], SKILL) and _short(returned[2], SKILL)
    assert len(str(returned[1])) < 300


async def test_a_load_in_a_later_answer_returns_a_short_note_while_it_is_in_history() -> (
    None
):
    first, history = await _answer([{"name": SKILL}])
    assert _full(first[0], SKILL)
    second, _ = await _answer([{"name": SKILL}], history)
    assert _short(second[0], SKILL)


async def test_a_load_after_the_history_dropped_it_returns_the_text() -> None:
    _, history = await _answer([{"name": SKILL}])
    # An answer that was cancelled keeps no skill text in the model's history.
    without = [
        replace(
            message,
            parts=[
                p
                for p in message.parts
                if not (
                    isinstance(p, (ToolReturnPart, ToolCallPart))
                    and p.tool_name == "skills_load"
                )
            ],
        )
        for message in history
    ]
    without = [m for m in without if m.parts]
    second, _ = await _answer([{"name": SKILL}], without)
    assert _full(second[0], SKILL)
    # So does a result history processing shortened to its counts.
    shortened = [
        replace(
            message,
            parts=[
                replace(
                    p, content={"shortened": "x", "name": SKILL, "files": "5 items"}
                )
                if isinstance(p, ToolReturnPart) and p.tool_name == "skills_load"
                else p
                for p in message.parts
            ],
        )
        for message in history
    ]
    third, _ = await _answer([{"name": SKILL}], shortened)
    assert _full(third[0], SKILL)


async def test_another_reference_file_of_the_skill_still_loads() -> None:
    returned, history = await _answer(
        [
            {"name": SKILL},
            {"name": SKILL, "file": FILE},
            {"name": SKILL, "file": FILE},
            {"name": SKILL},
        ]
    )
    assert _full(returned[0], SKILL)
    assert _full(returned[1], SKILL, FILE)
    assert _short(returned[2], SKILL, FILE)
    assert _short(returned[3], SKILL)
    # A later answer: the instructions are in the history, another file is not.
    later, _ = await _answer(
        [{"name": SKILL}, {"name": SKILL, "file": "heatmap.md"}], history
    )
    assert _short(later[0], SKILL)
    assert _full(later[1], SKILL, "heatmap.md")


async def test_two_loads_in_one_response_do_not_both_return_the_text() -> None:
    async def emit(event: Any) -> None:
        return None

    from assistant.tools.skills import SKILLS_LOAD, SkillsLoadInput

    env = ToolEnv(
        services=fake_clients(),
        login=StaticLogin(None),
        user_id=UUID(int=1),
        page=PAGE,
        skills=set(),
        history=[],
    )
    first = await SKILLS_LOAD.run(env, SkillsLoadInput(name=SKILL))
    second = await SKILLS_LOAD.run(env, SkillsLoadInput(name=SKILL))
    assert first.text == BUILT_IN[SKILL].instructions
    assert second.already_loaded is True
    other = await SKILLS_LOAD.run(env, SkillsLoadInput(name=SKILL, file=FILE))
    assert other.text == BUILT_IN[SKILL].files[FILE]


def test_the_check_scans_the_messages_it_is_given() -> None:
    from assistant.tools.skills import in_history

    full = ModelRequest(
        parts=[
            ToolReturnPart(
                tool_name="skills_load",
                content={"name": SKILL, "text": "x" * 50},
                tool_call_id="c1",
            )
        ]
    )
    assert in_history([full], SKILL, None)
    assert not in_history([full], SKILL, FILE)
