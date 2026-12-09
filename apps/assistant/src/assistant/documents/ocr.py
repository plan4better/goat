"""The text of a scan, a scanned page or scanned text on a page, read by the
user's model from it as an image: one model call per scan, outside the
conversation, so no image ever goes into a conversation's stored history
(``assistant.message``)."""

import logging

from pydantic_ai import Agent, BinaryContent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModelSettings
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from assistant.agent import instrumentation

logger = logging.getLogger(__name__)

#: Output tokens a transcription may take. Enough for a dense page, and for a
#: reasoning model that thinks before it writes where its reasoning cannot be
#: switched off (about 2,500 tokens for a column of clauses): some providers'
#: default limit runs out before the first word of the text.
OCR_MAX_TOKENS = 16_000

#: Copying text needs no reasoning: off, it is about five times faster and
#: cheaper (DeepSeek through Requesty: 7 s instead of 33 s a page). Through
#: both settings: the general one for the models Pydantic AI knows to reason,
#: OpenAI's field for an OpenAI-compatible endpoint, whose model it does not
#: know (Requesty and OpenRouter take it; the general one alone is dropped).
NO_REASONING = OpenAIChatModelSettings(
    max_tokens=OCR_MAX_TOKENS, thinking=False, openai_reasoning_effort="none"
)
#: For a provider that refuses those for its model (an HTTP 400).
DEFAULTS = ModelSettings(max_tokens=OCR_MAX_TOKENS)

OCR_INSTRUCTIONS = (
    "You read an image the user attached: a scanned page of a document, a "
    "scanned part of one, or a picture such as a photo, a screenshot, a map or a "
    "plan drawing. Write out all of its text in reading order and in its own "
    "language, exactly as printed: headings, numbered clauses, tables as Markdown "
    "tables with all their rows and columns, and on a map or plan drawing its "
    "labels and legend as a list. Mark a part you cannot read as [illegible]. "
    "Do not summarise, translate, correct or add anything to the text. When the "
    "image is not a page of text, begin with two or three plain sentences on what "
    "it shows, then its text. Reply with that only, and with nothing if the "
    "image shows nothing."
)


def _media_type(image: bytes) -> str:
    """A scan rendered from a PDF is PNG, an attached image is stored as JPEG."""
    return "image/jpeg" if image.startswith(b"\xff\xd8\xff") else "image/png"


async def _run(
    model: Model, png: bytes, settings: ModelSettings, usage: RunUsage | None
) -> str:
    agent: Agent[None, str] = Agent(model, instructions=OCR_INSTRUCTIONS)
    agent.instrument = instrumentation()
    result = await agent.run(
        ["Read this image.", BinaryContent(data=png, media_type=_media_type(png))],
        usage_limits=UsageLimits(request_limit=1),
        usage=usage,
        model_settings=settings,
    )
    return result.output.strip()


async def transcribe(model: Model, png: bytes, *, usage: RunUsage | None = None) -> str:
    """``usage``, when given, is filled as the request goes, so a caller reading
    many pages sums what they consumed."""
    try:
        return await _run(model, png, NO_REASONING, usage)
    except ModelHTTPError as exc:
        if exc.status_code != 400:
            raise
        logger.info("Reading a scan with reasoning off was refused, reading it again")
    # A usage of its own: the refused request may count against the limit of one.
    again = RunUsage()
    try:
        return await _run(model, png, DEFAULTS, again)
    finally:
        if usage is not None:
            usage.incr(again)


async def look(
    model: Model,
    image: bytes,
    instructions: str,
    *,
    usage: RunUsage | None = None,
) -> str:
    """What the model sees in ``image`` as ``instructions`` ask, in one call
    outside the conversation (as ``transcribe``: no image in the history), a
    refused setting retried as ``transcribe`` does."""

    async def once(settings: ModelSettings, counted: RunUsage | None) -> str:
        agent: Agent[None, str] = Agent(model, instructions=instructions)
        agent.instrument = instrumentation()
        result = await agent.run(
            [
                "Look at this image.",
                BinaryContent(data=image, media_type=_media_type(image)),
            ],
            usage_limits=UsageLimits(request_limit=1),
            usage=counted,
            model_settings=settings,
        )
        return result.output.strip()

    try:
        return await once(NO_REASONING, usage)
    except ModelHTTPError as exc:
        if exc.status_code != 400:
            raise
    again = RunUsage()
    try:
        return await once(DEFAULTS, again)
    finally:
        if usage is not None:
            usage.incr(again)
