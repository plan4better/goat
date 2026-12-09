"""Detached agent runs (spec §6.1).

A run is an asyncio task in the replica that accepted it. Every event is
written to ``run_event`` (durable) and published on the bus (live). The task
holds a lease; a replica that dies stops renewing it, and any replica's sweeper
then ends the run as ``interrupted``. Cancel goes to the owning replica through
the control channel when the run is not local.

A run ends exactly once: ``Repository.finish_run`` is a compare-and-set, and
only the caller that won it emits the final ``RunEnded``.
"""

import asyncio
import base64
import binascii
import logging
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    AgentStreamEvent,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage
from pydantic_core import to_jsonable_python

from assistant.agent import PartIds, RunDeps, build_agent
from assistant.asks import (
    AskHistory,
    CardAnswer,
    answer_lines,
    answer_problem,
    typed_texts,
)
from assistant.budget import RunBudget
from assistant.bus import CONTROL_CHANNEL, EventBus, events_channel
from assistant.clock import AnswerClock
from assistant.config import AssistantSettings
from assistant.context import NO_PAGE, PageContext, dump_context, parse_context
from assistant.credits import AiCredits, answer_steps, charged
from assistant.documents.attach import RETENTION as DOCUMENT_RETENTION
from assistant.documents.attach import ReadScans
from assistant.documents.ocr import look, transcribe
from assistant.events import (
    EVENT_ADAPTER,
    RunEnded,
    RunErrorCode,
    RunEvent,
    RunStarted,
    RunStatus,
    ToolCalled,
    ToolFailed,
    ToolReturned,
    UsageReported,
    fold_parts,
)
from assistant.history import SHOWN_TOOLS
from assistant.llm.endpoints import EndpointPolicy
from assistant.llm.failures import (
    ProviderFailure,
    admin_message,
    classify_failure,
    failure_code,
    log_text,
    redact,
    secrets_of,
    user_message,
)
from assistant.llm.providers import ModelOpener, OpenModels, Target, open_models
from assistant.llm.resolution import ModelResolver, Resolution
from assistant.login import Login, StaticLogin
from assistant.org_repo import OrgSettingsRepository
from assistant.prompt import render_note, with_note
from assistant.repo import ACTIVE, Repository
from assistant.runs.titles import generate_title
from assistant.runs.translate import EventTranslator
from assistant.runs.turn import run_turn
from assistant.surfaces import Locale, Surface
from assistant.tools.http import ServiceClients
from assistant.tools.registry import BY_WIRE_NAME
from assistant.tools.runtime import ToolEnv, client_secrets
from assistant.tools.skills import loaded_skills
from assistant.tools.toolset import earlier_writes
from assistant.workflows.runs import ConversationRuns

logger = logging.getLogger(__name__)

AgentFactory = Callable[[Model], Agent[RunDeps, str]]

#: Shown in the conversation when GOAT AI answers instead of the organization's
#: provider (spec §4.6: fallback only when the admin enabled it, never silent).
FALLBACK_CAVEAT = (
    "Your organization's AI provider is unavailable. This answer uses GOAT AI, "
    "so this request was processed by GOAT AI's model provider."
)

#: A title is a nicety; a slow model must not hold the task open.
TITLE_TIMEOUT_SECONDS = 30.0
#: Scanned pages of an attached file read at once, and how long one may take.
OCR_CONCURRENCY = 4
OCR_TIMEOUT_SECONDS = 120
#: How long a run waits for the map page's picture of its map (``map.screenshot``):
#: the page takes it in well under a second; a page that does not answer in
#: this time has no map drawn.
SNAPSHOT_WAIT_SECONDS = 15.0
#: How long a page's "no picture" waits for another tab's picture.
UNAVAILABLE_GRACE_SECONDS = 1.5
#: The data part that asks the open map page for a picture of its map.
SNAPSHOT_PART = "map-snapshot"

SHUTTING_DOWN = "The assistant is shutting down."


class ShuttingDown(RuntimeError):  # noqa: N818
    """Raised by ``start_run`` once ``stop()`` has begun."""

    def __init__(self) -> None:
        super().__init__(SHUTTING_DOWN)


class SurfaceDisabled(Exception):  # noqa: N818
    """The page's surface is switched off (``ASSISTANT_DISABLED_SURFACES``)."""

    def __init__(self, surface: Surface) -> None:
        super().__init__(surface)
        self.surface = surface


class InvalidAnswer(ValueError):  # noqa: N818
    """The answer does not fit a card of the conversation; nothing is stored."""


class UnknownDocument(ValueError):  # noqa: N818
    """A message names a file its conversation does not hold; nothing is stored."""


def _answered(asks: AskHistory, answer: CardAnswer) -> tuple[AskHistory, str]:
    """The conversation's cards and answers with ``answer`` added, and the
    answer as the model reads it. Raises ``InvalidAnswer``."""
    card = asks.cards.get(answer.card_id)
    if card is None:
        raise InvalidAnswer("There is no such card in this conversation.")
    if answer.card_id in asks.answers:
        raise InvalidAnswer("This card was answered already.")
    problem = answer_problem(card, answer)
    if problem is not None:
        raise InvalidAnswer(f"The answer does not fit the card: {problem}.")
    return asks.with_answer(answer), answer_lines(card, answer)


@dataclass(frozen=True)
class RunSetup:
    """What a run takes from its request besides the text. Held by the run's
    task only, and only until the run's end is recorded; the login never goes
    further (spec §6.5)."""

    page: PageContext
    locale: Locale
    note: str
    login: Login = field(repr=False)
    #: The user's answer to a card, as the model reads it; empty without one.
    answer: str = ""
    #: The conversation's cards and answers, this message's included.
    asks: AskHistory = field(default_factory=AskHistory)
    #: The first result of each write call in this conversation, by call key
    #: (assistant.tools.toolset.earlier_writes).
    earlier_writes: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    #: What the conversation created and ran (assistant.workflows.runs).
    runs: ConversationRuns = field(default_factory=ConversationRuns)
    #: What the user typed in the conversation, this message included
    #: (assistant.asks.typed_texts); None when not read from one.
    typed: tuple[str, ...] | None = None
    #: The skills the conversation's answers loaded
    #: (assistant.tools.skills.loaded_skills); None when not read from one.
    skills: frozenset[str] | None = None
    #: The files attached to the conversation (``Repository.list_documents``).
    documents: Sequence[Mapping[str, Any]] = ()

    @classmethod
    def default(cls) -> "RunSetup":
        return cls(NO_PAGE, "en", render_note(NO_PAGE, None, "en"), StaticLogin(None))


async def _emit_nothing(event: RunEvent) -> None:
    """A finished run's deps emit here: the run's emitter is not kept."""


def _stored_context(raw: dict[str, Any] | None) -> PageContext | None:
    """The previous message's context; one stored by an older shape is ignored."""
    if raw is None:
        return None
    try:
        return parse_context(raw)
    except ValidationError:
        return None


class ProviderFailed(Exception):  # noqa: N818
    """The provider of the run's last target failed; carries what to report."""

    def __init__(self, failure: ProviderFailure, target: Target) -> None:
        super().__init__(failure.kind)
        self.failure = failure
        self.target = target


#: Pause before the control listener resubscribes after its subscription broke.
CONTROL_RESUBSCRIBE_DELAY = 1.0

#: Attempts to record the sweeper's final event when a live owner keeps taking
#: the sequence number the sweeper just read.
SWEEP_EMIT_ATTEMPTS = 3


class _Emitter:
    """Assigns sequence numbers and writes each event to the database and the bus.

    Pydantic AI runs tool functions on their own task, so a tool's ``emit_data``
    and the consumer loop's translated events arrive concurrently. The lock
    makes "take the next seq, insert, publish" one step, so sequence numbers
    reach the database and the bus in order and a subscriber never drops an
    event because a higher seq overtook it.
    """

    def __init__(
        self, repo: Repository, bus: EventBus, run_id: UUID, first_seq: int = 1
    ) -> None:
        self._repo = repo
        self._bus = bus
        self._run_id = run_id
        self._seq = first_seq - 1
        self._lock = asyncio.Lock()
        self.events: list[RunEvent] = []

    async def __call__(self, event: RunEvent) -> None:
        # The sequence number and the in-memory list advance only once the row is
        # stored: an insert that is cancelled or fails neither folds an unstored
        # event into the message nor leaves a gap in the numbering.
        async with self._lock:
            seq = self._seq + 1
            try:
                await self._repo.append_event(self._run_id, seq, event)
            except asyncpg.UniqueViolationError:
                # Another writer (the sweeper) holds this number. Skip it so the
                # next event does not collide again.
                self._seq = seq
                raise
            self._seq = seq
            self.events.append(event)
            await self._bus.publish(
                events_channel(self._run_id),
                {
                    "seq": seq,
                    "event": EVENT_ADAPTER.dump_python(event, mode="json"),
                },
            )


def _assistant_text(events: list[RunEvent]) -> str:
    """The answer text recorded so far, folded from the run's events."""
    return "".join(
        str(part["text"])
        for part in fold_parts(events)
        if part.get("type") == "text" and not part.get("replaced")
    )


@dataclass(frozen=True)
class Charge:
    """What an answer of GOAT AI was charged (``assistant.credits``)."""

    ai_credits: float
    steps: int


def usage_event(
    target: Target,
    usage: RunUsage,
    *,
    hosted_in: str | None = None,
    charge: Charge | None = None,
) -> UsageReported:
    return UsageReported(
        provider=target.provider,
        model=target.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        goat_ai=not target.own,
        hosted_in=hosted_in,
        ai_credits=charge.ai_credits if charge is not None else None,
        steps=charge.steps if charge is not None else None,
    )


#: How a turn that did not succeed ends in the model history. Without it the
#: next answer read the user's last request as still open and carried it out
#: before the new one, also after the user had stopped it.
ENDED_NOTES: dict[str, str] = {
    "cancelled": (
        "(The user stopped this answer before it was finished. What it did above "
        "stays done. Do not continue this request unless the user asks for it again.)"
    ),
    "interrupted": (
        "(This answer was interrupted before it was finished. What it did above "
        "stays done. Do not continue this request unless the user asks for it again.)"
    ),
    "failed": (
        "(This answer failed before it was finished. What it did above stays done. "
        "Do not continue this request unless the user asks for it again.)"
    ),
}


#: The result a write gets in the history when the answer ended while it ran:
#: the change may exist (the request reached the service) although its result
#: never came back.
UNFINISHED_WRITE: dict[str, str] = {
    "status": "unfinished",
    "note": (
        "The answer ended before this call's result came back, so it may have "
        "been carried out. Check before doing it again."
    ),
}


def _is_write(tool_name: str) -> bool:
    spec = BY_WIRE_NAME.get(tool_name)
    return spec is not None and spec.risk == "write"


def _kept_call(tool_name: str) -> bool:
    """A call the next answer has to know about: a result the user was shown
    (a card, a created workflow), or a write, whose change exists whether the
    answer finished or not."""
    return tool_name in SHOWN_TOOLS or _is_write(tool_name)


def _partial_history(
    text: str, events: list[RunEvent], status: str = "cancelled"
) -> list[dict[str, Any]]:
    """Model history for a turn that did not succeed: the user's prompt, the
    finished calls the next turn must know about (``_kept_call``), a write it
    ended in the middle of (``UNFINISHED_WRITE``), whatever
    answer text was streamed, and how the turn ended (``ENDED_NOTES``), so the
    next turn still sees the exchange: an answer to the card, a layer or
    workflow not to create twice, a request not to take up again."""
    messages: list[ModelRequest | ModelResponse] = [
        ModelRequest(parts=[UserPromptPart(content=text)])
    ]
    kept = {
        event.tool_call_id: event
        for event in events
        if isinstance(event, ToolCalled) and _kept_call(event.tool_name)
    }

    def pair(call: ToolCalled, output: Any) -> None:
        messages.append(
            ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name=call.tool_name,
                        args=call.args,
                        tool_call_id=call.tool_call_id,
                    )
                ]
            )
        )
        messages.append(
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name=call.tool_name,
                        content=output,
                        tool_call_id=call.tool_call_id,
                    )
                ]
            )
        )

    ended: set[str] = set()
    for event in events:
        if isinstance(event, ToolReturned | ToolFailed):
            ended.add(event.tool_call_id)
        if isinstance(event, ToolReturned) and event.tool_call_id in kept:
            pair(kept[event.tool_call_id], event.output)
    # A write the answer ended in the middle of; a failed one changed nothing.
    for call_id, call in kept.items():
        if call_id not in ended and _is_write(call.tool_name):
            pair(call, UNFINISHED_WRITE)
    answer = _assistant_text(events)
    note = ENDED_NOTES.get(status)
    ending = "\n\n".join(part for part in (answer, note) if part)
    if ending:
        messages.append(ModelResponse(parts=[TextPart(content=ending)]))
    history: list[dict[str, Any]] = to_jsonable_python(messages)
    return history


class RunManager:
    def __init__(
        self,
        repo: Repository,
        bus: EventBus,
        settings: AssistantSettings,
        owner: str,
        agent_factory: AgentFactory = build_agent,
        resolver: ModelResolver | None = None,
        opener: ModelOpener | None = None,
        tool_services: ServiceClients | None = None,
    ) -> None:
        self.repo = repo
        self.bus = bus
        self.settings = settings
        self.owner = owner
        self.agent_factory = agent_factory
        self.resolver = resolver or ModelResolver(
            OrgSettingsRepository(repo.db), settings
        )
        #: The organization's AI credits: checked before GOAT AI answers,
        #: charged after.
        self.credits = AiCredits(repo.db)
        self.policy = EndpointPolicy.from_settings(settings)
        #: Builds the models of a target; tests replace it to avoid any network.
        self.opener: ModelOpener = opener or self._open_models
        #: The clients tools call; None runs offer no GOAT tools (the run
        #: machinery's own tests). The app always passes them.
        self.tool_services = tool_services
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        #: The pictures of the map a run waits for, by run and request.
        self._snapshots: dict[tuple[UUID, str], asyncio.Future[bytes | None]] = {}
        #: Runs whose agent part is over and whose end is being recorded. Cancelling
        #: them again would abort the bookkeeping, so cancel requests skip them.
        self._ending: set[UUID] = set()
        #: Runs whose lease was lost (ended elsewhere) and that are cancelled
        #: here for it: like a shutdown, not the user's Stop, so a workflow
        #: run they started goes on (``ToolEnv.stopping``).
        self._lost: set[UUID] = set()
        self._background: list[asyncio.Task[None]] = []
        self._stopping = False

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        listening = asyncio.Event()
        listener = asyncio.create_task(self._listen_control(listening))
        ready = asyncio.create_task(listening.wait())
        self._background.append(listener)
        # A listener that dies before it subscribes must not leave start() hanging.
        await asyncio.wait({listener, ready}, return_when=asyncio.FIRST_COMPLETED)
        if listener.done():
            ready.cancel()
            listener.result()
        self._background.append(asyncio.create_task(self._sweep_forever()))

    async def stop(self) -> None:
        self._stopping = True
        for task in self._background:
            task.cancel()
        tasks = list(self._tasks.values())
        for run_id in list(self._tasks):
            self._cancel_local(run_id)
        pending = [*self._background, *tasks]
        if pending:
            # asyncio.wait, not gather: when stop() itself is cancelled, gather
            # would cancel the run tasks again and abort their bookkeeping.
            done, _ = await asyncio.wait(pending)
            for task in done:
                if not task.cancelled():
                    task.exception()  # mark retrieved; failures were logged by the task

    # -- runs ----------------------------------------------------------------

    async def start_run(
        self,
        conversation_id: UUID,
        user_id: UUID,
        text: str,
        context: PageContext | None,
        *,
        locale: Locale = "en",
        login: Login | None = None,
        resolution: Resolution | None = None,
        target: UUID | None = None,
        answer: CardAnswer | None = None,
        documents: Sequence[UUID] = (),
    ) -> tuple[UUID, UUID]:
        """``resolution``: the user's model, when the caller resolved it and
        checked it against the AI credits already (the run route does both,
        before it prepares the login). ``target``: the
        project the conversation must be in once the run is recorded, bound then
        if it is unbound (``Repository.begin_run``; raises
        ``ConversationBoundElsewhere``). ``answer``: the user's answer to a card
        of this conversation; checked against the card before anything is
        stored (raises ``InvalidAnswer``). ``documents``: files of this
        conversation attached with this message (``assistant.documents``);
        raises ``UnknownDocument`` for one the conversation does not hold."""
        if self._stopping:
            raise ShuttingDown()
        page = context or NO_PAGE
        # Refused before anything is stored, like an unavailable model below.
        if page.surface in self.settings.disabled_surfaces:
            raise SurfaceDisabled(page.surface)
        # Resolved before anything is stored: a refused run (AI disabled, no
        # connection, no AI credits left) leaves no trace in the conversation.
        # Raises AssistantUnavailable and AiCreditsUsedUp.
        if resolution is None:
            resolution = await self.credits.check(await self.resolver.resolve(user_id))
        previous = _stored_context(await self.repo.last_user_context(conversation_id))
        # The conversation's cards and answers: an answer is checked against its
        # card before anything is stored, and tools read them for the user's
        # consent (assistant.asks.user_chose).
        stored = await self.repo.list_messages(conversation_id, exclude_message_id=None)
        asks = AskHistory.from_stored(stored)
        conversation_documents = await self.repo.list_documents(conversation_id)
        by_id = {d["id"]: d for d in conversation_documents}
        unknown = [str(d) for d in documents if d not in by_id]
        if unknown:
            raise UnknownDocument(", ".join(unknown))
        attached = [by_id[d] for d in dict.fromkeys(documents)]
        answer_text = ""
        if answer is not None:
            asks, answer_text = _answered(asks, answer)
        else:
            asks = asks.with_typed_message()
        setup = RunSetup(
            page=page,
            locale=locale,
            note=render_note(
                page,
                previous,
                locale,
                text,
                conversation_documents,
                [d["name"] for d in attached],
            ),
            login=login or StaticLogin(None),
            answer=answer_text,
            asks=asks,
            earlier_writes=earlier_writes(stored),
            runs=ConversationRuns.from_stored(stored),
            typed=typed_texts(stored, text, answer),
            skills=frozenset(loaded_skills(stored)),
            documents=conversation_documents,
        )
        user_parts: list[dict[str, Any]] = [{"type": "user_text", "text": text}]
        if attached:
            # The dock shows them as chips under the message (assistant.events).
            user_parts.append(
                {
                    "type": "documents",
                    "documents": [
                        {
                            "id": str(d["id"]),
                            "name": d["name"],
                            "pages": d["page_count"],
                            "media_type": d["media_type"],
                        }
                        for d in attached
                    ],
                }
            )
        # A home page with @ mentioned sources still has context worth showing.
        if page.surface != "none" or page.sources:
            user_parts.append({"type": "context", "context": dump_context(page)})
        if answer is not None:
            user_parts.append(
                {"type": "answer", "answer": answer.model_dump(mode="json")}
            )
        run_id, message_id = await self.repo.begin_run(
            conversation_id,
            user_id,
            user_parts,
            resolution.main.provider,
            resolution.main.model,
            self.settings.user_max_concurrent_runs,
            target=target,
        )
        if self._stopping:  # stop() began while the run was being recorded
            await self._end_unstarted(run_id, text)
            raise ShuttingDown()
        started = asyncio.Event()
        task = asyncio.create_task(
            self._execute(
                run_id,
                conversation_id,
                message_id,
                user_id,
                text,
                resolution,
                started,
                setup=setup,
            )
        )
        self._tasks[run_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(run_id, None))
        # A task cancelled before its first step never runs its handlers, which
        # would leave the run queued; once started, a cancel always reaches them.
        # Waiting on the task as well keeps start_run from hanging in that case.
        waiter = asyncio.create_task(started.wait())
        try:
            await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if not started.is_set():
            await self._end_unstarted(run_id, text)
            raise ShuttingDown()
        return run_id, message_id

    async def _end_unstarted(self, run_id: UUID, text: str) -> None:
        """End a run that was recorded but never began executing. Its question
        stays in the model history, as for a cancelled run."""
        ended = RunEnded(status="interrupted")
        if await self.repo.finish_run(
            run_id,
            "interrupted",
            None,
            fold_parts([ended]),
            _partial_history(text, [], "interrupted"),
        ):
            await _Emitter(self.repo, self.bus, run_id)(ended)

    def _cancel_local(self, run_id: UUID) -> bool:
        """Cancel a run owned by this replica. False when it is not local."""
        task = self._tasks.get(run_id)
        if task is None:
            return False
        if run_id not in self._ending:
            task.cancel()
        return True

    async def cancel(self, run_id: UUID) -> None:
        if self._cancel_local(run_id):
            return
        await self.bus.publish(
            CONTROL_CHANNEL, {"action": "cancel", "run_id": str(run_id)}
        )

    async def _request_snapshot(
        self, run_id: UUID, emit: Any, project_id: Any = None
    ) -> bytes | None:
        """Asks the open map page for a picture of its map (a data part the
        dock answers, ``deliver_snapshot``) and waits for it; None when no page
        answers in time or the page has no map drawn."""
        request_id = uuid4().hex
        waiting: asyncio.Future[bytes | None] = (
            asyncio.get_running_loop().create_future()
        )
        self._snapshots[(run_id, request_id)] = waiting
        try:
            await emit(
                SNAPSHOT_PART,
                {
                    "request_id": request_id,
                    "run_id": str(run_id),
                    # Only the map page of the run's project answers.
                    "project_id": None if project_id is None else str(project_id),
                },
                part_id=f"{SNAPSHOT_PART}:{request_id}",
            )
            return await asyncio.wait_for(waiting, SNAPSHOT_WAIT_SECONDS)
        except TimeoutError:
            return None
        finally:
            self._snapshots.pop((run_id, request_id), None)

    def _deliver_local(
        self, run_id: UUID, request_id: str, image: bytes | None
    ) -> bool:
        waiting = self._snapshots.get((run_id, request_id))
        if waiting is None:
            return False
        if waiting.done():
            return True
        if image is not None:
            waiting.set_result(image)
        else:
            # Each open tab of the user answers: one without the map drawn must
            # not win over one with it, so "no picture" waits a moment.
            asyncio.get_running_loop().call_later(
                UNAVAILABLE_GRACE_SECONDS,
                lambda: None if waiting.done() else waiting.set_result(None),
            )
        return True

    async def deliver_snapshot(
        self, run_id: UUID, request_id: str, image: bytes | None
    ) -> None:
        """Hands the page's picture to the run waiting for it, here or on the
        replica that runs it (``CONTROL_CHANNEL``); None: the page has no map
        drawn. Nothing waits for a request no run made, and it is dropped."""
        if self._deliver_local(run_id, request_id, image):
            return
        await self.bus.publish(
            CONTROL_CHANNEL,
            {
                "action": "snapshot",
                "run_id": str(run_id),
                "request_id": request_id,
                "image": None if image is None else base64.b64encode(image).decode(),
            },
        )

    async def wait(self, run_id: UUID) -> None:
        task = self._tasks.get(run_id)
        if task is not None:
            # asyncio.wait never raises the task's outcome, and a cancellation of
            # the caller still propagates.
            await asyncio.wait({task})

    async def _execute(
        self,
        run_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        user_id: UUID,
        text: str,
        resolution: Resolution,
        started: asyncio.Event | None = None,
        *,
        setup: RunSetup | None = None,
    ) -> None:
        if started is not None:
            started.set()
        setup = setup or RunSetup.default()
        emit = _Emitter(self.repo, self.bus, run_id)
        part_ids = PartIds(str(message_id))
        status: RunStatus = "succeeded"
        error: str | None = None
        code: RunErrorCode | None = None
        model_messages: list[dict[str, Any]] = []
        #: The target of the latest attempt, whose usage is recorded, and the
        #: one that completed the answer.
        attempted = resolution.main
        served: Target | None = None
        run_usage = RunUsage()
        #: The answer's OCR of attached files, all attempts': a scan read is
        #: stored with its file, so a later attempt does not read it again.
        ocr_usage = RunUsage()
        heartbeat: asyncio.Task[None] | None = None
        deadline: asyncio.Timeout | None = None
        deps: RunDeps | None = None
        try:
            if not await self.repo.mark_running(
                run_id, self.owner, self._lease_until()
            ):
                # The sweeper already ended this stale queued run and stored its
                # history: nothing to do.
                logger.info("Run %s is no longer queued; not starting it", run_id)
                return
            heartbeat = asyncio.create_task(self._heartbeat(run_id))
            await emit(RunStarted(message_id=str(message_id), run_id=str(run_id)))
            history = ModelMessagesTypeAdapter.validate_python(
                await self.repo.history(conversation_id)
            )
            deps = RunDeps(
                message_id=str(message_id),
                emit=emit,
                part_ids=part_ids,
                prompt_note=setup.note,
                prompt_answer=setup.answer,
                prompt_text=text,
                prompt_locale=setup.locale,
                budget=self._budget(),
            )
            # A write repeated in this answer returns its first result, as in
            # the answer that made it (assistant.tools.toolset).
            deps.earlier_results.update(setup.earlier_writes)
            clock = AnswerClock(self.settings.run_wait_max_seconds)
            if self.tool_services is not None:
                emit_part = deps.emit_data
                page_project = getattr(setup.page, "project_id", None)
                deps.env = ToolEnv(
                    services=self.tool_services,
                    login=setup.login,
                    user_id=user_id,
                    page=setup.page,
                    locale=setup.locale,
                    run_id=run_id,
                    conversation_id=conversation_id,
                    documents=setup.documents,
                    emit_data=deps.emit_data,
                    repo=self.repo,
                    extra_secrets=client_secrets(self.settings),
                    asks=setup.asks,
                    typed=setup.typed,
                    skills=None if setup.skills is None else set(setup.skills),
                    clock=clock,
                    runs=setup.runs,
                    stopping=lambda: self._stopping or run_id in self._lost,
                    request_snapshot=lambda: self._request_snapshot(
                        run_id, emit_part, page_project
                    ),
                )
            targets = [resolution.main]
            if resolution.fallback is not None:
                targets.append(resolution.fallback)
            async with asyncio.timeout(self.settings.run_max_seconds) as deadline:
                clock.timeout = deadline
                for index, target in enumerate(targets):
                    attempted = target
                    # Usage is per attempt: only the last attempt's is recorded,
                    # one row per run and purpose (spec §11).
                    run_usage = RunUsage()
                    emitted = len(emit.events)
                    try:
                        model_messages = await self._run_agent(
                            target,
                            text,
                            history,
                            deps,
                            part_ids,
                            emit,
                            run_usage,
                            ocr_usage,
                        )
                    except Exception as exc:
                        # Not kept in a local: the token values must not outlive
                        # the login (dropped below).
                        failure = classify_failure(
                            exc,
                            self._secrets(target, setup.login),
                            vertex=target.provider == "vertex",
                        )
                        if failure is None:
                            raise
                        await self._note_failure(
                            run_id,
                            resolution.organization_id,
                            target,
                            failure,
                            self._secrets(target, setup.login),
                        )
                        if len(emit.events) == emitted and index + 1 < len(targets):
                            # Nothing of this attempt reached anyone yet and the
                            # admin enabled the fallback: switch, and say so.
                            fallback = targets[index + 1]
                            await self.repo.set_run_model(
                                run_id, fallback.provider, fallback.model
                            )
                            await deps.emit_data(
                                "caveat", {"kind": "fallback", "text": FALLBACK_CAVEAT}
                            )
                            continue
                        raise ProviderFailed(failure, target) from exc
                    served = target
                    break
        except asyncio.CancelledError:
            # A run whose lease was lost was ended elsewhere as interrupted;
            # like a shutdown, that is not the user's stop.
            status = (
                "interrupted" if self._stopping or run_id in self._lost else "cancelled"
            )
            # The cancellation is handled here; clear it so the bookkeeping below
            # (and any timeout machinery) does not see a pending cancel request.
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()
        except TimeoutError as exc:
            if deadline is not None and deadline.expired():
                status, error, code = (
                    "failed",
                    "The run took longer than allowed.",
                    "run_timeout",
                )
            else:
                # Not the run's deadline: raised inside an attempt, possibly by
                # the provider's SDK, so logged with the credentials masked.
                logger.error(
                    "Run %s failed with a timeout\n%s",
                    run_id,
                    log_text(exc, self._secrets(attempted, setup.login)),
                )
                status, error, code = (
                    "failed",
                    "The assistant failed unexpectedly.",
                    "internal_error",
                )
        except UsageLimitExceeded as exc:
            status, error, code = (
                "failed",
                f"The run hit a limit: {exc}",
                "run_limit",
            )
        except ProviderFailed as exc:
            # Logged by _note_failure; members get a neutral sentence (spec §4.6).
            status, error, code = (
                "failed",
                user_message(exc.failure, own=exc.target.own),
                failure_code(exc.failure, own=exc.target.own),
            )
        except Exception as exc:
            # Anything else may still come from the provider's SDK: its text and
            # traceback are logged with the credentials masked.
            logger.error(
                "Run %s failed\n%s",
                run_id,
                log_text(exc, self._secrets(attempted, setup.login)),
            )
            status, error, code = (
                "failed",
                "The assistant failed unexpectedly.",
                "internal_error",
            )
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
            self._lost.discard(run_id)
            # The agent part is over on every path. The login, and the refresh
            # token in it, lives for the run only (spec §6.5): this task drops
            # its references here, before the bookkeeping and the title. The
            # deps themselves can outlive the task: Pydantic AI keeps the run
            # context in a context variable, and a callback scheduled during
            # the run (asyncpg's statement-cache timers) holds a copy of that
            # context. So the tool environment is detached from them, too.
            if deps is not None:
                deps.env = None
                # And the emitter, which holds every event of the run.
                deps.emit = _emit_nothing
            deps = None
            setup = None
        # Outside the task's cancellation scope: the bookkeeping must complete.
        # It can still fail legitimately (the conversation was deleted while the
        # run was ending, so the rows are gone); that is logged, never raised.
        won = False
        self._ending.add(run_id)
        try:
            active = await self._still_active(run_id)
            # Before the usage report, which carries what was charged. The
            # target tried last is the one that answered when the run succeeded.
            # A run ended elsewhere meanwhile (swept, taken over) is stored as
            # interrupted, and an interrupted answer is free.
            charge = (
                await self._charge(
                    run_id,
                    conversation_id,
                    user_id,
                    resolution.organization_id,
                    attempted,
                    status,
                    code,
                    run_usage,
                    emit.events,
                )
                if active
                else None
            )
            await self._record_usage(
                run_id,
                user_id,
                resolution.organization_id,
                attempted,
                run_usage,
                emit,
                charge,
                active=active,
            )
            await self._record_ocr_usage(
                run_id, user_id, resolution.organization_id, attempted, ocr_usage
            )
            if status != "succeeded":
                model_messages = _partial_history(text, emit.events, status)
            ended = RunEnded(status=status, error=error, code=code)
            won = await self.repo.finish_run(
                run_id, status, error, fold_parts([*emit.events, ended]), model_messages
            )
            if won:
                await emit(ended)
            else:
                logger.info("Run %s was already ended by another party", run_id)
        except Exception:
            logger.exception("Run %s: recording the end of the run failed", run_id)
        finally:
            self._ending.discard(run_id)
        # Only the replica that recorded the end names the conversation: a run
        # that was swept or ended elsewhere meanwhile is not this task's to finish.
        if won and status == "succeeded" and served is not None:
            await self._write_title(
                run_id, conversation_id, user_id, resolution, served, text
            )

    def _budget(self) -> RunBudget:
        """The run's limits: the budget that ends an answer early and the hard
        limits, which count tokens the same way (assistant.budget)."""
        return RunBudget(
            max_tokens=self.settings.run_max_tokens,
            max_tool_calls=self.settings.run_max_tool_calls,
        )

    def _secrets(self, target: Target, login: Login) -> list[str]:
        """Everything to mask in what a run attempt logs or stores: the
        provider's credentials, the user's tokens and the Keycloak client
        secrets."""
        return [
            *secrets_of(target),
            *login.secrets(),
            *client_secrets(self.settings),
        ]

    def _open_models(self, target: Target) -> OpenModels:
        return open_models(target, self.policy)

    @asynccontextmanager
    async def _models(self, target: Target) -> AsyncIterator[OpenModels]:
        """The models of ``target``, closed afterwards. Opened on the event-loop
        thread, as ``open_models`` requires."""
        models = self.opener(target)
        try:
            yield models
        finally:
            await models.aclose()

    async def _run_agent(
        self,
        target: Target,
        text: str,
        history: list[ModelMessage],
        deps: RunDeps,
        part_ids: PartIds,
        emit: _Emitter,
        usage: RunUsage,
        ocr_usage: RunUsage,
    ) -> list[dict[str, Any]]:
        """One attempt on one target. ``usage`` is the caller's, so tokens of an
        attempt that is cancelled or fails are still counted; so are those of
        reading attached files' scans with this attempt's model (``ocr_usage``)."""
        async with self._models(target) as models:
            if deps.env is not None:
                deps.env.read_scans = self._scan_reader(models.main, target, ocr_usage)
                deps.env.look_at = self._looker(models.main, ocr_usage)
            agent = self.agent_factory(models.main)
            translator = EventTranslator(part_ids, deps.response_texts)
            limits = self._budget().usage_limits()

            async def on_event(event: AgentStreamEvent) -> None:
                for translated in translator.translate(event):
                    await emit(translated)

            turn = await run_turn(
                agent,
                with_note(deps.prompt_note, text, deps.prompt_answer),
                deps=deps,
                on_event=on_event,
                message_history=history,
                usage_limits=limits,
                usage=usage,
            )
            model_messages: list[dict[str, Any]] = to_jsonable_python(turn.messages)
            return model_messages

    async def _note_failure(
        self,
        run_id: UUID,
        organization_id: UUID,
        target: Target,
        failure: ProviderFailure,
        secrets: list[str],
    ) -> None:
        # An error body may echo the key back; neither the log nor the admin page shows it.
        message = redact(admin_message(failure), secrets)
        logger.warning(
            "Run %s: %s model %s failed: %s",
            run_id,
            target.provider,
            target.model,
            message,
        )
        if failure.kind == "rejected" and target.connection_id is not None:
            # The admin page shows this as a banner (spec §4.6).
            try:
                await self.resolver.org_repo.mark_connection_failed(
                    organization_id, target.connection_id, message
                )
            except Exception:
                logger.exception(
                    "Run %s: marking connection %s failed",
                    run_id,
                    target.connection_id,
                )

    async def _write_title(
        self,
        run_id: UUID,
        conversation_id: UUID,
        user_id: UUID,
        resolution: Resolution,
        target: Target,
        text: str,
    ) -> None:
        """Name a new conversation with the model of the connection that
        answered (spec §4.5). Best effort: a failure is logged and the
        conversation stays untitled. What the model consumed is recorded even
        when the title fails after the model answered."""
        try:
            conversation = await self.repo.get_conversation(conversation_id, user_id)
        except Exception:
            logger.exception("Run %s: reading the conversation failed", run_id)
            return
        if conversation is None or conversation["title"]:
            return
        usage = RunUsage()
        title: str | None = None
        try:
            async with self._models(target) as models:
                title, _ = await asyncio.wait_for(
                    generate_title(models.main, text, usage=usage),
                    TITLE_TIMEOUT_SECONDS,
                )
        except TimeoutError as exc:
            # A slow title is expected now and then and costs nothing.
            logger.warning(
                "Run %s: writing the conversation title timed out: %s",
                run_id,
                log_text(exc, secrets_of(target)),
            )
        except Exception as exc:
            logger.error(
                "Run %s: writing the conversation title failed\n%s",
                run_id,
                log_text(exc, secrets_of(target)),
            )
        try:
            if usage.input_tokens or usage.output_tokens:
                await self.repo.insert_usage(
                    run_id,
                    user_id,
                    resolution.organization_id,
                    target.provider,
                    target.model,
                    "background",
                    usage_event(target, usage),
                    connection_id=target.connection_id,
                )
            if title:
                await self.repo.set_title_if_empty(conversation_id, title)
        except Exception:
            logger.exception("Run %s: storing the conversation title failed", run_id)

    @staticmethod
    def _looker(model: Model, usage: RunUsage) -> Callable[[bytes, str], Any]:
        """Looks at an image with the answer's model (``assistant.documents.ocr.look``),
        adding the tokens to ``usage``, recorded with the answer's OCR."""

        async def look_at(image: bytes, instructions: str) -> str:
            own = RunUsage()
            try:
                return await asyncio.wait_for(
                    look(model, image, instructions, usage=own), OCR_TIMEOUT_SECONDS
                )
            finally:
                usage.incr(own)

        return look_at

    @staticmethod
    def _scan_reader(model: Model, target: Target, usage: RunUsage) -> ReadScans:
        """Reads scans of a conversation's files (``document.read``) with the
        answer's model (``assistant.documents.ocr``), a few at a time, adding
        the tokens to ``usage``: the answer's OCR, recorded with it under
        purpose ``ocr``. A scan that fails or times out is left out."""

        async def read(scans: list[tuple[int, bytes]]) -> dict[int, str]:
            texts: dict[int, str] = {}
            limit = asyncio.Semaphore(OCR_CONCURRENCY)

            async def one(key: int, png: bytes) -> None:
                # A usage of its own: each scan is a run of one request, which
                # a usage shared by all would exceed from the second on.
                own = RunUsage()
                async with limit:
                    try:
                        texts[key] = await asyncio.wait_for(
                            transcribe(model, png, usage=own), OCR_TIMEOUT_SECONDS
                        )
                    except Exception as exc:
                        logger.warning(
                            "Reading scan %s of an attached file failed: %s",
                            key,
                            log_text(exc, secrets_of(target)),
                        )
                    finally:
                        usage.incr(own)

            await asyncio.gather(*(one(key, png) for key, png in scans))
            return texts

        return read

    async def _still_active(self, run_id: UUID) -> bool:
        """Whether the run is still this task's to end: queued or running, not
        ended elsewhere. A failed read counts as ended: nothing is charged or
        published for the run then."""
        try:
            current = await self.repo.get_run(run_id)
        except Exception:
            logger.exception("Run %s: reading its state failed", run_id)
            return False
        return current is not None and current["status"] in ACTIVE

    async def _charge(
        self,
        run_id: UUID,
        conversation_id: UUID,
        user_id: UUID,
        organization_id: UUID,
        target: Target,
        status: RunStatus,
        code: RunErrorCode | None,
        run_usage: RunUsage,
        events: list[RunEvent],
    ) -> Charge | None:
        """Charge a GOAT AI answer to the organization's AI credits when the
        way it ended counts (``assistant.credits.charged``). Core prices it by
        its steps and books a run once. A failure is logged (once while it
        lasts, ``AiCredits.book``), never raised: the answer stands uncharged."""
        steps = answer_steps(events)
        if target.own or not charged(status, code, steps):
            return None
        ai_credits = await self.credits.book(
            organization_id,
            user_id,
            run_id,
            steps,
            {
                "conversation_id": str(conversation_id),
                "model": target.model,
                "provider": target.provider,
                "input_tokens": run_usage.input_tokens,
                "output_tokens": run_usage.output_tokens,
                "cache_read_tokens": run_usage.cache_read_tokens,
            },
        )
        if ai_credits is None:
            return None
        return Charge(ai_credits=ai_credits, steps=steps)

    async def _record_usage(
        self,
        run_id: UUID,
        user_id: UUID,
        organization_id: UUID,
        target: Target,
        run_usage: RunUsage,
        emit: _Emitter,
        charge: Charge | None = None,
        *,
        active: bool,
    ) -> None:
        """Store the tokens the run consumed, whatever its outcome: a cancelled or
        failed run has still been billed by the provider. One row per run and
        purpose, under the target that answered or was tried last; failures here
        never keep the run from ending. The report also carries what a GOAT AI
        answer was charged and where its model is hosted, which the answer
        keeps. It is published only while the run is ``active``: a run ended
        elsewhere has its final event stored, and nothing may follow it."""
        if not (run_usage.input_tokens or run_usage.output_tokens or charge):
            return
        hosted_in = None if target.own else (self.settings.default_hosted_in or None)
        reported = usage_event(target, run_usage, hosted_in=hosted_in, charge=charge)
        try:
            await self.repo.insert_usage(
                run_id,
                user_id,
                organization_id,
                target.provider,
                target.model,
                "main",
                reported,
                connection_id=target.connection_id,
            )
        except Exception:
            logger.exception("Run %s: recording its usage failed", run_id)
        if not active:
            return
        try:
            await emit(reported)
        except Exception:
            logger.exception("Run %s: publishing its usage failed", run_id)

    async def _record_ocr_usage(
        self,
        run_id: UUID,
        user_id: UUID,
        organization_id: UUID,
        target: Target,
        usage: RunUsage,
    ) -> None:
        """The answer's OCR of attached files, a row of its own (purpose
        ``ocr``) beside ``main``: the answer's charge counts its steps, a read
        of scanned pages among them, and the tokens show what OCR consumed."""
        if not (usage.input_tokens or usage.output_tokens):
            return
        try:
            await self.repo.insert_usage(
                run_id,
                user_id,
                organization_id,
                target.provider,
                target.model,
                "ocr",
                usage_event(target, usage),
                connection_id=target.connection_id,
            )
        except Exception:
            logger.exception("Run %s: recording its OCR usage failed", run_id)

    # -- leases --------------------------------------------------------------

    def _lease_until(self) -> datetime:
        return datetime.now(timezone.utc) + timedelta(
            seconds=self.settings.lease_seconds
        )

    async def _heartbeat(self, run_id: UUID) -> None:
        while True:
            await asyncio.sleep(self.settings.lease_heartbeat_seconds)
            try:
                renewed = await self.repo.renew_lease(
                    run_id, self.owner, self._lease_until()
                )
            except Exception:
                # One failed renewal must not stop the next; the lease has slack.
                logger.exception("Run %s: lease renewal failed", run_id)
                continue
            if not renewed:
                # The run was ended elsewhere (swept): stop working on it. The
                # cancel takes the normal path, where finish_run loses the
                # compare-and-set and nothing more is recorded.
                logger.warning("Run %s lost its lease; cancelling it here", run_id)
                self._lost.add(run_id)
                self._cancel_local(run_id)
                return

    async def sweep_once(self) -> int:
        """End runs whose lease lapsed (or that never left the queue) as
        ``interrupted``, and delete MCP audit rows past their retention
        (``mcp_audit_retention_days``) and attached files unused for 30 days
        (``assistant.documents.attach.RETENTION``). Returns the number of runs
        this call actually ended."""
        ended_count = 0
        for run in await self.repo.expired_runs(datetime.now(timezone.utc)):
            run_id: UUID = run["id"]
            try:
                stored = [event for _, event in await self.repo.list_events(run_id)]
                ended = RunEnded(status="interrupted")
                # The interrupted turn stays in the model history, as for a
                # cancelled run: the question and whatever answer was streamed.
                prompt = await self.repo.prompt_of(run["assistant_message_id"])
                history = (
                    _partial_history(prompt, stored, "interrupted") if prompt else []
                )
                if not await self.repo.finish_run(
                    run_id, "interrupted", None, fold_parts([*stored, ended]), history
                ):
                    logger.info("Run %s was already ended; not sweeping it", run_id)
                    continue
                ended_count += 1
                await self._emit_sweep_end(run_id, ended)
            except Exception:
                logger.exception("Sweeping run %s failed", run_id)
        try:
            # MCP calls belong to no conversation, so nothing else deletes them.
            await self.repo.delete_mcp_tool_calls_before(
                datetime.now(timezone.utc)
                - timedelta(days=self.settings.mcp_audit_retention_days)
            )
        except Exception:
            logger.exception("Deleting expired MCP audit rows failed")
        try:
            # Files attached to a conversation are scratch files: those not read
            # for RETENTION go even while their conversation stays.
            await self.repo.delete_unused_documents(DOCUMENT_RETENTION)
        except Exception:
            logger.exception("Deleting unused attached files failed")
        return ended_count

    async def _emit_sweep_end(self, run_id: UUID, ended: RunEnded) -> None:
        """Record the sweeper's RunEnded. A live owner may insert its own event at
        the sequence number read here; the unique key then rejects one of the two
        and the sweeper reads the next free number again."""
        for _ in range(SWEEP_EMIT_ATTEMPTS):
            emit = _Emitter(
                self.repo, self.bus, run_id, first_seq=await self.repo.next_seq(run_id)
            )
            try:
                await emit(ended)
                return
            except asyncpg.UniqueViolationError:
                continue
        logger.error(
            "Run %s was swept but its RunEnded event could not be recorded", run_id
        )

    async def _sweep_forever(self) -> None:
        while True:
            try:
                await self.sweep_once()
            except Exception:
                logger.exception("Lease sweep failed")
            await asyncio.sleep(self.settings.lease_seconds)

    async def _listen_control(self, ready: asyncio.Event) -> None:
        """Cancel requests from other replicas. Once subscribed, a broken
        subscription is logged and re-established until the manager stops; a
        failure before the first subscription is raised to ``start()``."""
        while not self._stopping:
            try:
                async with self.bus.subscribe(CONTROL_CHANNEL) as messages:
                    ready.set()
                    async for message in messages:
                        self._handle_control(message)
                if not ready.is_set():
                    raise RuntimeError("The control subscription ended at once")
                logger.warning("The control subscription ended; resubscribing")
            except Exception:
                if not ready.is_set():
                    raise
                logger.exception("The control subscription failed; resubscribing")
            await asyncio.sleep(CONTROL_RESUBSCRIBE_DELAY)

    def _handle_control(self, message: dict[str, Any]) -> None:
        action = message.get("action")
        if action not in ("cancel", "snapshot"):
            return
        try:
            run_id = UUID(str(message["run_id"]))
        except (KeyError, ValueError):
            logger.warning("Ignoring malformed control message: %r", message)
            return
        if action == "cancel":
            self._cancel_local(run_id)
            return
        image = message.get("image")
        try:
            data = (
                base64.b64decode(image, validate=True)
                if isinstance(image, str)
                else None
            )
        except (binascii.Error, ValueError):
            logger.warning("Ignoring a malformed map picture for run %s", run_id)
            return
        self._deliver_local(run_id, str(message.get("request_id")), data)
