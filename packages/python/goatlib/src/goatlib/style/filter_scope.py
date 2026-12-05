"""The filter a style's classes were computed with (spec 12).

Classes are computed over the features the layer shows, that is the ones its
saved CQL2 filter keeps. The computed values record a short fingerprint of that
filter (`computed.filter`); when the saved filter changes later the style stays
as it is and the check says so with an info. Interactive and dashboard filters
never reach a style. Manual classes are never recomputed and never reported.
"""

import hashlib
import json
from typing import Any

from goatlib.style.issues import Issue, make_issue
from goatlib.style.pointer import item_key, to_pointer

#: The fingerprint of "no filter".
FILTER_NONE = "none"


def _dumps(node: Any) -> str:
    return json.dumps(node, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _canonical(node: Any) -> Any:
    """The filter with what its order does not decide put in order: the
    arguments of `and` and `or`, and the values of `in`."""
    if isinstance(node, list):
        return [_canonical(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {key: _canonical(value) for key, value in node.items()}
    args = out.get("args")
    if isinstance(args, list):
        if out.get("op") in ("and", "or"):
            out["args"] = sorted(args, key=_dumps)
        elif out.get("op") == "in" and len(args) == 2 and isinstance(args[1], list):
            out["args"] = [args[0], sorted(args[1], key=_dumps)]
    return out


def filter_fingerprint(cql: dict[str, Any] | None) -> str:
    """A 12 character fingerprint of a CQL2 filter, the same for equal filters
    whatever their key order and the order of their `and`/`or` arguments and
    `in` values; `FILTER_NONE` for no filter."""
    if not cql:
        return FILTER_NONE
    text = json.dumps(
        _canonical(cql), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _computed_blocks(node: Any) -> list[dict[str, Any]]:
    """Every `computed` block in a document, wherever it sits."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "computed" and isinstance(value, dict):
                found.append(value)
            else:
                found.extend(_computed_blocks(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_computed_blocks(item))
    return found


def is_legacy_scope(doc: Any) -> bool:
    """Whether the document was computed before filters were recorded: it holds
    computed values and none of them carries `computed.filter`. Such a style is
    computed again over the whole dataset, as it was, so it does not get other
    class limits when it is read. A style without computed values (a new one) and
    one that carries the key are not legacy."""
    blocks = _computed_blocks(doc)
    return bool(blocks) and not any("filter" in b for b in blocks)


def filter_changed_issues(doc: dict[str, Any], current: str) -> list[Issue]:
    """One info per computed classification whose recorded filter is not the
    layer's `current` one. A classification computed before filters were recorded
    (no `computed.filter`) and manual classes give none."""
    issues: list[Issue] = []
    for ci, c in enumerate(doc.get("classify") or []):
        if not isinstance(c, dict) or c.get("method") == "manual":
            continue
        computed = c.get("computed")
        recorded = computed.get("filter") if isinstance(computed, dict) else None
        if not isinstance(recorded, str) or recorded == current:
            continue
        issues.append(
            make_issue(
                "filter_changed",
                to_pointer(["classify", item_key(c, ci)]),
                "The filter changed since the classes were computed. "
                "The classes stay as they are.",
                params={"field": c.get("field")},
            )
        )
    return issues
