"""The stages of an answer keep the provider's cached prefix, and the budget
holds with production numbers.

Every model call of an answer offers the same tools and sends the same system
text, so the provider reads the answer so far from its cache; the stage rules
apply when a call runs (``assistant.tools.toolset``), and the note on the
stage is the last content of the request (``assistant.agent.StageNote``). The
budget counts the calls that end an answer at the share the newest call read
from the cache (``assistant.budget``). The token numbers are the production
ones: the run limit from the settings, a first call of about 40,000 input
tokens, 2,000 to 6,000 more per call, and 90 % of a call's input read from the
cache while its prefix holds."""

import json
import math
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
import httpx2
import pytest
from pydantic_ai import RunContext
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import StreamedResponse
from pydantic_ai.models.function import (
    AgentInfo,
    DeltaToolCall,
    DeltaToolCalls,
    FunctionModel,
)
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage, RunUsage

from assistant.agent import CLOSING_TEXT, STAGE_KEY, RunDeps, build_agent
from assistant.asks import AskHistory, AskUserInput, CardAnswer
from assistant.budget import (
    CACHE_READ_WEIGHT,
    RESULT_READS,
    RunBudget,
    next_call,
    weighted_tokens,
)
from assistant.config import AssistantSettings
from assistant.context import parse_context
from assistant.events import DataPart
from assistant.llm.endpoints import EndpointPolicy
from assistant.llm.providers import Target, open_models
from assistant.prompt import (
    ADD_WHAT_WAS_PICKED,
    ANSWER_NOW,
    ANSWER_NOW_CARD,
    CARD_AFTER_TEXT,
    RUN_WHAT_YOU_BUILT,
    as_note,
    make_the_change,
    read_the_result,
    render_note,
    with_note,
)
from assistant.runs.turn import Turn, run_turn
from assistant.surfaces import Locale
from assistant.tools.ask import REPEATED_CARD, REPORT_FIRST
from assistant.tools.registry import BY_WIRE_NAME
from assistant.tools.testing import Recorder, fake_clients, stage_note, tool_env
from assistant.tools.toolset import (
    ANSWER_STEP_REFUSALS,
    CARDS_SHOWN,
    DISPLAY_TOOLS,
    STAGE_REFUSALS,
    Stage,
    _tool,
    answer_step,
    answer_writes,
    runnable_workflows,
)
from assistant.tools.workflow_runs import RUN
from evals.map_backends import MapState, map_core
from evals.map_fixture import MAP_PROJECT_ID
from tests.test_ask_user import (
    CARD,
    LAST_RUN_CALL,
    LOOK_UP,
    READ_CALL,
    RUN_PROJECT,
    RUN_WORKFLOW,
    Response,
    _answer_run,
    _finished_run,
    _results,
    _retries,
    _stage,
)
from tests.test_history_budget import (
    PROVIDER_CHARS_PER_TOKEN,
    _profile_core,
    _sent_chars,
    look_ups,
)
from tests.test_style_get import _geoapi as _map_geoapi
from tests.test_style_get import _processes as _map_processes

DEFAULTS = AssistantSettings.model_fields
#: The run's limits as the settings set them.
PRODUCTION = RunBudget(
    max_tokens=DEFAULTS["run_max_tokens"].default,
    max_tool_calls=DEFAULTS["run_max_tool_calls"].default,
)
#: The first call's input: the instructions, the tools and the conversation.
FIRST_CALL = 40_000
#: What a call writes, its reasoning among it.
OUTPUT = 700
#: The share of a call's input read from the cache while its prefix holds.
CACHED_SHARE = 0.9
GROWTHS = [2_000, 3_000, 4_000, 5_000, 6_000]
#: A look-up whose result the provider counts at about ``growth - OUTPUT``
#: tokens (``_answer``): with the output of the call that made it, a call
#: grows by about ``growth`` tokens.
SIZED_LOOK_UP: Response = [("core_whoami", {})]

ANSWER = "The run buffered 3 features."


@dataclass
class _Call:
    tools: list[str]
    instructions: str | None
    #: The stage note the call's request ended with; None in a look-up step.
    note: str | None
    usage: RequestUsage
    #: The request's tool_choice setting; None when it set none.
    tool_choice: Any = None
    #: What the call was sent, its stage note left out: what the next call
    #: sends again first while the prefix holds.
    prefix: Any = None


def _sent_again(messages: list[ModelMessage], note: str | None) -> Any:
    """``messages`` as the provider reads them, without the stage note that
    ended them: the note is not in the history the next call sends."""
    if note is not None:
        last = messages[-1]
        assert isinstance(last, ModelRequest)
        messages = [*messages[:-1], replace(last, parts=list(last.parts[:-1]))]
    return ModelMessagesTypeAdapter.dump_python(messages, mode="json")


#: What the model does in a call: from the call's number and its stage note.
Act = Callable[[int, str | None], Response]


class _Production(FunctionModel):
    """A streamed model with a provider's usage at production numbers: the
    first call reads ``first`` input tokens (``FIRST_CALL`` unless given),
    each later call the input and output of the call before it and the
    results it sends (at ``PROVIDER_CHARS_PER_TOKEN``), and every call writes
    ``OUTPUT``. A call reads ``share(n)`` of its input from the cache while
    its prefix holds: it offers the same tools with the same instructions
    and tool choice as the call before it and starts with the messages that
    call was sent; the first call reads it from the conversation before the
    answer. What it does is ``act``'s choice."""

    def __init__(
        self, act: Act, *, share: Callable[[int], float], first: int = FIRST_CALL
    ) -> None:
        super().__init__(stream_function=self._stream)
        self.act, self.share, self.first = act, share, first
        self.calls: list[_Call] = []

    async def _stream(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        n = len(self.calls)
        tools = [tool.name for tool in info.function_tools]
        note = stage_note(messages)
        prefix = _sent_again(messages, note)
        tool_choice = (info.model_settings or {}).get("tool_choice")
        previous_call = self.calls[-1] if self.calls else None
        held = previous_call is None or (
            tools == previous_call.tools
            and info.instructions == previous_call.instructions
            and tool_choice == previous_call.tool_choice
            and prefix[: len(previous_call.prefix)] == previous_call.prefix
        )
        if self.calls:
            previous = self.calls[-1].usage
            sent = math.ceil(_sent_chars(messages[-1]) / PROVIDER_CHARS_PER_TOKEN)
            input_tokens = previous.input_tokens + previous.output_tokens + sent
        else:
            input_tokens = self.first
        cached = round(self.share(n) * input_tokens) if held else 0
        usage = RequestUsage(
            input_tokens=input_tokens, cache_read_tokens=cached, output_tokens=OUTPUT
        )
        self.calls.append(
            _Call(tools, info.instructions, note, usage, tool_choice, prefix)
        )
        response = self.act(n, note)
        for index, item in enumerate(response):
            if isinstance(item, str):
                yield item
            else:
                name, args = item
                yield {
                    index: DeltaToolCall(
                        name=name,
                        json_args=json.dumps(args),
                        tool_call_id=f"call-{n}-{index}",
                    )
                }

    @asynccontextmanager
    async def request_stream(
        self, *args: Any, **kwargs: Any
    ) -> AsyncIterator[StreamedResponse]:
        async with super().request_stream(*args, **kwargs) as response:
            response._usage = self.calls[-1].usage
            yield response


@dataclass
class _Answered:
    turn: Turn
    model: _Production
    usage: RunUsage
    deps: RunDeps
    shown: list[DataPart] = field(default_factory=list)

    def notes(self) -> list[str | None]:
        return [call.note for call in self.model.calls]

    def looked_up(self) -> float:
        """The weighted tokens of the answer's look-up calls."""
        return sum(
            _weighted(call.usage) for call in self.model.calls if call.note is None
        )


def _weighted(usage: RequestUsage) -> float:
    cached = usage.cache_read_tokens
    return (
        usage.input_tokens - cached + cached * CACHE_READ_WEIGHT + usage.output_tokens
    )


async def _answer(
    act: Act,
    *,
    growth: int,
    share: float | Callable[[int], float] = CACHED_SHARE,
    budget: RunBudget = PRODUCTION,
    created: Sequence[str] = (),
    locale: Locale = "en",
    core_routes: dict[tuple[str, str], Any] | None = None,
) -> _Answered:
    """One answer on a workflow page under ``budget``, as the run manager runs
    it, in the interface language ``locale``. The open project's workflow has
    a finished run that saved a layer, and a look-up (``SIZED_LOOK_UP``)
    grows the next call by about ``growth`` tokens. The workflows in
    ``created`` were created in this answer; ``core_routes`` replace core's
    answers."""
    job, nodes = _finished_run(1)
    padding = PROVIDER_CHARS_PER_TOKEN * (growth - OUTPUT)
    core = Recorder(
        {
            **_profile_core(padding).routes,
            ("GET", f"/api/v2/project/{RUN_PROJECT}/workflow/{RUN_WORKFLOW}"): {
                "id": RUN_WORKFLOW,
                "config": {"nodes": nodes, "edges": []},
            },
            ("GET", f"/api/v2/project/{RUN_PROJECT}"): {"name": "Run project"},
            ("GET", f"/api/v2/project/{RUN_PROJECT}/layer"): [],
            ("GET", f"/api/v2/project/{RUN_PROJECT}/group"): [],
            ("GET", f"/api/v2/project/{RUN_PROJECT}/map"): {
                "map": {"version": "1.0.0", "layers": []},
                "styles": {},
                "unpublished": [],
            },
            **(core_routes or {}),
        }
    )
    processes = Recorder(
        {
            ("GET", "/jobs"): {"jobs": [{**job, "status": "running"}]},
            ("GET", "/jobs/j1"): job,
            ("GET", "/processes"): {"processes": []},
        }
    )
    page = parse_context({"surface": "project.workflows", "project_id": RUN_PROJECT})
    shown: list[DataPart] = []

    async def emit(event: Any) -> None:
        if isinstance(event, DataPart) and event.name == "ask":
            shown.append(event)

    deps = RunDeps(
        message_id="m1",
        emit=emit,
        prompt_note=render_note(page, None, locale),
        budget=budget,
    )
    deps.env = tool_env(
        fake_clients(core=core, processes=processes),
        page=page,
        emit_data=deps.emit_data,
        locale=locale,
    )
    deps.env.workflows_created.update(created)
    deps.env.runs.created.update(created)

    async def on_event(event: Any) -> None:
        return None

    model = _Production(act, share=share if callable(share) else lambda n: share)
    usage = RunUsage()
    turn = await run_turn(
        build_agent(model),
        with_note(deps.prompt_note, "How many features did the run buffer?"),
        deps=deps,
        on_event=on_event,
        usage_limits=budget.usage_limits(),
        usage=usage,
    )
    return _Answered(turn=turn, model=model, usage=usage, deps=deps, shown=shown)


def _look_up_then_answer(n: int, note: str | None) -> Response:
    return SIZED_LOOK_UP if note is None else [ANSWER]


# -- one tool list and one system text, the note after the history ---------------


#: The production model's name and route: DeepSeek through OpenRouter.
OPENROUTER_MODEL = "deepseek/deepseek-v4.1-flash-1017"


def _without_cache_markers(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_cache_markers(item)
            for key, item in value.items()
            if key != "cache_control"
        }
    if isinstance(value, list):
        return [_without_cache_markers(item) for item in value]
    return value


#: An assistant message that looks the page up, as the provider sends it.
LOOK_UP_MESSAGE: dict[str, Any] = {
    "role": "assistant",
    "content": None,
    "tool_calls": [
        {
            "id": "call",
            "type": "function",
            "function": {"name": "core_page_context", "arguments": "{}"},
        }
    ],
}
FOUND = "Here is what I found."


async def _through_openrouter(
    reply: Callable[[int, dict[str, Any]], dict[str, Any]],
    history: list[ModelMessage] | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    """A run on the production model's route (DeepSeek through OpenRouter)
    against a fake endpoint: call ``n`` with request body ``body`` gets the
    assistant message ``reply(n, body)``, with a provider's usage (a first
    call of ``FIRST_CALL`` tokens, 6,000 more each call, ``CACHED_SHARE``
    read from the cache), after the conversation ``history``. The run's
    result and the request bodies."""
    bodies: list[dict[str, Any]] = []

    def endpoint(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        n = len(bodies) - 1
        message = reply(n, body)
        if message.get("tool_calls"):
            message = {
                **message,
                "tool_calls": [
                    {**call, "id": f"call-{n}"} for call in message["tool_calls"]
                ],
            }
        prompt = FIRST_CALL + n * 6_000
        return httpx2.Response(
            200,
            json={
                "id": f"c{n}",
                "object": "chat.completion",
                "created": 0,
                "model": OPENROUTER_MODEL,
                "provider": "DeepSeek",
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": (
                            "tool_calls" if message.get("tool_calls") else "stop"
                        ),
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt,
                    "completion_tokens": OUTPUT,
                    "total_tokens": prompt + OUTPUT,
                    "prompt_tokens_details": {
                        "cached_tokens": round(CACHED_SHARE * prompt)
                    },
                },
            },
        )

    models = open_models(
        Target(
            connection_id=None,
            provider="openai_compatible",
            model=OPENROUTER_MODEL,
            base_url="https://openrouter.ai/api/v1",
            credentials={"api_key": "sk-test"},
        ),
        EndpointPolicy(),
        transport=httpx2.MockTransport(endpoint),
    )
    page = parse_context(None)

    async def emit(event: Any) -> None:
        return None

    deps = RunDeps(
        message_id="m1",
        emit=emit,
        env=tool_env(fake_clients(), page=page),
        prompt_note=render_note(page, None, "en"),
        budget=PRODUCTION,
    )
    try:
        result = await build_agent(models.main).run(
            with_note(deps.prompt_note, "where am I?"),
            deps=deps,
            message_history=history,
        )
    finally:
        await models.aclose()
    return result, bodies


def _noted(body: dict[str, Any]) -> bool:
    """Whether a request body ends with the note to answer now."""
    last = body["messages"][-1]
    return last["role"] == "user" and ANSWER_NOW in str(last["content"])


async def test_the_provider_gets_one_tool_list_and_one_system_text_and_the_note_last() -> (
    None
):
    """Through the production mapping (OpenAI's chat format, OpenRouter): a
    look-up call and the answer step send the same tools and the same system
    text, each request starts with the whole request before it, and the
    stage note is the last message, so the provider reads everything before
    it from its cache."""

    def reply(n: int, body: dict[str, Any]) -> dict[str, Any]:
        if _noted(body):
            return {"role": "assistant", "content": FOUND}
        return LOOK_UP_MESSAGE

    result, bodies = await _through_openrouter(reply)
    assert result.output == "Here is what I found."
    *looking, answering = [_without_cache_markers(body) for body in bodies]
    assert len(looking) >= 2
    # The same tools in every call, all of the page's.
    tools = [json.dumps(body["tools"], sort_keys=True) for body in bodies]
    assert len(set(tools)) == 1 and "ask_user" in tools[0] and "core_find" in tools[0]
    # The same system text first in every call.
    systems = [
        [m for m in body["messages"] if m["role"] == "system"] for body in bodies
    ]
    assert all(system == systems[0] and system for system in systems)
    assert all(body["messages"][0]["role"] == "system" for body in bodies)
    # Each request starts with the whole request before it: the cached prefix.
    for before, after in zip(bodies, bodies[1:]):
        sent = _without_cache_markers(before["messages"])
        assert _without_cache_markers(after["messages"][: len(sent)]) == sent
    # A look-up step ends with its results; the answer step with the note.
    assert all(body["messages"][-1]["role"] == "tool" for body in looking[1:])
    assert all(ANSWER_NOW not in json.dumps(body) for body in looking)
    assert answering["messages"][-1] == {
        "role": "user",
        "content": as_note(f"{ANSWER_NOW} {ANSWER_NOW_CARD} {CARD_AFTER_TEXT}"),
    }
    assert answering["messages"][-2]["role"] == "tool"
    # The stage recorded in the history is not sent.
    assert all(STAGE_KEY not in json.dumps(body) for body in bodies)
    stored = [m for m in result.all_messages() if isinstance(m, ModelRequest)]
    assert [(m.metadata or {}).get(STAGE_KEY) for m in stored] == [
        *["look up"] * len(looking),
        "answer or ask",
    ]


def _answered_calls(body: dict[str, Any]) -> bool:
    """Whether every tool call in a request body is followed by its result,
    as the provider requires of a conversation."""
    messages = body["messages"]
    for index, message in enumerate(messages):
        calls = {call["id"] for call in message.get("tool_calls") or []}
        results = set()
        for later in messages[index + 1 :]:
            if later["role"] != "tool":
                break
            results.add(later["tool_call_id"])
        if not calls <= results:
            return False
    return True


@pytest.mark.parametrize("text", [FOUND, None])
async def test_a_model_insisting_on_refused_calls_gets_the_same_requests_and_an_end(
    text: str | None,
) -> None:
    """Through the production mapping: past the look-ups the model keeps
    calling a tool the stage refuses, with its answer's text or without.
    Every request sends the same tools, no tool choice and the same system
    text, so the provider reads each prefix from its cache. The run ends with
    the text the refused step wrote, or, when no step wrote any, after a
    second refused step with the closing text, which is no model call. The
    next answer's request answers every call."""

    def reply(n: int, body: dict[str, Any]) -> dict[str, Any]:
        if _noted(body):
            return {**LOOK_UP_MESSAGE, "content": text}
        return LOOK_UP_MESSAGE

    result, bodies = await _through_openrouter(reply)
    assert result.output == (text or CLOSING_TEXT["en"])
    assert sum(_noted(body) for body in bodies) == (1 if text else 2)
    assert all(body.get("tool_choice") in (None, "auto") for body in bodies)
    tools = {json.dumps(body["tools"], sort_keys=True) for body in bodies}
    assert len(tools) == 1
    systems = [
        [m for m in body["messages"] if m["role"] == "system"] for body in bodies
    ]
    assert all(system == systems[0] for system in systems)

    def answer(n: int, body: dict[str, Any]) -> dict[str, Any]:
        return {"role": "assistant", "content": FOUND}

    later, [next_body] = await _through_openrouter(answer, result.all_messages())
    assert later.output == FOUND
    assert _answered_calls(next_body)


async def test_every_stage_offers_the_same_tools_and_instructions() -> None:
    """Look-ups, the read step and the answer step: one tool list and one
    instruction text, so the provider reads each call's prefix from its
    cache."""
    answered = await _answer(_run_then_read(at=3), growth=4_000)
    reading = next(note for note in answered.notes() if note is not None)
    assert read_the_result(RESULT_READS) in reading
    first = answered.model.calls[0]
    assert "workflow_run" in first.tools and "ask_user" in first.tools
    for call in answered.model.calls:
        assert (call.tools, call.instructions) == (first.tools, first.instructions)
        assert call.usage.cache_read_tokens > 0


# -- the stage rules at call time ---------------------------------------------------


@dataclass(frozen=True)
class _Refused:
    #: The responses before the one in the stage.
    before: list[Response]
    #: The response in the stage: a call the stage does not allow.
    call: tuple[str, dict[str, Any]]
    max_tool_calls: int


REFUSED: dict[Stage, _Refused] = {
    # The look-ups are spent (five of 30 tool calls kept), the result of the
    # run is unreported: it may be read, or the user asked.
    "read or ask": _Refused(
        [*[LOOK_UP] * 24, [LAST_RUN_CALL]], ("core_page_context", {}), 30
    ),
    # The run took the run's only tool call: no card fits.
    "read": _Refused([[LAST_RUN_CALL]], ("ask_user", CARD), 1),
    "answer or ask": _Refused([LOOK_UP] * 25, ("core_page_context", {}), 30),
    "answer": _Refused([LOOK_UP], ("ask_user", CARD), 1),
}


@pytest.mark.parametrize("stage", list(REFUSED))
async def test_a_call_the_stage_does_not_allow_is_refused_and_counted(
    stage: Stage,
) -> None:
    case = REFUSED[stage]
    answered = await _answer_run(
        *case.before,
        [case.call],
        budget=RunBudget(
            max_tokens=PRODUCTION.max_tokens, max_tool_calls=case.max_tool_calls
        ),
    )
    name = case.call[0]
    refused = _results(answered.turn, name)[-1]
    assert refused.outcome == "failed" and refused.content == STAGE_REFUSALS[stage]
    assert "\n" not in STAGE_REFUSALS[stage]
    assert answered.shown == []
    # Counted toward the run's tool-call limit.
    assert list(answered.deps.admitted_calls.values()) == [len(case.before) + 1]
    assert answered.turn.output == "The run buffered 3 features."


def test_each_refusal_says_what_to_do_instead() -> None:
    assert set(STAGE_REFUSALS) == {"read or ask", "read", "answer or ask", "answer"}
    for stage, refusal in STAGE_REFUSALS.items():
        assert refusal.startswith("This call did not run")
        assert "budget" not in refusal.lower()
        assert ("ask_user" in refusal) is stage.endswith("ask")
        assert ("workflow_describe_tool" in refusal) is stage.startswith("read")
    assert CARDS_SHOWN.startswith("This call did not run")
    assert "\n" not in CARDS_SHOWN and "budget" not in CARDS_SHOWN.lower()


#: The cards of what the answer points to: the open project.
SHOW: tuple[str, dict[str, Any]] = (
    "core_show_items",
    {"items": [{"kind": "project", "id": RUN_PROJECT, "note": "Where it ran"}]},
)
#: The responses before a step in the stage, and the run's tool-call limit:
#: as ``REFUSED``. In "read" and "answer" the run's tool calls are used up.
SHOWN_IN: dict[Stage, tuple[list[Response], int]] = {
    stage: (case.before, case.max_tool_calls) for stage, case in REFUSED.items()
}


def test_the_display_tools_are_the_card_tools() -> None:
    assert DISPLAY_TOOLS == {"core_show_items", "catalog_show_records"}
    assert DISPLAY_TOOLS <= set(BY_WIRE_NAME)


@pytest.mark.parametrize("stage", list(SHOWN_IN))
async def test_the_answers_cards_are_shown_in_every_stage(stage: Stage) -> None:
    """The cards of what the answer found run in every stage, also once the
    run's tool calls are used up: an answer ends with its cards."""
    before, max_tool_calls = SHOWN_IN[stage]
    answered = await _answer_run(
        *before,
        ["Here is the project.", SHOW],
        budget=RunBudget(
            max_tokens=PRODUCTION.max_tokens, max_tool_calls=max_tool_calls
        ),
    )
    assert _stage(answered.notes[len(before)]) == stage
    [shown] = _results(answered.turn, "core_show_items")
    assert shown.outcome != "failed"
    assert isinstance(shown.content, dict)
    assert shown.content["groups"][0]["items"][0]["name"] == "Run project"
    # A step whose call ran goes on to the model's answer.
    assert answered.turn.output == ANSWER


async def test_past_the_look_ups_the_cards_are_shown_in_one_step() -> None:
    """A model that keeps showing cards would make a model call of the whole
    context each time: past the look-ups, cards shown in a later step than
    the first are refused, which counts as a refused step."""
    answered = await _answer_run(*SPENT, [SHOW], [SHOW], budget=PRODUCTION)
    first, again = _results(answered.turn, "core_show_items")
    assert first.outcome != "failed"
    assert again.outcome == "failed" and again.content == CARDS_SHOWN
    # The refused step wrote no text: the run answers next.
    assert _stage(answered.notes[len(SPENT) + 2]) == "answer"
    assert answered.turn.output == ANSWER


def _showing_cards() -> Act:
    """Looks things up while it may; then writes the answer and shows its
    cards in one step, and closes the answer in the next."""
    shown = False

    def act(n: int, note: str | None) -> Response:
        nonlocal shown
        if note is None:
            return SIZED_LOOK_UP
        if not shown:
            shown = True
            return [ANSWER, SHOW]
        return ["The cards above open the project."]

    return act


@pytest.mark.parametrize("share", [CACHED_SHARE, 0.0])
@pytest.mark.parametrize("growth", GROWTHS)
async def test_an_answer_that_shows_its_cards_ends_within_the_limit(
    growth: int, share: float
) -> None:
    """With production numbers: the step that answers writes its text and
    shows its cards, and the model call after the cards closes the answer,
    with the same request but for the conversation."""
    answered = await _answer(_showing_cards(), growth=growth, share=share)
    [shown] = _results(answered.turn, SHOW[0])
    assert shown.outcome != "failed"
    first = _first_note(answered)
    assert len(answered.model.calls) == first + 2
    _same_requests(answered.model.calls)
    assert answered.turn.output == "The cards above open the project."
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


#: A card call whose arguments never validate: a model that cannot get them
#: right.
BAD_SHOW: tuple[str, dict[str, Any]] = ("core_show_items", {"items": "not a list"})
#: Core failing for the project the cards name.
CORE_DOWN = {
    ("GET", f"/api/v2/project/{RUN_PROJECT}"): httpx.Response(
        503, json={"detail": "down"}
    )
}


def _failing_cards(call: tuple[str, dict[str, Any]], text: str | None) -> Act:
    """Looks things up while it may; after the look-ups, shows cards every
    time, after ``text``."""

    def act(n: int, note: str | None) -> Response:
        if note is None:
            return SIZED_LOOK_UP
        return [text, call] if text else [call]

    return act


@pytest.mark.parametrize("text", [None, ANSWER])
@pytest.mark.parametrize(
    ("call", "core_routes"),
    [(BAD_SHOW, None), (SHOW, CORE_DOWN)],
    ids=["invalid", "down"],
)
@pytest.mark.parametrize("share", [CACHED_SHARE, 0.0])
@pytest.mark.parametrize("growth", GROWTHS)
async def test_cards_that_keep_failing_end_the_answer_within_the_limit(
    growth: int,
    share: float,
    call: tuple[str, dict[str, Any]],
    core_routes: dict[tuple[str, str], Any] | None,
    text: str | None,
) -> None:
    """Cards run past the tool-call limit and in every stage, so a card call
    that fails each time (arguments the model cannot get right, a service
    that is down) counts as a call that did not run: after a step of them the
    run answers, with one more step for a corrected call even when the step
    wrote text, and the second ends it with text, within the limit."""
    answered = await _answer(
        _failing_cards(call, text),
        growth=growth,
        share=share,
        core_routes=core_routes,
    )
    assert answered.turn.output == (text or CLOSING_TEXT["en"])
    first = _first_note(answered)
    assert len(answered.model.calls) == first + 2
    failed = _results(answered.turn, SHOW[0]) or _retries(answered.turn, SHOW[0])
    assert len(failed) == 2
    if call is SHOW:
        assert all("HTTP 503" in str(part.content) for part in failed)
    _same_requests(answered.model.calls)
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


async def test_a_card_call_that_failed_gets_its_corrected_call() -> None:
    """A card call with invalid arguments in the step that wrote the answer:
    the next step's corrected call shows the cards."""
    answered = await _answer_run(
        *SPENT, ["Here is the project.", BAD_SHOW], [SHOW], budget=PRODUCTION
    )
    [retry] = _retries(answered.turn, SHOW[0])
    assert "Invalid arguments" in str(retry.content)
    [shown] = _results(answered.turn, SHOW[0])
    assert shown.outcome != "failed"
    assert answered.turn.output == ANSWER


# -- the budget with production numbers --------------------------------------------


@pytest.mark.parametrize("growth", GROWTHS)
async def test_an_answer_reading_from_the_cache_looks_up_past_half_its_limit(
    growth: int,
) -> None:
    """At 90 % read from the cache, the look-ups go on past 100,000 weighted
    tokens: the calls that end the answer are counted at the share the newest
    call read from the cache. The answer still ends within the limit."""
    answered = await _answer(_look_up_then_answer, growth=growth)
    assert answered.turn.output == ANSWER
    assert answered.looked_up() > 100_000
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens
    notes = answered.notes()
    assert all(note is not None for note in notes[_first_note(answered) :])


@pytest.mark.parametrize("growth", GROWTHS)
async def test_without_cache_reads_an_answer_still_ends_within_the_limit(
    growth: int,
) -> None:
    """A provider that reports no cache reads: the calls that end the answer
    are sized at their whole context."""
    answered = await _answer(_look_up_then_answer, growth=growth, share=0.0)
    assert answered.turn.output == ANSWER
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


def _run_then_read(at: int, run: Response = (LAST_RUN_CALL,)) -> Act:
    """Looks up, runs the workflow in call ``at`` (``run``), and looks up on
    until the look-ups end; then reads the run's result once and writes its
    answer."""
    read = False

    def act(n: int, note: str | None) -> Response:
        nonlocal read
        if note is None:
            return list(run) if n == at else SIZED_LOOK_UP
        if not read and read_the_result(RESULT_READS) in note:
            read = True
            return [READ_CALL]
        return [ANSWER]

    return act


@pytest.mark.parametrize("share", [CACHED_SHARE, 0.0])
@pytest.mark.parametrize("growth", GROWTHS)
async def test_a_finished_runs_result_is_read_after_the_last_look_up(
    growth: int, share: float
) -> None:
    """The answer runs its workflow in a look-up and looks up on without
    writing about it, or runs it in its last look-up: the step after the
    look-ups may still read the result, and the answer that follows fits."""
    dry = await _answer(_look_up_then_answer, growth=growth, share=share)
    last = _first_note(dry) - 1
    runs: list[tuple[int, Response]] = [
        *((at, [LAST_RUN_CALL]) for at in range(max(last - 2, 0), last + 1)),
        # The dry run's last look-up and the run in one step: no look-up
        # follows it.
        (last, [*SIZED_LOOK_UP, LAST_RUN_CALL]),
    ]
    for at, run in runs:
        answered = await _answer(_run_then_read(at, run), growth=growth, share=share)
        notes = answered.notes()
        assert notes[at] is None
        reading = notes[_first_note(answered)]
        assert read_the_result(RESULT_READS) in reading, (at, notes)
        [read] = _results(answered.turn, READ_CALL[0])
        assert read.outcome != "failed"
        assert answered.turn.output == ANSWER
        assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens
    # The run took the last look-up.
    assert _first_note(answered) == last + 1


def _first_note(answered: _Answered) -> int:
    """The number of the answer's first call after its look-ups."""
    return next(n for n, note in enumerate(answered.notes()) if note is not None)


async def test_no_stage_flips_back_to_look_ups() -> None:
    """Once an answer's look-ups are over they stay over, also when the
    answer step reads far more from the cache than the look-ups did, which
    leaves the budget room for another look-up on paper."""
    # Without cache reads, the look-ups end early; the first answer step is
    # found in a dry run. From it on, every call reads 99 % from the cache.
    dry = await _answer(_look_up_then_answer, growth=4_000, share=0.0)
    first = _first_note(dry)

    def share(n: int) -> float:
        return 0.99 if n >= first else 0.0

    def act(n: int, note: str | None) -> Response:
        if note is None:
            return SIZED_LOOK_UP
        # The answer step tries one more look-up.
        return [("core_page_context", {})] if n == first else [ANSWER]

    answered = await _answer(act, growth=4_000, share=share)
    notes = answered.notes()
    assert notes[:first] == [None] * first
    assert all(note is not None for note in notes[first:])
    assert len(notes) == first + 2
    refused = _results(answered.turn, "core_page_context")[-1]
    assert refused.content == STAGE_REFUSALS["answer or ask"]
    assert answered.turn.output == ANSWER


# -- calls past the plan ------------------------------------------------------------


def _insisting(text: str | None = None, *, before: str | None = None) -> Act:
    """Looks things up while it may, writing ``before`` with the first
    look-up; after the look-ups, calls core_page_context again every time,
    after ``text``."""

    def act(n: int, note: str | None) -> Response:
        if note is None:
            return [before, *SIZED_LOOK_UP] if before and n == 0 else SIZED_LOOK_UP
        return (
            [text, ("core_page_context", {})] if text else [("core_page_context", {})]
        )

    return act


def _same_requests(calls: Sequence[_Call]) -> None:
    """Every call of the answer offers the same tools with the same
    instructions, and none sets a tool choice."""
    first = calls[0]
    for call in calls:
        assert (call.tools, call.instructions) == (first.tools, first.instructions)
        assert call.tool_choice is None


@pytest.mark.parametrize("share", [CACHED_SHARE, 0.0])
@pytest.mark.parametrize("growth", GROWTHS)
async def test_a_model_that_keeps_calling_refused_tools_ends_after_two_steps(
    growth: int, share: float
) -> None:
    """A model that keeps calling what the step that answers refuses, without
    a word: each attempt is a model call of the whole context. After the
    first refused step the run answers; the second ends it with the closing
    text in place of a model call, within the limit, and every call sent the
    same request but for the conversation."""
    answered = await _answer(_insisting(), growth=growth, share=share)
    assert answered.turn.output == CLOSING_TEXT["en"]
    first = _first_note(answered)
    calls = answered.model.calls
    assert len(calls) == first + 2
    refused = _results(answered.turn, "core_page_context")
    assert [part.content for part in refused] == [
        STAGE_REFUSALS[_stage(calls[first].note)],
        STAGE_REFUSALS["answer"],
    ]
    assert _stage(calls[-1].note) == "answer"
    _same_requests(calls)
    assert (calls[-1].usage.cache_read_tokens > 0) is (share > 0)
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens
    # The closing text is the answer's last response, as the user saw it.
    last = answered.turn.messages[-1]
    assert isinstance(last, ModelResponse)
    assert last.parts == [TextPart(CLOSING_TEXT["en"])]


@pytest.mark.parametrize("share", [CACHED_SHARE, 0.0])
@pytest.mark.parametrize("growth", GROWTHS)
async def test_a_refused_step_that_wrote_the_answer_ends_the_run_with_it(
    growth: int, share: float
) -> None:
    """The step that answers writes its answer and calls a tool its stage
    refuses: the run ends with that text, without another model call, and
    the history holds the refused call's result."""
    answered = await _answer(_insisting(ANSWER), growth=growth, share=share)
    assert answered.turn.output == ANSWER
    first = _first_note(answered)
    calls = answered.model.calls
    assert len(calls) == first + 1
    _same_requests(calls)
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens
    last = answered.turn.messages[-1]
    assert isinstance(last, ModelRequest)
    [refused] = last.parts
    assert isinstance(refused, ToolReturnPart)
    assert refused.tool_name == "core_page_context"
    # Recorded with the stage of the step it ends, as a request that is sent.
    assert last.metadata == {STAGE_KEY: _stage(calls[first].note)}


async def test_two_refused_steps_end_with_the_text_written_before() -> None:
    """The user has seen the text the answer wrote before: the run ends with
    it, and no closing text is added."""
    answered = await _answer(_insisting(before="Looking at the page."), growth=4_000)
    assert answered.turn.output == "Looking at the page."
    assert len(answered.model.calls) == _first_note(answered) + 2
    assert isinstance(answered.turn.messages[-1], ModelRequest)


async def test_the_closing_text_is_in_the_interface_language() -> None:
    answered = await _answer(_insisting(), growth=4_000, locale="de")
    assert answered.turn.output == CLOSING_TEXT["de"]
    assert set(CLOSING_TEXT) == {"en", "de"}
    for text in CLOSING_TEXT.values():
        assert "budget" not in text.lower() and "—" not in text and "–" not in text


async def test_a_step_with_a_call_that_ran_is_not_cut_short() -> None:
    """Only a step whose calls were all refused counts: one that ran a
    workflow beside a refused second run still reads its result."""
    answered = await _answer_run(
        *SPENT,
        [RUN_CALL, OTHER_RUN_CALL],
        budget=PRODUCTION,
        created=[RUN_WORKFLOW, OTHER_WORKFLOW],
    )
    assert _stage(answered.notes[LOOKED_UP + 1]) == "read or ask"


@pytest.mark.parametrize("growth", GROWTHS)
async def test_without_cache_reads_two_refused_cards_still_end_in_an_answer(
    growth: int,
) -> None:
    """A provider that caches nothing; the workflow runs in the answer's
    last look-up, and the model then sends its card without text twice,
    both refused until the result is written about (``REPORT_FIRST``): two
    calls past the plan. The hard limit leaves room for one call of the
    whole context beyond the plan's, so the run answers."""
    dry = await _answer(_look_up_then_answer, growth=growth, share=0.0)
    last = _first_note(dry) - 1
    cards = 0

    def act(n: int, note: str | None) -> Response:
        nonlocal cards
        if note is None:
            return [*SIZED_LOOK_UP, LAST_RUN_CALL] if n == last else SIZED_LOOK_UP
        if ANSWER_NOW_CARD in note and cards < 2:
            cards += 1
            return [("ask_user", CARD)]
        return [ANSWER]

    answered = await _answer(act, growth=growth, share=0.0)
    refused = _results(answered.turn, "ask_user")
    assert [part.content for part in refused] == [REPORT_FIRST, REPEATED_CARD]
    assert answered.turn.output == ANSWER


async def test_a_run_the_answer_step_started_is_not_offered_again() -> None:
    """A run the step that answers started counts once started, whatever
    came of it: one that failed is not offered again."""
    answered = await _answer_run(
        *SPENT,
        [OTHER_RUN_CALL],
        [OTHER_RUN_CALL],
        budget=PRODUCTION,
        created=[OTHER_WORKFLOW],
    )
    assert RUN_WHAT_YOU_BUILT in str(answered.notes[LOOKED_UP])
    failed, again = _results(answered.turn, "workflow_run")
    assert failed.outcome == "failed"
    assert failed.content != ANSWER_STEP_REFUSALS["workflow_run"]
    assert RUN_WHAT_YOU_BUILT not in str(answered.notes[LOOKED_UP + 1])
    assert again.content == ANSWER_STEP_REFUSALS["workflow_run"]


async def test_a_run_that_failed_still_takes_its_step() -> None:
    """One run per step: a second workflow does not run in the step of one
    that failed."""
    answered = await _answer_run(
        *SPENT,
        [OTHER_RUN_CALL, RUN_CALL],
        budget=PRODUCTION,
        created=[OTHER_WORKFLOW, RUN_WORKFLOW],
    )
    failed, second = _results(answered.turn, "workflow_run")
    assert failed.outcome == "failed"
    assert failed.content != ANSWER_STEP_REFUSALS["workflow_run"]
    assert second.content == ANSWER_STEP_REFUSALS["workflow_run"]


# -- a cache miss at the answer step -----------------------------------------------


async def test_an_answer_step_that_misses_the_cache_still_answers() -> None:
    """The calls that end an answer are planned at the cache reads of the
    newest call. A provider that misses its cache on the answer step charges
    its whole context: the hard limit leaves room for that one call, so the
    run answers, and the plan stays the same."""
    over = []
    for growth in GROWTHS:
        cached = await _answer(_look_up_then_answer, growth=growth)
        first = _first_note(cached)

        def share(n: int, first: int = first) -> float:
            return CACHED_SHARE if n < first else 0.0

        missed = await _answer(_look_up_then_answer, growth=growth, share=share)
        assert missed.turn.output == ANSWER
        assert missed.notes() == cached.notes()
        assert missed.model.calls[first].usage.cache_read_tokens == 0
        over.append(weighted_tokens(missed.usage) > PRODUCTION.max_tokens)
    # Past the planned tokens: without the room the miss would fail the run.
    assert any(over)


# -- what the step that answers may still do ---------------------------------------

RUN_CALL: tuple[str, dict[str, Any]] = ("workflow_run", {"workflow_id": RUN_WORKFLOW})
OTHER_WORKFLOW = "0b6f0000-0000-0000-0000-00000000f11f"
OTHER_RUN_CALL: tuple[str, dict[str, Any]] = (
    "workflow_run",
    {"workflow_id": OTHER_WORKFLOW},
)
#: The look-ups that spend the run's tool calls but its reserve: the step
#: after them, number ``LOOKED_UP``, answers, with room for a card.
LOOKED_UP = look_ups(PRODUCTION.max_tool_calls)
SPENT: list[Response] = [LOOK_UP] * LOOKED_UP


async def test_the_answer_step_runs_the_workflow_this_answer_built() -> None:
    """Pass 7 (Q29, Q31, Q38, Q43): the look-ups ended right after the
    workflow was created, and the only move left was a card asking whether
    to run it. The step that answers may still run it, and the result is
    read before the answer."""
    answered = await _answer_run(
        *SPENT, [RUN_CALL], budget=PRODUCTION, created=[RUN_WORKFLOW]
    )
    note = answered.notes[LOOKED_UP]
    assert _stage(note) == "answer or ask"
    assert RUN_WHAT_YOU_BUILT in str(note)
    [run] = _results(answered.turn, "workflow_run")
    assert run.outcome != "failed"
    assert isinstance(run.content, dict) and run.content["status"] == "succeeded"
    assert _stage(answered.notes[LOOKED_UP + 1]) == "read or ask"
    assert answered.turn.output == ANSWER


@pytest.mark.parametrize(
    ("before", "call", "created", "offered"),
    [
        # A workflow this answer did not create, beside one it did.
        (SPENT, OTHER_RUN_CALL, [RUN_WORKFLOW], True),
        # A workflow of the project the answer did not create.
        (SPENT, RUN_CALL, [], False),
        # The answer ran it already and wrote about its result.
        (
            [[RUN_CALL], [ANSWER, *LOOK_UP], *[LOOK_UP] * (LOOKED_UP - 2)],
            RUN_CALL,
            [RUN_WORKFLOW],
            False,
        ),
    ],
)
async def test_the_answer_step_runs_no_other_workflow(
    before: list[Response],
    call: tuple[str, dict[str, Any]],
    created: list[str],
    offered: bool,
) -> None:
    answered = await _answer_run(*before, [call], budget=PRODUCTION, created=created)
    note = answered.notes[LOOKED_UP]
    assert _stage(note) == "answer or ask"
    assert (RUN_WHAT_YOU_BUILT in str(note)) is offered
    refused = _results(answered.turn, "workflow_run")[-1]
    assert refused.outcome == "failed"
    assert refused.content == ANSWER_STEP_REFUSALS["workflow_run"]
    assert answered.turn.output == ANSWER


async def test_the_answer_step_runs_one_workflow_before_its_result_is_read() -> None:
    """Two workflows built in the answer: the step runs one, whose result
    takes the room kept for reading, and refuses the other."""
    answered = await _answer_run(
        *SPENT,
        [RUN_CALL, OTHER_RUN_CALL],
        budget=PRODUCTION,
        created=[RUN_WORKFLOW, OTHER_WORKFLOW],
    )
    first, second = _results(answered.turn, "workflow_run")
    assert first.outcome != "failed"
    assert second.outcome == "failed"
    assert second.content == ANSWER_STEP_REFUSALS["workflow_run"]
    assert _stage(answered.notes[LOOKED_UP + 1]) == "read or ask"


#: The newest call of a run near its limits: a context of 100,000 tokens,
#: 90 % of them read from the cache. A step that answers from it costs
#: 19,703 (10,703 uncached and 90,000 read from the cache).
NEAR_THE_LIMIT = RequestUsage(
    input_tokens=100_000, cache_read_tokens=90_000, output_tokens=OUTPUT
)


def _step(
    deps: RunDeps, messages: list[ModelMessage], spent: int
) -> RunContext[RunDeps]:
    """Step 2 of a run that has spent ``spent`` weighted tokens, as it is
    prepared (``messages`` end with its request) or as its calls run
    (``messages`` end with its response)."""
    return RunContext(
        deps=deps,
        model=TestModel(),
        usage=RunUsage(requests=2, input_tokens=spent),
        messages=messages,
        run_id="r1",
        run_step=2,
        tool_call_id="c2",
    )


@pytest.mark.parametrize(("left", "runs"), [(60_000, True), (35_000, False)])
async def test_the_answer_step_runs_what_it_built_only_while_its_result_can_be_read(
    left: int, runs: bool
) -> None:
    """The step that answers runs a workflow the answer built only while a
    step that reads the run's result and the answer step still fit: twice
    19,703 and 8,000 for answering, which 60,000 left of the budget holds and
    35,000 does not, though the answer step alone fits both. Decided as the
    step is prepared, so the note that offers the run and the call agree."""
    spent = PRODUCTION.max_tokens - left

    async def emit(event: Any) -> None:
        return None

    page = parse_context({"surface": "project.workflows", "project_id": RUN_PROJECT})
    env = tool_env(fake_clients(), page=page)
    env.workflows_created.add(RUN_WORKFLOW)
    deps = RunDeps(message_id="m1", emit=emit, budget=PRODUCTION, env=env)
    looked_up: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("Run it")], run_id="r1"),
        ModelResponse(
            parts=[ToolCallPart("core_page_context", {}, tool_call_id="c1")],
            usage=NEAR_THE_LIMIT,
            run_id="r1",
        ),
        ModelRequest(
            parts=[ToolReturnPart("core_page_context", "page", tool_call_id="c1")],
            run_id="r1",
        ),
    ]
    prepared = _step(deps, looked_up, spent)
    call = next_call(looked_up, "r1")
    assert PRODUCTION.spent(prepared.usage, call)
    assert PRODUCTION.answer_fits(prepared.usage, call)
    assert answer_step(prepared) == "answer or ask"
    assert PRODUCTION.read_fits(prepared.usage, call) is runs
    assert runnable_workflows(prepared) == ([RUN_WORKFLOW] if runs else [])
    running = _step(
        deps,
        [
            *looked_up,
            ModelResponse(
                parts=[ToolCallPart(*RUN_CALL, tool_call_id="c2")],
                usage=NEAR_THE_LIMIT,
                run_id="r1",
            ),
        ],
        spent + 20_000,
    )
    if runs:
        # The step's own call does not undo what its preparation decided.
        assert runnable_workflows(running) == [RUN_WORKFLOW]
        return
    with pytest.raises(ToolFailed) as refused:
        await _tool(RUN).function(running, **RUN_CALL[1])  # type: ignore[call-arg]
    assert refused.value.message == ANSWER_STEP_REFUSALS["workflow_run"]
    # Counted toward the run's tool-call limit.
    assert deps.admitted_calls == {"r1": 1}


@pytest.mark.parametrize("share", [CACHED_SHARE, 0.0])
@pytest.mark.parametrize("growth", GROWTHS)
async def test_the_first_answer_step_runs_what_the_answer_built(
    growth: int, share: float
) -> None:
    """With production numbers, also on a provider without caching: the
    step after the look-ups runs the workflow the answer built, and the
    answer that follows fits. Reading from the cache, a step that reads the
    run's result comes before it; otherwise it does when it still fits, and
    the answer reads the run's summary."""
    read = False

    def act(n: int, note: str | None) -> Response:
        nonlocal read
        if note is None:
            return SIZED_LOOK_UP
        if RUN_WHAT_YOU_BUILT in note:
            return [RUN_CALL]
        if not read and read_the_result(RESULT_READS) in note:
            read = True
            return [READ_CALL]
        return [ANSWER]

    answered = await _answer(act, growth=growth, share=share, created=[RUN_WORKFLOW])
    [run] = _results(answered.turn, "workflow_run")
    assert run.outcome != "failed"
    reads = _results(answered.turn, READ_CALL[0])
    assert all(read.outcome != "failed" for read in reads)
    if share == CACHED_SHARE:
        assert len(reads) == 1
    assert answered.turn.output == ANSWER
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


CENSUS = "de_zensus_2022_100m"
DISTRICTS = "hh_bezirke"
ADD_CENSUS: tuple[str, dict[str, Any]] = (
    "project_add_catalog_layer",
    {"catalog_id": CENSUS},
)
ADD_DISTRICTS: tuple[str, dict[str, Any]] = (
    "project_add_catalog_layer",
    {"catalog_id": DISTRICTS},
)
ADDED = {
    ("POST", f"/api/v2/project/{RUN_PROJECT}/layer-catalog"): [
        {"id": 501, "name": "Zensus 2022 - Bevölkerung", "type": "feature"}
    ]
}


def _picks(
    *, answering: bool, earlier: str = DISTRICTS, now: str = CENSUS
) -> AskHistory:
    """An earlier card where the user picked the district table (``earlier``
    in its adds), and a card where they picked the census grid (``now``);
    with ``answering``, this message answers that second card."""

    def card(header: str, label: str, dataset: str) -> AskUserInput:
        return AskUserInput.model_validate(
            {
                "questions": [
                    {
                        "question": f"Which {header.lower()} should the workflow use?",
                        "header": header,
                        "options": [
                            {"label": label, "value": "picked", "adds": [dataset]},
                            {"label": "Leave it open", "description": "Later"},
                        ],
                    }
                ]
            }
        )

    def picked(card_id: str) -> CardAnswer:
        return CardAnswer.model_validate(
            {"card_id": card_id, "answers": [{"question": 0, "options": [0]}]}
        )

    cards = {
        "ask-p1": card("Areas", "District table", earlier),
        "ask-p2": card("Residents", "Census grid", now),
    }
    history = AskHistory(cards=cards, answers={"ask-p1": picked("ask-p1")})
    if answering:
        return history.with_answer(picked("ask-p2"))
    return AskHistory(
        cards=cards, answers={**history.answers, "ask-p2": picked("ask-p2")}
    )


async def test_the_answer_step_adds_the_datasets_the_user_just_picked() -> None:
    """Pass 7 (Q25, Q30, Q36, Q43): adding the data the user picked was a
    look-up, so an answer started by the pick could end with a card that
    only asked to add it."""
    answered = await _answer_run(
        *SPENT,
        [ADD_CENSUS],
        budget=PRODUCTION,
        asks=_picks(answering=True),
        core_routes=ADDED,
    )
    assert ADD_WHAT_WAS_PICKED in str(answered.notes[LOOKED_UP])
    [added] = _results(answered.turn, "project_add_catalog_layer")
    assert added.outcome != "failed"
    assert isinstance(added.content, dict)
    assert added.content["layers"][0]["layer_project_id"] == 501
    # Added, it is not offered again.
    assert ADD_WHAT_WAS_PICKED not in str(answered.notes[LOOKED_UP + 1])


@pytest.mark.parametrize(
    ("call", "answering"),
    [
        # Picked in an earlier card, not in the one that started the answer.
        (ADD_DISTRICTS, True),
        # The pick is the conversation's, but no card answer came with this
        # message.
        (ADD_CENSUS, False),
    ],
)
async def test_the_answer_step_adds_nothing_else(
    call: tuple[str, dict[str, Any]], answering: bool
) -> None:
    answered = await _answer_run(
        *SPENT,
        [call],
        budget=PRODUCTION,
        asks=_picks(answering=answering),
        core_routes=ADDED,
    )
    assert (ADD_WHAT_WAS_PICKED in str(answered.notes[LOOKED_UP])) is answering
    refused = _results(answered.turn, "project_add_catalog_layer")[-1]
    assert refused.outcome == "failed"
    assert refused.content == ANSWER_STEP_REFUSALS["project_add_catalog_layer"]


CENSUS_BUNDLE = "de_zensus_2022"
DISTRICTS_BUNDLE = "hh_verwaltungsgrenzen"


def _bundle(item: str, *members: str) -> dict[str, Any]:
    return {
        "kind": "collection",
        "collection": {"id": item, "title": item},
        "items": [{"id": member} for member in members],
    }


@pytest.mark.parametrize(
    ("dataset", "added"),
    [
        # A member of the bundle the pick that started the answer adds.
        ("de_zensus_2022_100m", True),
        # A member of a bundle picked in an earlier card.
        ("hh_bezirke", False),
    ],
)
async def test_the_answer_step_adds_a_member_of_the_bundle_just_picked(
    dataset: str, added: bool
) -> None:
    """The step accepts what the add tool's own check accepts for the pick
    that started the answer: an option that adds a bundle lets each of its
    members be added."""
    catalog = Recorder(
        {
            ("GET", f"/stac/resolve/{CENSUS_BUNDLE}"): _bundle(
                CENSUS_BUNDLE, "de_zensus_2022_100m", "de_zensus_2022_alter"
            ),
            ("GET", f"/stac/resolve/{DISTRICTS_BUNDLE}"): _bundle(
                DISTRICTS_BUNDLE, "hh_bezirke"
            ),
        }
    )
    answered = await _answer_run(
        *SPENT,
        [("project_add_catalog_layer", {"catalog_id": dataset})],
        budget=PRODUCTION,
        asks=_picks(answering=True, earlier=DISTRICTS_BUNDLE, now=CENSUS_BUNDLE),
        core_routes=ADDED,
        catalog=catalog,
    )
    [result] = _results(answered.turn, "project_add_catalog_layer")
    if added:
        assert result.outcome != "failed"
        assert isinstance(result.content, dict) and result.content["layers"]
        # The step's check found the pick; the add tool's own check does not
        # look the bundles up again.
        assert catalog.paths().count(f"/stac/resolve/{CENSUS_BUNDLE}") == 1
        assert f"/stac/resolve/{DISTRICTS_BUNDLE}" not in catalog.paths()
    else:
        assert result.outcome == "failed"
        assert result.content == ANSWER_STEP_REFUSALS["project_add_catalog_layer"]
        # Only the pick that started the answer was read: an earlier card's
        # bundle was not looked up.
        assert f"/stac/resolve/{CENSUS_BUNDLE}" in catalog.paths()
        assert f"/stac/resolve/{DISTRICTS_BUNDLE}" not in catalog.paths()


@pytest.mark.parametrize(
    "call",
    [
        ("workflow_run", {"workflow_id": "the new workflow"}),
        ("project_add_catalog_layer", {"catalog_id": CENSUS, "layer": 1}),
    ],
)
async def test_a_call_of_the_answer_step_with_invalid_arguments_gets_their_error(
    call: tuple[str, dict[str, Any]],
) -> None:
    """Not the stage's refusal, which would not say what to fix: nothing
    runs either way."""
    answered = await _answer_run(
        *SPENT,
        [call],
        budget=PRODUCTION,
        created=[RUN_WORKFLOW],
        asks=_picks(answering=True),
    )
    [retry] = _retries(answered.turn, call[0])
    assert "Invalid arguments" in str(retry.content)
    assert _results(answered.turn, call[0]) == []


def test_the_answer_steps_refusals_say_what_it_still_allows() -> None:
    for tool, refusal in ANSWER_STEP_REFUSALS.items():
        assert refusal.startswith("This call did not run")
        assert "budget" not in refusal.lower()
        assert tool in refusal and "ask_user" in refusal
        assert "\n" not in refusal


# -- a change asked for late in a conversation on the map page --------------------

#: The first call of a third message on the map page: the page's 40 tools
#: (about 27,500 tokens), the style skill an earlier answer loaded (about
#: 8,600) and the earlier answers' results, at both ends of what such a
#: conversation sends.
MAP_CONTEXTS = [50_000, 65_000]
MAP_PAGE = {"surface": "project.map", "project_id": MAP_PROJECT_ID}
#: The points layer the conversation is about, and what its third message
#: asks to change.
POINTS_LAYER = 32
SMALLER: tuple[str, dict[str, Any]] = (
    "style_update",
    {
        "layer_project_id": POINTS_LAYER,
        "operations": [{"op": "set", "path": "/symbol/marker/size", "value": 5}],
    },
)
CHANGED = "The points are smaller now."
#: The reads before the change: statistics of the classified field and two
#: parts of the style.
CATEGORY_READS: Response = [
    (
        "project_field_statistics",
        {"layer_project_id": POINTS_LAYER, "field": "category"},
    ),
    ("style_get", {"layer_project_id": POINTS_LAYER, "part": "/classify/category"}),
]
SYMBOL_READ: Response = [
    ("style_get", {"layer_project_id": POINTS_LAYER, "part": "/symbol"})
]


def _earlier_turns() -> list[ModelMessage]:
    """Two earlier answers of the conversation: the first loaded the style
    skill and changed the style, the second read and changed it again."""
    messages: list[ModelMessage] = []
    for turn, (prompt, calls) in enumerate(
        [
            (
                "Color the points by category",
                [
                    ("skills_load", {"name": "style-a-map"}, "The style skill. " * 200),
                    ("style_update", {"layer_project_id": POINTS_LAYER}, "Saved."),
                ],
            ),
            (
                "Use other colors",
                [
                    (
                        "style_get",
                        {"layer_project_id": POINTS_LAYER},
                        "A style. " * 200,
                    ),
                    ("style_update", {"layer_project_id": POINTS_LAYER}, "Saved."),
                ],
            ),
        ]
    ):
        run_id = f"earlier-{turn}"
        messages.append(ModelRequest(parts=[UserPromptPart(prompt)], run_id=run_id))
        for n, (name, args, result) in enumerate(calls):
            call_id = f"earlier-{turn}-{n}"
            messages.append(
                ModelResponse(
                    parts=[ToolCallPart(name, args, tool_call_id=call_id)],
                    run_id=run_id,
                )
            )
            messages.append(
                ModelRequest(
                    parts=[ToolReturnPart(name, result, tool_call_id=call_id)],
                    run_id=run_id,
                )
            )
        messages.append(ModelResponse(parts=[TextPart("Done.")], run_id=run_id))
    return messages


@dataclass
class _MapAnswered:
    turn: Turn
    model: _Production
    usage: RunUsage
    state: MapState

    def size(self) -> Any:
        style = self.state.styles[self.state.active_style_id(POINTS_LAYER)]
        return style.document["symbol"]["marker"]["size"]


async def _map_answer(
    act: Act, *, first: int, share: Callable[[int], float]
) -> _MapAnswered:
    """The third message of a conversation about the points layer on the map
    page, under the production budget, as the run manager runs it."""
    state = MapState()
    page = parse_context(MAP_PAGE)

    async def emit(event: Any) -> None:
        return None

    deps = RunDeps(
        message_id="m3",
        emit=emit,
        prompt_note=render_note(page, None, "en"),
        budget=PRODUCTION,
    )
    deps.env = tool_env(
        fake_clients(
            core=map_core(state), geoapi=_map_geoapi(), processes=_map_processes()
        ),
        page=page,
        emit_data=deps.emit_data,
    )

    async def on_event(event: Any) -> None:
        return None

    model = _Production(act, share=share, first=first)
    usage = RunUsage()
    turn = await run_turn(
        build_agent(model),
        with_note(deps.prompt_note, "Can we show fewer points, they overlap"),
        deps=deps,
        on_event=on_event,
        message_history=_earlier_turns(),
        usage_limits=PRODUCTION.usage_limits(),
        usage=usage,
    )
    return _MapAnswered(turn=turn, model=model, usage=usage, state=state)


def _missed_second(n: int) -> float:
    """Every call reads 92 % of its input from the cache, but the second,
    which the provider served without it."""
    return 0.0 if n == 1 else 0.92


def _reads_then_change(n: int, note: str | None) -> Response:
    """Three reads in two steps, the change, then the answer."""
    return [CATEGORY_READS, SYMBOL_READ, [SMALLER]][n] if n < 3 else [CHANGED]


@pytest.mark.parametrize("first", MAP_CONTEXTS)
async def test_a_cache_miss_leaves_room_for_the_change_the_user_asked_for(
    first: int,
) -> None:
    """The third message of a map conversation: three reads, then the
    change. The provider served the answer's second call without its cache;
    the change still runs, and the answer fits."""
    answered = await _map_answer(_reads_then_change, first=first, share=_missed_second)
    assert answered.model.calls[1].usage.cache_read_tokens == 0
    [change] = _results(answered.turn, "style_update")
    assert change.outcome != "failed", change.content
    assert answered.size() == 5
    assert answered.turn.output == CHANGED
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


async def test_an_answer_that_continues_a_conversation_keeps_its_prefix() -> None:
    """Through the production mapping, after two earlier answers with long
    results and reasoning (which the history shortens and leaves out): each
    request of the answer starts with the whole request before it, so a call
    that reads nothing from the cache is the provider's miss."""
    history = _earlier_turns()
    history[1] = replace(
        history[1],  # type: ignore[arg-type]
        parts=[ThinkingPart("Which skill fits?"), *history[1].parts],
    )
    calls = 0

    def reply(n: int, body: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return LOOK_UP_MESSAGE if calls < 3 else {"role": "assistant", "content": FOUND}

    result, bodies = await _through_openrouter(reply, history)
    assert result.output == FOUND and len(bodies) == 3
    for before, after in zip(bodies, bodies[1:]):
        sent = _without_cache_markers(before["messages"])
        assert _without_cache_markers(after["messages"][: len(sent)]) == sent
    assert "Which skill fits?" not in json.dumps(bodies[0])


def _reads_until_the_note_then_change() -> Act:
    """Reads while it may look things up; in the step that answers, makes
    the change once the note offers it, then answers."""
    changed = False

    def act(n: int, note: str | None) -> Response:
        nonlocal changed
        if note is None:
            return CATEGORY_READS if n % 2 == 0 else SYMBOL_READ
        if not changed and make_the_change(MAP_WRITES) in note:
            changed = True
            return [SMALLER]
        return [CHANGED]

    return act


#: The writes the map page offers that the step that answers may still make.
MAP_WRITES = ("style_update", "map_update", "workflow_update", "undo_changes")


@pytest.mark.parametrize(
    ("first", "share"),
    [
        (50_000, _missed_second),
        (65_000, _missed_second),
        # A provider without caching: the look-ups end after the fifth.
        (50_000, lambda n: 0.0),
        # The answer's first call missed: there is no hit before it.
        (50_000, lambda n: 0.0 if n == 0 else 0.92),
    ],
    ids=["50k-missed", "65k-missed", "50k-uncached", "50k-cold-first"],
)
async def test_reads_never_crowd_out_the_change_the_user_asked_for(
    first: int, share: Callable[[int], float]
) -> None:
    """A model that reads as long as it may: the step that answers may still
    make the change, the note says so, and the answer after it fits."""
    answered = await _map_answer(
        _reads_until_the_note_then_change(), first=first, share=share
    )
    notes = answered.model.calls
    first_note = next(n for n, call in enumerate(notes) if call.note is not None)
    note = notes[first_note].note
    assert _stage(note) == "answer or ask"
    assert make_the_change(MAP_WRITES) in str(note)
    [change] = _results(answered.turn, "style_update")
    assert change.outcome != "failed", change.content
    assert answered.size() == 5
    assert answered.turn.output == CHANGED
    assert len(notes) == first_note + 2
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


@pytest.mark.parametrize(("left", "runs"), [(60_000, True), (35_000, False)])
async def test_the_answer_step_makes_the_change_only_while_the_answer_after_it_fits(
    left: int, runs: bool
) -> None:
    """The step that answers makes the change the user asked for only while
    it and the answer step after it fit: twice 19,703 and 8,000 for
    answering, which 60,000 left of the budget holds and 35,000 does not.
    Decided as the step is prepared, so the note that offers the change and
    the call agree."""
    spent = PRODUCTION.max_tokens - left

    async def emit(event: Any) -> None:
        return None

    state = MapState()
    env = tool_env(
        fake_clients(
            core=map_core(state), geoapi=_map_geoapi(), processes=_map_processes()
        ),
        page=parse_context(MAP_PAGE),
    )
    deps = RunDeps(message_id="m1", emit=emit, budget=PRODUCTION, env=env)
    looked_up: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("Smaller points")], run_id="r1"),
        ModelResponse(
            parts=[ToolCallPart(*SYMBOL_READ[0], tool_call_id="c1")],  # type: ignore[misc]
            usage=NEAR_THE_LIMIT,
            run_id="r1",
        ),
        ModelRequest(
            parts=[ToolReturnPart("style_get", "a style", tool_call_id="c1")],
            run_id="r1",
        ),
    ]
    prepared = _step(deps, looked_up, spent)
    assert answer_step(prepared) == "answer or ask"
    assert answer_writes(prepared) == (list(MAP_WRITES) if runs else [])
    running = _step(
        deps,
        [
            *looked_up,
            ModelResponse(
                parts=[ToolCallPart(*SMALLER, tool_call_id="c2")],
                usage=NEAR_THE_LIMIT,
                run_id="r1",
            ),
        ],
        spent + 20_000,
    )
    spec = BY_WIRE_NAME["style_update"]
    if runs:
        result = await _tool(spec).function(running, **SMALLER[1])  # type: ignore[call-arg]
        assert result["revision_after"] == 2
        return
    with pytest.raises(ToolFailed) as refused:
        await _tool(spec).function(running, **SMALLER[1])  # type: ignore[call-arg]
    assert refused.value.message == ANSWER_STEP_REFUSALS["style_update"]
    assert (
        state.styles[state.active_style_id(POINTS_LAYER)].document["symbol"]["marker"][
            "size"
        ]
        == 10
    )


def test_the_note_names_the_writes_of_the_page() -> None:
    assert make_the_change(["workflow_update"]) == (
        "If the user asked for a change, you may still make it with one call of "
        "workflow_update, without reading anything first, and then answer."
    )
    assert "style_update, map_update, workflow_update or undo_changes" in (
        make_the_change(MAP_WRITES)
    )


#: A change whose operation names no part of a style: it is not saved, and
#: the result says what to fix.
BAD_CHANGE: tuple[str, dict[str, Any]] = (
    "style_update",
    {
        "layer_project_id": POINTS_LAYER,
        "operations": [{"op": "set", "path": "/nothing/here", "value": 5}],
    },
)


@pytest.mark.parametrize("first", MAP_CONTEXTS)
async def test_a_change_the_answer_step_got_wrong_is_corrected_in_the_next_step(
    first: int,
) -> None:
    """The change in the step that answers is not saved; the next step may
    still make it while it and the answer after it fit, and does."""
    tries: list[tuple[str, dict[str, Any]]] = [BAD_CHANGE, SMALLER]

    def act(n: int, note: str | None) -> Response:
        if note is None:
            return CATEGORY_READS if n % 2 == 0 else SYMBOL_READ
        if tries and make_the_change(MAP_WRITES) in note:
            return [tries.pop(0)]
        return [CHANGED]

    answered = await _map_answer(act, first=first, share=_missed_second)
    failed, change = _results(answered.turn, "style_update")
    assert "Not saved" in str(failed.content)
    assert change.outcome != "failed", change.content
    assert answered.size() == 5
    assert answered.turn.output == CHANGED
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


@pytest.mark.parametrize("first", MAP_CONTEXTS)
@pytest.mark.parametrize(
    ("share", "planned"),
    [
        (_missed_second, True),
        (lambda n: 0.0, True),
        # After its first call the provider never reads from its cache
        # again, so the miss the plan forgives is followed by more.
        (lambda n: 0.92 if n == 0 else 0.0, False),
    ],
    ids=["missed", "uncached", "misses-after-first"],
)
async def test_an_answer_that_keeps_changing_ends_within_the_limit(
    first: int, share: Callable[[int], float], planned: bool
) -> None:
    """A model that makes another change in every step it may: each change
    past the look-ups needs room for itself and the answer after it, so the
    changes stop, and the answer ends within the planned tokens. A provider
    that misses its cache again after the miss the plan forgave costs more
    than planned, within the room the hard limit keeps for one such call."""

    def act(n: int, note: str | None) -> Response:
        size = 1 + n % 7
        change = (
            "style_update",
            {
                **SMALLER[1],
                "operations": [
                    {"op": "set", "path": "/symbol/marker/size", "value": size}
                ],
            },
        )
        return [change] if note is None or "style_update" in note else ["Done."]

    answered = await _map_answer(act, first=first, share=share)
    assert answered.turn.output in ("Done.", CLOSING_TEXT["en"])
    most_cached = max(call.usage.cache_read_tokens for call in answered.model.calls)
    margin = (1 - CACHE_READ_WEIGHT) * most_cached
    assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens + margin
    if planned:
        assert weighted_tokens(answered.usage) <= PRODUCTION.max_tokens


@pytest.mark.parametrize("stage", ["read or ask", "read"])
async def test_a_step_that_reads_a_runs_result_may_still_style_its_map(
    stage: Stage,
) -> None:
    """Landsberg (07.12.2026): a long Kita answer read its run's result in the
    read stage and its style and map writes were refused, so every saved
    layer kept its default look. The room for them is kept
    (``COMPOSE_CALLS``): a read step prepared while the map waits may make
    them all, the first one using that room up included; a read step without
    a map to compose still may not."""
    from assistant.tools.toolset import compose_writes

    async def emit(event: Any) -> None:
        return None

    state = MapState()
    env = tool_env(
        fake_clients(
            core=map_core(state), geoapi=_map_geoapi(), processes=_map_processes()
        ),
        page=parse_context(MAP_PAGE),
    )
    deps = RunDeps(message_id="m1", emit=emit, budget=PRODUCTION, env=env)
    running = _step(
        deps,
        [
            ModelRequest(parts=[UserPromptPart("Smaller points")], run_id="r1"),
            ModelResponse(
                parts=[ToolCallPart(*SMALLER, tool_call_id="c2")],  # type: ignore[misc]
                usage=NEAR_THE_LIMIT,
                run_id="r1",
            ),
        ],
        PRODUCTION.max_tokens - 60_000,
    )
    spec = BY_WIRE_NAME["style_update"]
    deps.stages["r1"] = (2, stage)
    # No map to compose: the read step only reads.
    assert compose_writes(running) == []
    with pytest.raises(ToolFailed) as refused:
        await _tool(spec).function(running, **SMALLER[1])  # type: ignore[call-arg]
    assert refused.value.message == STAGE_REFUSALS[stage]
    # The run left a map to compose when the step was prepared.
    env.compose_left = 1
    deps.compose_room["r1"] = 2
    assert compose_writes(running) == ["style_update", "map_update"]
    result = await _tool(spec).function(running, **SMALLER[1])  # type: ignore[call-arg]
    assert result["revision_after"] == 2
    # Its room used up by the step's first write, the next one still runs,
    # up to MAX_COMPOSE_WRITES in the step.
    env.compose_left = 0
    assert compose_writes(running) == ["style_update", "map_update"]
    from assistant.tools.toolset import MAX_COMPOSE_WRITES, _stage_allows

    allowed = [
        await _stage_allows(running, stage, spec, SMALLER[1])
        for _ in range(MAX_COMPOSE_WRITES + 1)
    ]
    # The write above was the first of the step.
    assert allowed == [True] * (MAX_COMPOSE_WRITES - 1) + [False, False]
