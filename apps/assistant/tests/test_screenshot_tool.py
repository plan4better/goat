"""``map_screenshot``: the page's picture of its map, looked at by the
answer's model in a call of its own; only the text it saw comes back."""

from uuid import UUID

import pytest

from assistant.context import parse_context
from assistant.tools.runtime import ToolEnv, execute
from assistant.tools.screenshot import MAP_CHECK, NO_PICTURE, SCREENSHOT
from assistant.tools.testing import fake_clients, tool_env

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16


def _env(picture: bytes | None) -> tuple[ToolEnv, list[str]]:
    env = tool_env(
        fake_clients(),
        page=parse_context({"surface": "project.map", "project_id": str(UUID(int=7))}),
    )
    asked: list[str] = []

    async def snapshot() -> bytes | None:
        return picture

    async def look(image: bytes, instructions: str) -> str:
        assert image == JPEG
        asked.append(instructions)
        return "Munich's districts in light blue; the labels show 'sb_name'."

    env.request_snapshot = snapshot
    env.look_at = look
    return env, asked


async def test_the_map_is_looked_at_and_only_words_come_back() -> None:
    env, asked = _env(JPEG)
    result = await execute(SCREENSHOT, env, {"look_for": "the legend"})
    assert result["seen"] is True and "sb_name" in result["description"]
    assert asked == [f"{MAP_CHECK} Also check: the legend"]


async def test_a_page_without_its_map_drawn_sends_no_picture() -> None:
    env, asked = _env(None)
    result = await execute(SCREENSHOT, env, {})
    assert result == {"seen": False, "note": NO_PICTURE}
    assert asked == []


async def test_only_the_map_page_has_a_map_to_look_at() -> None:
    env, _ = _env(JPEG)
    env.page = parse_context(
        {"surface": "project.workflows", "project_id": str(UUID(int=7))}
    )
    with pytest.raises(Exception, match="Only the Map page"):
        await execute(SCREENSHOT, env, {})
