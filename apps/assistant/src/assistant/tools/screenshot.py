"""``map.screenshot``: the map as the user sees it, checked before the answer.

The page draws the map, so only the page can take its picture: the run asks
the open map page for one (a data part the dock answers with a JPEG,
``RunManager.deliver_snapshot``) and waits for it. The answer's model then
looks at the picture in a call of its own (``ocr.look``), and the tool hands
back only what it saw, as text: no image goes into the conversation or is
stored. One per answer: a picture and a look take seconds.
"""

from pydantic import BaseModel, Field
from pydantic_ai.exceptions import ToolFailed

from assistant.context import ProjectMapContext
from assistant.tools.runtime import ToolEnv, ToolSpec

MAP_CHECK = (
    "You check a picture of a map that a GIS assistant composed, before it "
    "answers the user. In at most six short lines, plainly: what the map shows "
    "(the place, what is drawn), whether the layer that answers the question "
    "stands out, and every problem a reader would notice: colours too pale or "
    "hard to tell apart, a layer that hides another, labels that are "
    "unreadable, overlap or show a field's name or a code instead of a value, "
    "an empty map or missing data, a result cut off at the edge or tiny in the "
    "view. Write 'No problems seen.' when there are none. Describe only what "
    "is visible; never guess data values."
)
NO_PICTURE = (
    "The map page sent no picture: its map is not drawn now (Workflows or "
    "Reports are open, or the page is closed). Answer without the check."
)
ONE_PER_ANSWER = "The map was checked in this answer already: use what that check saw."


class ScreenshotInput(BaseModel):
    look_for: str = Field(
        default="",
        max_length=300,
        description="What to check beyond the basics, e.g. whether the classes read in order.",
    )


class Screenshot(BaseModel):
    #: Whether the page sent a picture.
    seen: bool
    #: What the look at it found.
    description: str | None = None
    note: str | None = None


async def _screenshot(env: ToolEnv, args: ScreenshotInput) -> Screenshot:
    if not isinstance(env.page, ProjectMapContext):
        raise ToolFailed("Only the Map page has a map to look at.")
    if env.request_snapshot is None or env.look_at is None:
        raise ToolFailed("No picture of the map can be taken here.")
    image = await env.request_snapshot()
    if image is None:
        return Screenshot(seen=False, note=NO_PICTURE)
    asked = MAP_CHECK + (
        f" Also check: {args.look_for.strip()}" if args.look_for.strip() else ""
    )
    return Screenshot(seen=True, description=await env.look_at(image, asked))


SCREENSHOT: ToolSpec[ScreenshotInput, Screenshot] = ToolSpec(
    name="map.screenshot",
    description=(
        "Look at the map as the user sees it now: a picture of the open map, "
        "checked for what a reader would notice (a result that does not stand "
        "out, colours hard to tell apart, hidden layers, unreadable labels). "
        "Once per answer, after composing the map."
    ),
    input_model=ScreenshotInput,
    output_model=Screenshot,
    run=_screenshot,
    surfaces=frozenset({"project.map"}),
    once_per_answer=ONE_PER_ANSWER,
)
