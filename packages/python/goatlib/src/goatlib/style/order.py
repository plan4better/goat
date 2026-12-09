"""Category values that name classes in an order, and the standard colours
GOAT's tools give some of them.

A classification by categories lists values without an order of their own:
land use, operators, school types. Some values are ranks though: quality
classes A to F, station categories I to VII, levels 1 to 5. Those read best
in their order, with a palette whose lightness follows it; listed by
frequency and drawn in unrelated colours, the order is lost. ``class_ranks``
tells them apart from the values alone, so the server lists them in order
(``compute``), the check lets them take an ordered palette (``check``) and
the house check names a palette that hides the order (``house_check``).
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from goatlib.style.cql import as_text

#: Values below this many are not called ordered: two values say nothing.
MIN_RANKED = 3
#: A whole number written out (ASCII digits only: "²" is no rank).
_WHOLE = re.compile(r"-?[0-9]{1,9}", re.ASCII)

_ROMAN = {
    name: rank
    for rank, name in enumerate(
        ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"],
        start=1,
    )
}


def _letter(text: str) -> int | None:
    return ord(text) - 64 if len(text) == 1 and "A" <= text <= "Z" else None


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    text = as_text(value).strip()
    return int(text) if _WHOLE.fullmatch(text) else None


def _close(ranks: list[int]) -> bool:
    """Ranks lie close together, as classes do (A to F, 1 to 5, I to VII);
    codes spread wide (land use 11, 12, 31; N, S, W) are no order."""
    return max(ranks) - min(ranks) <= 2 * len(set(ranks))


def class_ranks(values: Sequence[Any]) -> list[int] | None:
    """The rank of each value when the values are ordered classes: single
    capital letters (A, B, C), roman numerals (I to XII) or whole numbers,
    close together; None for any other set, and for fewer than
    ``MIN_RANKED`` distinct values. Values with no value (None) are left
    out."""
    present = [v for v in values if v is not None]
    if len({as_text(v) for v in present}) < MIN_RANKED:
        return None
    texts = [as_text(v).strip() for v in present]
    for reader in (_letter, _ROMAN.get):
        ranks = [reader(t) for t in texts]
        if all(r is not None for r in ranks):
            found = [r for r in ranks if r is not None]
            return found if _close(found) else None
    numbers = [_integer(v) for v in present]
    if all(n is not None for n in numbers):
        found = [n for n in numbers if n is not None]
        return found if _close(found) else None
    return None


def ranked_order(values: Sequence[Any]) -> list[Any] | None:
    """``values`` sorted by their rank when they are ordered classes, else
    None."""
    present = [v for v in values if v is not None]
    ranks = class_ranks(present)
    if ranks is None:
        return None
    return [v for _, v in sorted(zip(ranks, present, strict=True), key=lambda p: p[0])]


def class_values(c: Mapping[str, Any]) -> list[Any]:
    """The values a categories classification lists, its classes' first
    values in their order."""
    found: list[Any] = []
    for k in c.get("classes") or []:
        if isinstance(k, Mapping):
            listed = k.get("values")
            if isinstance(listed, list) and listed:
                found.append(listed[0])
    return found


def is_ranked(c: Mapping[str, Any]) -> bool:
    """A categories classification whose classes are ordered values."""
    return c.get("method") == "categories" and class_ranks(class_values(c)) is not None


#: Fields GOAT's tools write whose classes have colours of their own: the
#: tool's name and the colour of each value. A result that carries such a
#: field (also after a union or a join) reads best in those colours.
STANDARD_CLASS_COLORS: dict[str, tuple[str, dict[str, str]]] = {
    "pt_class_label": (
        "ÖV-Güteklassen",
        {
            "A": "#199741",
            "B": "#8bcc62",
            "C": "#dcf09e",
            "D": "#ffdf9a",
            "E": "#f69053",
            "F": "#e4696a",
        },
    ),
}


def standard_colors(field: str) -> tuple[str, dict[str, str]] | None:
    """The tool and the standard colours of the classes in ``field``."""
    return STANDARD_CLASS_COLORS.get(field)
