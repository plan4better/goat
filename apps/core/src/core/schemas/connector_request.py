"""Ask for it: a signed-in user asks for a connector GOAT does not offer yet
(connectors phase 2 spec P18)."""

import re
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field

#: Characters a note may not hold: control characters other than tab and
#: line breaks (the note is typed in a multi-line field).
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

#: The longest note, as `ck_connector_request_text` allows.
TEXT_MAX = 1000


def _check_note(value: str) -> str:
    if _CONTROL_CHARACTERS.search(value):
        raise ValueError("Control characters are not allowed here")
    return value


class ConnectorRequestCreate(BaseModel):
    #: The key of the web's "Soon" tile, stored as sent. Core keeps no list of
    #: them, so a new tile needs no change here.
    connector: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_-]+$")
    #: What the person would connect, in their own words.
    text: Annotated[str, AfterValidator(_check_note)] | None = Field(
        default=None, max_length=TEXT_MAX
    )


class ConnectorRequestRead(BaseModel):
    id: UUID
