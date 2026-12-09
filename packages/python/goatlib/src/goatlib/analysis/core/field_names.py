"""Names for the fields a tool carries from a second layer into its result.

Join, intersection and union put fields of a second layer beside the first
layer's. Their results keep the original names; a name that is already taken
(by the first layer, by a field carried before it, or by the result's
geometry) gets the suffix ``_2``, then ``_3`` and so on, as QGIS does. A short
prefix of the user's own goes before every carried name.

Steps saved before this rule keep what they were written with
(``FieldNaming.legacy``): join prefixed every field with ``join_``,
intersection with ``intersection_``, and a union left a clash to the database,
which numbers it ``_1``. The tools' ``field_naming`` setting chooses; a stored
configuration without it means legacy.
"""

from collections.abc import Iterable
from enum import StrEnum


class FieldNaming(StrEnum):
    """How a tool names the fields it carries from a second layer."""

    original = "original"
    legacy = "legacy"


def numbered_names(
    taken: Iterable[str], names: Iterable[str], prefix: str = ""
) -> list[str]:
    """The result names of ``names`` carried into a layer whose names are
    ``taken``, in order: the prefix and the name, with ``_2``, ``_3``, ... for
    the first free number when that is taken. Each name returned is taken for
    the ones after it. Names clash regardless of case, as DuckDB's do."""
    used = {name.casefold() for name in taken}
    result: list[str] = []
    for name in names:
        candidate = f"{prefix}{name}"
        number = 2
        while candidate.casefold() in used:
            candidate = f"{prefix}{name}_{number}"
            number += 1
        used.add(candidate.casefold())
        result.append(candidate)
    return result
