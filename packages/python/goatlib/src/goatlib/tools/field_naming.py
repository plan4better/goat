"""The ``field_naming`` setting of the tools that carry fields from a second
layer (join, intersection, union), and the prefix setting beside it.

The setting's value in a stored step decides its names (see
``goatlib.analysis.core.field_names``). Python reads a step without it as
``legacy``, so saved steps keep their names; the form, and so every step made
with it or from the schema, starts at ``original``. ``when_absent`` tells the
editor and the assistant which value a step without the setting runs with.
"""

from typing import Any

from pydantic import Field

from goatlib.analysis.core.field_names import FieldNaming
from goatlib.analysis.schemas.ui import ui_field

FIELD_NAMING_LABELS: dict[str, str] = {
    "original": "enums.field_naming.original",
    "legacy": "enums.field_naming.legacy",
}


def field_naming_field(section: str, field_order: int, legacy: str) -> Any:
    """The ``field_naming`` model field. ``legacy`` says in the description
    what older steps of the tool do."""
    return Field(
        FieldNaming.legacy,
        description=(
            "How the result names the fields taken from the second layer. "
            "'original' keeps each field's name and adds _2, _3, ... only when "
            "the name is already in the result. "
            f"'legacy' {legacy}, as steps saved earlier do. "
            "Choose 'original' for new steps; a step without this setting runs "
            "as 'legacy'."
        ),
        json_schema_extra={
            **ui_field(
                section=section,
                field_order=field_order,
                enum_labels=FIELD_NAMING_LABELS,
                widget_options={"when_absent": FieldNaming.legacy.value},
            ),
            "default": FieldNaming.original.value,
        },
    )
