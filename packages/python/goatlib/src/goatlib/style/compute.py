"""Values the server computes into a style (the specification's section 12).

`needed_stats` names the statistics a document needs; whoever can read the data
(processes, `goatlib.style.data`) computes them, and `apply_computed` writes them
into a copy of the document next to the intent. No IO here.
"""

import copy
import math
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from typing import Any

from pydantic import ValidationError

from goatlib.style.catalog import palettes
from goatlib.style.check import MAIN_COLOR, as_list, part_values, record_places
from goatlib.style.colors import (
    DEFAULT_CLASSIFY_PALETTE,
    default_range,
    range_values,
    sample_colors,
)
from goatlib.style.cql import as_text
from goatlib.style.defaults import REFERENCE_DEFAULTS
from goatlib.style.filter_scope import FILTER_NONE
from goatlib.style.h3 import resolutions_of
from goatlib.style.ids import existing_ids, fresh_id
from goatlib.style.issues import Issue, make_issue
from goatlib.style.models.classify import (
    NUMERIC_METHODS,
    TARGET_KINDS,
    Classification,
    ColorClassification,
)
from goatlib.style.models.render import H3Render
from goatlib.style.models.values import (
    MAX_DECIMALS,
    ByAttributeColor,
    ByAttributeNumber,
)
from goatlib.style.order import ranked_order
from goatlib.style.pointer import item_key, to_pointer

#: Classes a numeric method makes when the classification gives no `count` (18.4).
DEFAULT_COUNT = 5

#: `("breaks", field, method, count)`, `("top", field, count)`, `("range", field)`
#: (a value form's domain, or the minimum and maximum of manual classes);
#: quantile classes fitted to the data (`fit`) ask for `("breaks", field,
#: "quantile", count, "fit")`, on a diverging palette with a sixth part
#: `"centre"`; a sqrt or log scale reads its range over the values it can map,
#: `("range", field, "sqrt")` (from 0) and `("range", field, "log")` (above 0).
#: A raster's "field" is its band as a formula (`b1`, or the formula's expression),
#: and its breaks inside an author's domain carry it: `("breaks", "b1", method,
#: count, from, to)`. H3 cells (8.3): `("h3", op, field, resolution, method,
#: count)`, with an empty field for `count` and an empty method and count for
#: continuous colors (their minimum and maximum).
StatKey = tuple[str, ...]


@dataclass(frozen=True)
class Breaks:
    """Inner breaks over the data's minimum and maximum (None without data);
    `merged` when equal breaks left fewer than the classes asked for. Classes
    fitted on a diverging palette (`positions`) take, per class, the color at
    that place of the palette sampled to `steps` colors (centred at 0:
    `2 * (count // 2) + 1`)."""

    breaks: tuple[float, ...]
    min: float | None
    max: float | None
    merged: bool
    positions: tuple[int, ...] = ()
    #: The colors the palette is sampled to for `positions`; 0 for
    #: `2 * (count // 2) + 1`.
    steps: int = 0


@dataclass(frozen=True)
class Presence:
    """What the data holds beside a classification's classes: features without a
    value in its field, and, for categories, values no class lists (None where
    that is not asked)."""

    no_data: bool
    other: bool | None = None


StatResults = Mapping[
    StatKey,
    Breaks | Presence | list[tuple[Any, int]] | tuple[float | None, float | None],
]


#: Significant digits a computed number keeps. A sum over the data adds in any
#: order (DuckDB aggregates in parallel), so the last digits of a mean differ
#: from run to run; rounded, the same data gives the same stored values, and a
#: recompute or save that changes nothing writes nothing (12, 13.1).
STABLE_DIGITS = 12


def stable(value: Any) -> Any:
    """A float rounded to `STABLE_DIGITS` significant digits; anything else as is."""
    if isinstance(value, float) and math.isfinite(value):
        return float(f"{value:.{STABLE_DIGITS}g}")
    return value


def breaks_for_classes(
    raw: list[float], minimum: float | None, maximum: float | None, classes: int
) -> Breaks:
    """Breaks as classes use them: none at or beyond the data's edges, none twice,
    every number `stable`."""
    minimum, maximum = stable(minimum), stable(maximum)
    if minimum is None or maximum is None:
        return Breaks((), minimum, maximum, False)
    kept = tuple(sorted({stable(b) for b in raw} - {None}))
    kept = tuple(b for b in kept if minimum < b < maximum)
    return Breaks(kept, minimum, maximum, len(kept) < classes - 1)


def is_nice(value: float) -> bool:
    """Whether a class limit reads round: at most two significant digits."""
    if value == 0:
        return True
    digits = Decimal(repr(float(value))).normalize().as_tuple().digits
    return len(digits) <= 2


def _round_to(value: float, scale: Decimal) -> float:
    """`value` rounded to `scale` of its leading digit's unit (1: whole units of
    the leading digit, 0.5: half of them, ...)."""
    if value == 0:
        return 0.0
    unit = scale.scaleb(math.floor(math.log10(abs(value))))
    rounded = (Decimal(repr(float(value))) / unit).quantize(
        Decimal(1), rounding=ROUND_HALF_UP
    ) * unit
    return float(rounded)


#: Rounding levels, coarse to fine: one significant digit, half steps of it,
#: two significant digits, and finer ones for limits crowded together.
_NICE_SCALES = tuple(Decimal(s) for s in ("1", "0.5", "0.1", "0.05", "0.01", "0.005"))


def nice_breaks(
    raw: Iterable[float], minimum: float | None, maximum: float | None
) -> list[float]:
    """`raw` class limits rounded to numbers that read round: the coarsest of
    one significant digit, half steps of it (2,500) and two significant digits
    that keeps the limits in order inside the data's range and moves none by
    more than a quarter of the narrowest class. The count and the order never
    change. Where no single level fits every limit (limits crowded together),
    each limit gets the coarsest level that fits it, a quarter of its own
    neighbouring classes at most, and keeps its raw value when none does."""
    cuts = list(raw)
    if not cuts or minimum is None or maximum is None:
        return cuts
    edges = [minimum, *cuts, maximum]
    narrowest = min(b - a for a, b in zip(edges, edges[1:]))
    if narrowest <= 0:
        return cuts
    for scale in _NICE_SCALES[:3]:
        rounded_cuts = [_round_to(b, scale) for b in cuts]
        if (
            all(a < b for a, b in zip(rounded_cuts, rounded_cuts[1:]))
            and minimum < rounded_cuts[0]
            and rounded_cuts[-1] < maximum
            and all(abs(r - b) <= narrowest / 4 for r, b in zip(rounded_cuts, cuts))
        ):
            return rounded_cuts
    out: list[float] = []
    for i, b in enumerate(cuts):
        low, high = edges[i], edges[i + 2]
        reach = min(b - low, high - b) / 4
        floor = out[-1] if out else minimum
        for scale in _NICE_SCALES:
            r = _round_to(b, scale)
            # Above the limit before it (as rounded), below the one after it
            # (as written): the order holds whichever of them is rounded.
            if floor < r < high and abs(r - b) <= reach:
                out.append(r)
                break
        else:
            out.append(b)
    return out


#: Enough digits to round any float to `MAX_DECIMALS` decimals.
_ROUNDING = Context(prec=400)


def rounded(value: float, decimals: int) -> Decimal:
    """`value` rounded half away from 0, as the legend prints it."""
    return Decimal(value).quantize(
        Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP, context=_ROUNDING
    )


def _finite(values: Iterable[Any]) -> set[float]:
    return {
        float(v)
        for v in values
        if isinstance(v, (int, float)) and not isinstance(v, bool)
        if math.isfinite(v)
    }


def decimals_for(breaks: Iterable[Any], domain: Iterable[Any] = ()) -> int:
    """The fewest decimals, at most `MAX_DECIMALS`, at which the distinct finite
    class `breaks` and the `domain`'s ends together still read in increasing
    order and no break other than 0 reads 0. An end of the domain at or above 0
    may read 0, so a minimum next to 0 does not ask for decimals of its own; a
    negative end never reads 0 (it would print as "-0")."""
    cuts = _finite(breaks)
    values = sorted(cuts | _finite(domain))
    for decimals in range(MAX_DECIMALS + 1):
        shown = [rounded(v, decimals) for v in values]
        if all(a < b for a, b in zip(shown, shown[1:])) and all(
            s != 0 for v, s in zip(values, shown) if v < 0 or (v > 0 and v in cuts)
        ):
            return decimals
    return MAX_DECIMALS


#: The most decimals a single class shows of its value for the value's sake.
SINGLE_VALUE_DECIMALS = 2


def single_value_decimals(value: float) -> int:
    """The decimals the label of a class holding the one value `value` shows:
    the fewest, at most `SINGLE_VALUE_DECIMALS`, that read it as that many
    would, and more where fewer would read a value other than 0 as 0."""
    exact = rounded(value, SINGLE_VALUE_DECIMALS)
    own = next(
        d for d in range(SINGLE_VALUE_DECIMALS + 1) if rounded(value, d) == exact
    )
    return max(own, decimals_for([value], [value, value]))


#: The significant digits a value that stands for itself reads with.
SINGLE_VALUE_DIGITS = 3


def value_decimals(value: float) -> int:
    """The decimals a value that stands for itself reads with: the fewest that
    show its first `SINGLE_VALUE_DIGITS` significant digits as they round,
    never more than the value has, at most `MAX_DECIMALS` (12.5 one, 99.789
    one, 1234.5 none, 0.087 three, 0.00318 five, 30 none)."""
    if value == 0 or not math.isfinite(value):
        return 0
    whole = math.floor(math.log10(abs(value))) + 1
    wanted = min(MAX_DECIMALS, max(0, SINGLE_VALUE_DIGITS - whole))
    exact = rounded(value, wanted)
    return next(d for d in range(wanted + 1) if rounded(value, d) == exact)


def _stored(value: float) -> Decimal:
    """`value` as a decimal number to `STABLE_DIGITS` significant digits."""
    return Decimal(f"{value:.{STABLE_DIGITS}g}")


#: The significant digits a step between bounds is read with, so a step of
#: stored repeating fractions (0.1999999999997) counts as its true size.
_STEP_DIGITS = Context(prec=6)


def shown_decimals(breaks: Iterable[Any], domain: Iterable[Any] = ()) -> int:
    """The decimals at which class bounds that lie on values of the data read
    as they are: `decimals_for`, raised until rounding moves no bound by more
    than a quarter of the narrowest step between neighbouring bounds and
    domain ends (half of a unit of the last decimal at most a quarter of the
    step), but never above the most decimals one of those values has (nor
    below `decimals_for`), at most `MAX_DECIMALS`. Whole numbers stay whole,
    10.5 reads one decimal, and a narrowest step of 2 or more adds none."""
    apart = decimals_for(breaks, domain)
    values = sorted({_stored(v) for v in _finite(breaks) | _finite(domain)})
    step = 0
    # Exact, whatever decimal context the caller has set.
    with localcontext(_ROUNDING):
        steps = [b - a for a, b in zip(values, values[1:]) if b > a]
        if steps:
            narrowest = _STEP_DIGITS.plus(min(steps))
            while step < MAX_DECIMALS and Decimal(1).scaleb(-step) / 2 > narrowest / 4:
                step += 1
        own = max(
            [apart, *(max(0, -v.normalize().as_tuple().exponent) for v in values)]
        )
    return max(0, min(MAX_DECIMALS, own, max(apart, step)))


def class_decimals(c: dict[str, Any]) -> int | None:
    """The decimals the labels of a numeric classification's computed classes
    need: the decimals its class breaks and its domain's ends need
    (`decimals_for`); where the server records them (`records_decimals`), the
    decimals that show those bounds as they are (`shown_decimals`). A single
    class over one value has no break and takes the decimals of that value:
    with `fit` its first three significant digits (`value_decimals`), else
    `single_value_decimals`. None without classes or a domain."""
    computed = c.get("computed") if isinstance(c.get("computed"), dict) else {}
    domain, classes = computed.get("domain"), c.get("classes")
    if not domain or not classes or not isinstance(classes, list):
        return None
    breaks = [k.get("from") for k in classes if isinstance(k, dict)]
    one = _finite(domain)
    if len(classes) == 1 and len(one) == 1:
        value = next(iter(one))
        return (
            value_decimals(value)
            if c.get("fit") is True
            else (single_value_decimals(value))
        )
    if records_decimals(c):
        return shown_decimals(breaks, domain)
    return decimals_for(breaks, domain)


def without_single(doc: Any) -> Any:
    """`doc` without `single` in its classifications' computed values, a key
    the format does not have and no compute writes: a classification that
    holds it would not read as valid. The document is copied only when it
    changes."""
    classify = doc.get("classify") if isinstance(doc, dict) else None
    if not isinstance(classify, list):
        return doc

    def holds(c: Any) -> bool:
        return (
            isinstance(c, dict)
            and isinstance(c.get("computed"), dict)
            and "single" in c["computed"]
        )

    if not any(map(holds, classify)):
        return doc
    kept = [
        {**c, "computed": {k: v for k, v in c["computed"].items() if k != "single"}}
        if holds(c)
        else c
        for c in classify
    ]
    return {**doc, "classify": kept}


def records_decimals(c: dict[str, Any]) -> bool:
    """Whether the server records the decimals of a classification's labels
    (`computed.decimals`) with every compute: quantile classes fitted to the
    data (`fit`) and manual classes with `fit` (5.2)."""
    return c.get("fit") is True and c.get("method") in ("quantile", "manual")


def _count(c: dict[str, Any]) -> int | None:
    count = c.get("count")
    if isinstance(count, int) and not isinstance(count, bool) and count >= 1:
        return count
    return None


def _fitted(c: dict[str, Any]) -> bool:
    """Quantile classes fitted to the data (5.2); `fit` on another method is ignored."""
    return c.get("fit") is True and c.get("method") == "quantile"


def _diverging(palette: Any) -> bool:
    entry = palettes().get(palette) if isinstance(palette, str) else None
    return entry is not None and entry.kind == "diverging"


def _breaks_key(c: dict[str, Any]) -> StatKey | None:
    if c.get("method") in NUMERIC_METHODS and isinstance(c.get("field"), str):
        key = ("breaks", c["field"], c["method"], str(_count(c) or DEFAULT_COUNT))
        if _fitted(c):
            return (*key, "fit", *(("centre",) if _diverging(c.get("palette")) else ()))
        return key
    return None


def _top_key(c: dict[str, Any]) -> StatKey | None:
    """Categories are computed only with a `count`; without one the class list is
    the author's (5.1)."""
    count = _count(c)
    if c.get("method") == "categories" and isinstance(c.get("field"), str) and count:
        return ("top", c["field"], str(count))
    return None


def _manual_range_key(c: dict[str, Any]) -> StatKey | None:
    """Manual classes are the author's; the server computes only the field's
    minimum and maximum, which the open first and last class read."""
    if c.get("method") == "manual" and isinstance(c.get("field"), str):
        return ("range", c["field"])
    return None


def _presence_key(c: dict[str, Any]) -> StatKey | None:
    """What the data holds beside the classes (`Presence`): `("presence", field)`
    for numeric classes; for categories with the values to hold against the data,
    `("presence", field, "top", count)` where the server picks the most frequent
    and `("presence", field, "in", *values)` for an author's list."""
    field = c.get("field")
    if not isinstance(field, str):
        return None
    if c.get("method") != "categories":
        return ("presence", field)
    count = _count(c)
    if count:
        return ("presence", field, "top", str(count))
    listed = {
        as_text(v)
        for k in as_list(c.get("classes"))
        if isinstance(k, dict)
        for v in as_list(k.get("values"))
    }
    return ("presence", field, "in", *sorted(listed))


def _facts(stats: StatResults, c: dict[str, Any]) -> dict[str, bool | None]:
    """`computed.no_data` and `computed.other` of a classification. Where the data
    could not be asked (a field it no longer has), `no_data` is written without
    an answer: it says the server looked, so the style is not computed again on
    every read."""
    key = _presence_key(c)
    if key is None:
        return {}
    found = stats.get(key)
    if not isinstance(found, Presence):
        return {"no_data": None}
    return {
        "no_data": found.no_data,
        **({"other": found.other} if found.other is not None else {}),
    }


def _class_key(c: dict[str, Any]) -> StatKey | None:
    """The statistic a classification needs: its breaks, its most frequent values,
    or the range of its manual classes."""
    return _breaks_key(c) or _top_key(c) or _manual_range_key(c)


def _range_key(v: dict[str, Any]) -> StatKey:
    scale = v.get("scale")
    if scale in ("sqrt", "log"):
        return ("range", v["field"], scale)
    return ("range", v["field"])


def _valid(model: Any, node: Any) -> bool:
    """Whether a part passes its model. Only valid parts are computed, so an error
    blocks what it is about and nothing else (11), and a malformed part is left
    for validation to report."""
    try:
        model.model_validate(node)
    except ValidationError:
        return False
    return True


def _classifications(doc: dict[str, Any]) -> Iterator[tuple[int, dict[str, Any]]]:
    """Valid vector classifications with their index."""
    for ci, c in enumerate(as_list(doc.get("classify"))):
        if isinstance(c, dict) and _valid(Classification, c):
            yield ci, c


def _attribute_forms(
    doc: dict[str, Any],
) -> Iterator[tuple[list[str], dict[str, Any]]]:
    """Valid value forms by attribute (4.3) with their paths, zoom stops included."""
    for path, record, _ in record_places(doc):
        for vpath, v in part_values(record, path):
            if (
                isinstance(v, dict)
                and isinstance(v.get("field"), str)
                and ("range" in v or "palette" in v)
                and _valid(ByAttributeNumber if "range" in v else ByAttributeColor, v)
            ):
                yield vpath, v


def _value_forms(doc: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Value forms by attribute the server computes a domain for: those without
    an author's `domain`."""
    return (v for _, v in _attribute_forms(doc) if v.get("domain") is None)


def _raster_render(doc: dict[str, Any]) -> dict[str, Any] | None:
    """A raster file style's color range render (continuous, hillshade)."""
    render = doc.get("render")
    if isinstance(render, dict) and render.get("type") in ("continuous", "hillshade"):
        return render
    return None


def raster_input(render: dict[str, Any]) -> str | None:
    """The band a raster render colors, as a formula: `b<n>` or the expression."""
    band = render.get("band", 1)
    if isinstance(band, dict):
        expression = band.get("expression")
        return (
            expression if isinstance(expression, str) and expression.strip() else None
        )
    if isinstance(band, int) and not isinstance(band, bool) and band >= 1:
        return f"b{band}"
    return None


def _raster_palette(render: dict[str, Any]) -> Any:
    fallback = (
        REFERENCE_DEFAULTS["continuous.palette"]
        if render.get("type") == "continuous"
        else None
    )
    return render.get("palette", fallback)


def _raster_range_key(render: dict[str, Any]) -> StatKey | None:
    """A palette without a domain (9.2: the band's minimum and maximum)."""
    expression = raster_input(render)
    if (
        expression is None
        or _raster_palette(render) is None
        or render.get("domain") is not None
        or render.get("stops") is not None
    ):
        return None
    return ("range", expression)


def _raster_classification(render: dict[str, Any]) -> dict[str, Any] | None:
    c = render.get("classify")
    if isinstance(c, dict) and _valid(ColorClassification, c):
        return c
    return None


def _raster_breaks_key(render: dict[str, Any]) -> StatKey | None:
    c = _raster_classification(render)
    expression = raster_input(render)
    if c is None or expression is None or c.get("method") not in NUMERIC_METHODS:
        return None
    key: StatKey = ("breaks", expression, c["method"], str(_count(c) or DEFAULT_COUNT))
    domain = render.get("domain")
    if isinstance(domain, list) and len(domain) == 2:
        key += (str(domain[0]), str(domain[1]))
    return key


def _h3_render(doc: dict[str, Any]) -> dict[str, Any] | None:
    """A vector style's valid H3 render."""
    render = doc.get("render")
    if (
        doc.get("kind") == "vector"
        and isinstance(render, dict)
        and render.get("type") == "h3"
        and _valid(H3Render, render)
    ):
        return render
    return None


def _h3_keys(render: dict[str, Any]) -> dict[str, StatKey]:
    """The statistics an H3 render needs, by resolution: the breaks of a
    computed classification, or the cell values' range for continuous colors
    and for columns (`extrude`). Manual classes of flat hexagons need none."""
    value = render.get("value") if isinstance(render.get("value"), dict) else {}
    op = value.get("op", "count")
    field = value.get("field", "") if op != "count" else ""
    c = render.get("classify")
    if isinstance(c, dict) and c.get("method") in NUMERIC_METHODS:
        method, count = c["method"], str(_count(c) or DEFAULT_COUNT)
    elif isinstance(c, dict) and not isinstance(render.get("extrude"), dict):
        return {}
    else:
        method, count = "", ""
    return {
        str(r): ("h3", op, field or "", str(r), method, count)
        for r in resolutions_of(render)
    }


def settled_class_keys(doc: dict[str, Any], fingerprint: str) -> set[StatKey]:
    """The class statistics of classifications that keep their classes: computed
    from this data already and only lacking what the data holds beside the
    classes (a style from before that was recorded, or one converted from the
    old format). Asking for them again would move classes the style was stamped
    with; left out, the classes stay and only `no_data` and `other` are written."""
    settled: set[StatKey] = set()
    needed: set[StatKey] = set()
    for _, c in _classifications(doc):
        key = _class_key(c)
        if key is None:
            continue
        computed = c.get("computed")
        if (
            isinstance(computed, dict)
            and computed.get("data") == fingerprint
            and "no_data" not in computed
        ):
            settled.add(key)
        else:
            needed.add(key)
    return settled - needed


def facts_missing(doc: dict[str, Any]) -> bool:
    """Whether a classification lacks what the data holds beside its classes
    (`computed.no_data`): a style from before that was recorded, one converted
    from the old format, or an author's categories never held against the data.
    Not a reason to compute a style when it is read (`computed_missing`, so a
    project load computes nothing for it): the facts are written with every
    computation, and asked for where the style is checked anyway (its panel
    opening)."""
    if not isinstance(doc, dict) or doc.get("kind") == "raster":
        return False
    for _, c in _classifications(doc):
        computed = c.get("computed")
        if _presence_key(c) is not None and (
            not isinstance(computed, dict) or "no_data" not in computed
        ):
            return True
    return False


def computed_missing(doc: dict[str, Any]) -> bool:
    """Whether the style needs computed values it does not have: a classification
    the server computes without `computed`, numeric classes it computed without
    the data's minimum and maximum, or a value form (a raster render) without its
    domain."""
    if not isinstance(doc, dict):
        return False
    if doc.get("kind") == "raster":
        render = _raster_render(doc)
        if render is None:
            return False
        if _raster_range_key(render) and not isinstance(render.get("computed"), dict):
            return True
        c = _raster_classification(render)
        return bool(
            _raster_breaks_key(render)
            and c is not None
            and not isinstance(c.get("computed"), dict)
        )
    for _, c in _classifications(doc):
        computed = c.get("computed")
        if _class_key(c) is not None and not isinstance(computed, dict):
            return True
        # Numeric classes the server computed (`generated`) without the data's ends;
        # a migrated or copied style keeps its classes as stamped.
        if (
            _breaks_key(c) is not None
            and isinstance(computed, dict)
            and "domain" not in computed
            and isinstance(computed.get("generated"), dict)
            and as_list(c.get("classes"))
        ):
            return True
    render = _h3_render(doc)
    if render is not None and (keys := _h3_keys(render)):
        computed = render.get("computed")
        stored = computed.get("resolutions") if isinstance(computed, dict) else None
        if not isinstance(stored, dict) or any(r not in stored for r in keys):
            return True
    return any(not isinstance(v.get("computed"), dict) for v in _value_forms(doc))


def needed_stats(doc: dict[str, Any]) -> list[StatKey]:
    """The statistics a style needs, in document order, each once."""
    if not isinstance(doc, dict):
        return []
    if doc.get("kind") == "raster":
        render = _raster_render(doc)
        if render is None:
            return []
        keys = [_raster_range_key(render), _raster_breaks_key(render)]
        return [k for k in keys if k is not None]
    keys: list[StatKey] = []
    for _, c in _classifications(doc):
        for key in (_class_key(c), _presence_key(c)):
            if key is not None:
                keys.append(key)
    keys.extend(_range_key(v) for v in _value_forms(doc))
    render = _h3_render(doc)
    if render is not None:
        keys.extend(_h3_keys(render).values())
    return list(dict.fromkeys(keys))


def _sets(record: dict[str, Any], target: str) -> bool:
    """Whether a class record sets the target itself (or turns its part off)."""
    part, *keys = target.split(".")
    node = record.get(part)
    if node is False:
        return True
    for key in keys[:-1]:
        node = node.get(key) if isinstance(node, dict) else None
    return isinstance(node, dict) and keys[-1] in node


def _get(record: dict[str, Any], target: str) -> Any:
    node: Any = record
    for key in target.split("."):
        node = node.get(key) if isinstance(node, dict) else None
    return node


def _put(record: dict[str, Any], target: str, value: Any) -> None:
    *keys, last = target.split(".")
    node = record
    for key in keys:
        node = node.setdefault(key, {})
    node[last] = value


def _target_values(
    c: dict[str, Any],
    geometry: str | None,
    n: int,
    positions: tuple[int, ...] = (),
    steps: int = 0,
) -> tuple[str | None, list[Any] | None]:
    """The target generated classes fill, and its values for `n` classes: colors
    from the palette, numbers from the range, nothing for choices (5.4). Colors
    of classes fitted on a diverging palette are taken at their `positions` of
    the palette sampled to `steps` colors (`Breaks`)."""
    target = c.get("target")
    if not isinstance(target, str):
        target = MAIN_COLOR.get(geometry or "")
    if target is None:
        return None, None
    kind = TARGET_KINDS.get(target)
    if kind == "color":
        categories = c.get("method") == "categories"
        palette = (
            c.get("palette")
            or DEFAULT_CLASSIFY_PALETTE["categories" if categories else "numeric"]
        )
        if positions:
            steps = steps or 2 * ((_count(c) or DEFAULT_COUNT) // 2) + 1
            spread = sample_colors(palette, steps, reverse=c.get("reverse") is True)
            return target, [spread[p] for p in positions]
        try:
            colors = sample_colors(
                palette,
                n,
                kind="qualitative"
                if categories and isinstance(palette, list)
                else None,
                reverse=c.get("reverse") is True,
            )
        except ValueError:  # an unknown palette, reported by the data checks
            return target, None
        return target, colors
    if kind == "number":
        r = c.get("range")
        r0, r1 = r if isinstance(r, list) and len(r) == 2 else default_range(target)
        return target, range_values(r0, r1, n, opacity=target.endswith("opacity"))
    return target, None


def _drop(record: dict[str, Any], target: str) -> None:
    """Removes the value at `target`, and a part or sub-object it leaves empty."""
    keys = target.split(".")
    nodes = [record]
    for key in keys[:-1]:
        node = nodes[-1].get(key)
        if not isinstance(node, dict):
            return
        nodes.append(node)
    nodes[-1].pop(keys[-1], None)
    for depth in range(len(keys) - 1, 0, -1):
        if nodes[depth] == {}:
            nodes[depth - 1].pop(keys[depth - 1], None)


_UNSET = object()


def _previous(c: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """What the server wrote into the classes last: the target and the value per
    class id (`computed.generated`)."""
    computed = c.get("computed")
    generated = computed.get("generated") if isinstance(computed, dict) else None
    if not isinstance(generated, dict):
        return None, {}
    target, values = generated.get("target"), generated.get("values")
    return (
        target if isinstance(target, str) else None,
        values if isinstance(values, dict) else {},
    )


def _ours(
    classes: list[dict[str, Any]], c: dict[str, Any], target: str | None
) -> list[bool]:
    """Per class, whether its target value is the server's to set: unset, or still
    what the server wrote last; a value someone changed stays theirs. What the
    server wrote for an earlier target is removed."""
    prev_target, prev_values = _previous(c)
    ours = []
    for k in classes:
        was = prev_values.get(k.get("id"), _UNSET)
        if prev_target and prev_target != target and _get(k, prev_target) == was:
            _drop(k, prev_target)
        ours.append(
            target is not None
            and (
                not _sets(k, target)
                or (prev_target == target and _get(k, target) == was)
            )
        )
    return ours


def _with_ids(
    classes: list[dict[str, Any]], ids: set[str], counters: dict[str, int]
) -> None:
    """An id for every class without one. `ids` (every id of the document) only
    grows during a run, so one `counters` per run lets `fresh_id` look at each
    number once."""
    for k in classes:
        if not isinstance(k.get("id"), str):
            k["id"] = fresh_id("c", ids, counters)


def _generated(target: str | None, written: dict[str, Any]) -> dict[str, Any] | None:
    return {"target": target, "values": written} if target and written else None


def _numeric(
    c: dict[str, Any],
    b: Breaks,
    geometry: str | None,
    ids: set[str],
    counters: dict[str, int],
) -> dict[str, Any] | None:
    """Bounds by position while the number of classes stays; otherwise new classes.
    The server's values follow the palette or range by position. Returns what it
    wrote (`computed.generated`)."""
    n = len(b.breaks) + 1
    existing = as_list(c.get("classes"))
    if len(existing) == n and all(isinstance(k, dict) for k in existing):
        classes = existing
    else:
        classes = [{} for _ in range(n)]
    _with_ids(classes, ids, counters)
    target, values = _target_values(c, geometry, n, b.positions, b.steps)
    ours = _ours(classes, c, target)
    written: dict[str, Any] = {}
    for i, k in enumerate(classes):
        k.pop("from", None)
        k.pop("to", None)
        if i > 0:
            k["from"] = b.breaks[i - 1]
        if i < n - 1:
            k["to"] = b.breaks[i]
        if target is not None and values is not None and ours[i]:
            _put(k, target, values[i])
            written[k["id"]] = values[i]
    c["classes"] = classes
    return _generated(target, written)


def _categories(
    c: dict[str, Any],
    top: list[tuple[Any, int]],
    geometry: str | None,
    ids: set[str],
    counters: dict[str, int],
) -> dict[str, Any] | None:
    """The most frequent values as classes. A class keeps everything it carries
    while one of its values is still among them; the others go, and values no class
    holds become new classes. A value the server gave a class stays with it while
    the palette still offers it. Returns what the server wrote."""
    values = [v for v, _ in top if v is not None][: _count(c)]
    if not values:
        return None
    wanted = {as_text(v) for v in values}
    kept = [
        k
        for k in as_list(c.get("classes"))
        if isinstance(k, dict)
        and any(as_text(v) in wanted for v in as_list(k.get("values")))
    ]
    held = {as_text(v) for k in kept for v in as_list(k.get("values"))}
    fresh = [v for v in values if as_text(v) not in held]
    if not kept:
        # Ordered classes (A to F, I to VII) are listed in their order, not by
        # frequency; an author's own classes keep the order they were given.
        fresh = ranked_order(fresh) or fresh
    new = [{"values": [v]} for v in fresh]
    classes = kept + new
    _with_ids(classes, ids, counters)
    c["classes"] = classes
    target, generated = _target_values(c, geometry, len(classes))
    ours = _ours(classes, c, target)
    if target is None or not generated:
        return None
    taken = [_get(k, target) for k, mine in zip(classes, ours) if not mine]
    staying = set()
    for k, mine in zip(classes, ours):
        value = _get(k, target)
        if mine and _sets(k, target) and value in generated and value not in taken:
            taken.append(value)
            staying.add(k["id"])
    free = [v for v in generated if v not in taken] or generated
    written: dict[str, Any] = {}
    handed_out = 0
    for k, mine in zip(classes, ours):
        if not mine:
            continue
        if k["id"] not in staying:
            _put(k, target, free[handed_out % len(free)])
            handed_out += 1
        written[k["id"]] = _get(k, target)
    return _generated(target, written)


def _no_values(path: list[str], field: str) -> Issue:
    return make_issue(
        "no_values",
        to_pointer(path),
        f'"{field}" has no values in this dataset.',
        params={"field": field},
    )


def _manual_computed(
    c: dict[str, Any],
    result: Any,
    stamp: dict[str, Any],
    notes: list[Issue],
    ci: int,
) -> dict[str, Any]:
    """A manual classification's `computed`: the field's range as `domain`; without
    values (noted) or without the statistic (a field the data no longer has), the
    domain it had."""
    if isinstance(result, tuple) and len(result) == 2 and None not in result:
        return {**stamp, "domain": [result[0], result[1]]}
    if isinstance(result, tuple):
        notes.append(_no_values(["classify", item_key(c, ci)], c["field"]))
        return dict(stamp)
    previous = c.get("computed")
    domain = previous.get("domain") if isinstance(previous, dict) else None
    return {**stamp, **({"domain": domain} if domain else {})}


def _record_decimals(c: dict[str, Any]) -> None:
    """`computed.decimals` of a classification whose decimals the server
    records (`records_decimals`), from its classes and `computed` as written."""
    if records_decimals(c) and (decimals := class_decimals(c)) is not None:
        c["computed"]["decimals"] = decimals


def apply_computed(
    doc: dict[str, Any],
    stats: StatResults,
    *,
    geometry: str | None,
    fingerprint: str,
    at: str,
    filter_hash: str | None = None,
) -> tuple[dict[str, Any], list[Issue]]:
    """A copy of `doc` with the statistics written in (section 12), and notes.
    `filter_hash` is the fingerprint of the layer's saved filter the statistics
    were read under (`filter_fingerprint`); it is recorded in `computed`.

    Every classification and value form a statistic was given for gets
    `computed` (`at`, `data` = the fingerprint, `scope`), also when the data is
    empty: then classes and domains stay as they were. The classes of `manual`
    classifications (they get the field's range only) and value forms with an
    author's `domain` are never touched.
    """
    out = copy.deepcopy(doc)
    notes: list[Issue] = []
    if not isinstance(out, dict):
        return out, notes
    stamp: dict[str, Any] = {"at": at, "data": fingerprint, "scope": "dataset"}
    if filter_hash is not None:
        stamp["filter"] = filter_hash
        if filter_hash != FILTER_NONE:
            stamp["scope"] = "filter"
    if out.get("kind") == "raster":
        return out, _apply_raster(out, stats, stamp)
    ids = existing_ids(out)
    counters: dict[str, int] = {}
    for ci, c in _classifications(out):
        if (range_key := _manual_range_key(c)) is not None:
            # Manual classes stay as they are: only the field's minimum and maximum.
            c["computed"] = {
                **_manual_computed(c, stats.get(range_key), stamp, notes, ci),
                **_facts(stats, c),
            }
            _record_decimals(c)
            continue
        if _breaks_key(c) is None and _top_key(c) is None:
            # An author's categories (or a classification that lost its count):
            # no class is computed, and only the server removes what it wrote.
            # What the data holds beside the classes is still recorded.
            if _presence_key(c) is None:
                c.pop("computed", None)
            else:
                c["computed"] = {**stamp, **_facts(stats, c)}
            continue
        breaks_key, top_key = _breaks_key(c), _top_key(c)
        breaks = stats.get(breaks_key) if breaks_key else None
        if (
            isinstance(breaks, Breaks)
            and c.get("round") is True
            and not _fitted(c)
            and breaks.min is not None
        ):
            # `round`: class limits that read round; the data's ends stay the domain.
            breaks = replace(
                breaks, breaks=tuple(nice_breaks(breaks.breaks, breaks.min, breaks.max))
            )
        top = stats.get(top_key) if top_key else None
        previous = c.get("computed") if isinstance(c.get("computed"), dict) else {}
        # The data's minimum and maximum of numeric classes: the first and last
        # class are open, and their labels read the data's ends.
        domain: Any = None
        if isinstance(breaks, Breaks) and breaks.min is not None:
            generated = _numeric(c, breaks, geometry, ids, counters)
            domain = [breaks.min, breaks.max]
            fewer = _fewer_classes(c, breaks, to_pointer(["classify", item_key(c, ci)]))
            if fewer is not None:
                notes.append(fewer)
        elif isinstance(top, list) and any(v is not None for v, _ in top):
            generated = _categories(c, top, geometry, ids, counters)
        else:
            # No values, or a field the data no longer has or holds in another
            # type (left out of the statistics; the checks report it): the
            # classes, and what the server wrote, stay as they were, stamped, so
            # the style is not recomputed on every read.
            if isinstance(breaks, Breaks) or isinstance(top, list):
                notes.append(_no_values(["classify", item_key(c, ci)], c["field"]))
            generated = previous.get("generated")
            domain = previous.get("domain") if breaks_key else None
        c["computed"] = {
            **stamp,
            **({"domain": domain} if domain else {}),
            **({"generated": generated} if generated else {}),
            **_facts(stats, c),
        }
        _record_decimals(c)
    for vpath, v in _attribute_forms(out):
        if v.get("domain") is not None:
            v.pop("computed", None)
            continue
        result = stats.get(_range_key(v))
        computed: dict[str, Any] = dict(stamp)
        if isinstance(result, tuple) and len(result) == 2 and None not in result:
            computed["domain"] = [result[0], result[1]]
        else:
            # No values, or a field the data no longer has (as for classes above).
            if isinstance(result, tuple) and len(result) == 2:
                notes.append(_no_values(vpath, v["field"]))
            previous = v.get("computed")
            if isinstance(previous, dict) and "domain" in previous:
                computed["domain"] = previous["domain"]
        v["computed"] = computed
    _apply_h3(out, stats, stamp)
    return out, notes


def _apply_h3(doc: dict[str, Any], stats: StatResults, stamp: dict[str, Any]) -> None:
    """The cell values' breaks or range per resolution into `render.computed`
    (one stamp for all, so staleness reads it like any other). A resolution the
    data has no values for is stored empty; one that was not computed (a field
    the data no longer has, left to the checks) keeps what it had."""
    render = _h3_render(doc)
    if render is None:
        return
    keys = _h3_keys(render)
    if not keys:
        render.pop("computed", None)
        return
    previous = render.get("computed")
    before = previous.get("resolutions") if isinstance(previous, dict) else None
    resolutions: dict[str, Any] = {}
    for res, key in keys.items():
        result = stats.get(key)
        if isinstance(result, Breaks) and result.min is not None:
            resolutions[res] = {
                "min": result.min,
                "max": result.max,
                "breaks": list(result.breaks),
            }
        elif isinstance(result, tuple) and len(result) == 2 and None not in result:
            resolutions[res] = {"min": result[0], "max": result[1]}
        elif isinstance(result, (Breaks, tuple)):
            resolutions[res] = {}
        elif isinstance(before, dict) and isinstance(before.get(res), dict):
            resolutions[res] = before[res]
    render["computed"] = {**stamp, "resolutions": resolutions}


def _fewer_classes(c: dict[str, Any], b: Breaks, pointer: str) -> Issue | None:
    """The note of numeric classes fewer than asked (5.8), saying why and what
    helps; `params` name the case and the classes asked for and made.
    Geometric intervals over values at or below 0 make one class. Otherwise a
    break on another break or on the data's edge would leave a class empty or
    with one value, and it is joined to the next: a quantile's breaks meet only
    where values repeat, those of the other methods (and breaks rounded to
    whole numbers) also without. Classes fitted to the data (`fit`) are fewer
    by design: no note."""
    if _fitted(c):
        return None
    asked = _count(c) or DEFAULT_COUNT
    if c.get("method") == "geometric_interval" and b.min is not None and b.min <= 0:
        return make_issue(
            "classes_merged",
            pointer,
            f"Geometric intervals need every value above 0: 1 class instead of {asked}. "
            "Choose another method.",
            params={"case": "not_above_zero", "asked": asked, "made": 1},
        )
    if not b.merged:
        return None
    made = len(b.breaks) + 1
    got = "1 class" if made == 1 else f"{made} classes"
    advice = "Choose fewer classes or another method."
    if b.min == b.max:
        case = "one_value"
        message = f"All values are the same: 1 class instead of {asked}."
    elif c.get("method") == "quantile":
        case = "repeated_values"
        message = (
            "Many values are the same, so some class limits fell on the same value: "
            f"{got} instead of {asked}. {advice}"
        )
    else:
        case = "joined"
        message = (
            "Some classes would be empty or hold a single value, so they were joined: "
            f"{got} instead of {asked}. {advice}"
        )
    return make_issue(
        "classes_merged",
        pointer,
        message,
        params={"case": case, "asked": asked, "made": made},
    )


def _no_band_values(path: list[str]) -> Issue:
    return make_issue(
        "no_values",
        to_pointer(path),
        "The band has no values in this raster.",
        params={"case": "band"},
    )


def _apply_raster(
    doc: dict[str, Any], stats: StatResults, stamp: dict[str, Any]
) -> list[Issue]:
    """The default domain into `render.computed`, classes into `render.classify`
    (9.4: from and to by position, colors from the classification's palette, else
    the render's); what the author set on a class stays."""
    notes: list[Issue] = []
    render = _raster_render(doc)
    if render is None:
        return notes
    range_key = _raster_range_key(render)
    if range_key is None:
        render.pop("computed", None)
    else:
        result = stats.get(range_key)
        computed: dict[str, Any] = dict(stamp)
        if isinstance(result, tuple) and len(result) == 2 and None not in result:
            computed["domain"] = [result[0], result[1]]
        else:
            if isinstance(result, tuple):
                notes.append(_no_band_values(["render", "band"]))
            previous = render.get("computed")
            if isinstance(previous, dict) and "domain" in previous:
                computed["domain"] = previous["domain"]
        render["computed"] = computed
    c = _raster_classification(render)
    if c is None:
        return notes
    breaks_key = _raster_breaks_key(render)
    if breaks_key is None:
        c.pop("computed", None)
        return notes
    breaks = stats.get(breaks_key)
    if isinstance(breaks, Breaks) and breaks.min is not None:
        generated = _raster_classes(c, render, breaks, existing_ids(doc), {})
        fewer = _fewer_classes(c, breaks, "/render/classify")
        if fewer is not None:
            notes.append(fewer)
    else:
        if isinstance(breaks, Breaks):
            notes.append(_no_band_values(["render", "classify"]))
        previous = c.get("computed")
        generated = previous.get("generated") if isinstance(previous, dict) else None
    c["computed"] = {**stamp, **({"generated": generated} if generated else {})}
    return notes


def _raster_classes(
    c: dict[str, Any],
    render: dict[str, Any],
    b: Breaks,
    ids: set[str],
    counters: dict[str, int],
) -> dict[str, Any] | None:
    """Raster classes by position (as `_numeric` for vectors) with their color."""
    n = len(b.breaks) + 1
    existing = as_list(c.get("classes"))
    if len(existing) == n and all(isinstance(k, dict) for k in existing):
        classes = existing
    else:
        classes = [{} for _ in range(n)]
    _with_ids(classes, ids, counters)
    own = c.get("palette") is not None
    palette = c.get("palette") if own else _raster_palette(render)
    reverse = (c.get("reverse") if own else render.get("reverse")) is True
    colors: list[Any] | None = None
    if palette is not None:
        try:
            colors = sample_colors(palette, n, reverse=reverse)
        except ValueError:  # an unknown palette, reported by the data checks
            colors = None
    # A class's color is the server's while unset or still what it wrote last.
    prev_target, prev_values = _previous(c)
    ours = [
        "color" not in k
        or (prev_target == "color" and k["color"] == prev_values.get(k["id"], _UNSET))
        for k in classes
    ]
    written: dict[str, Any] = {}
    for i, k in enumerate(classes):
        k.pop("from", None)
        k.pop("to", None)
        if i > 0:
            k["from"] = b.breaks[i - 1]
        if i < n - 1:
            k["to"] = b.breaks[i]
        if colors is not None and ours[i]:
            k["color"] = colors[i]
            written[k["id"]] = colors[i]
    c["classes"] = classes
    return _generated("color" if colors is not None else None, written)


def stamp_computed(doc: dict[str, Any], fingerprint: str, at: str) -> dict[str, Any]:
    """A copy of `doc` whose computed parts that already carry their values (a
    classification the server computes, with classes; a value form with a computed
    domain) are stamped as computed from `fingerprint`: a migrated style keeps the
    classes people know. Parts without values stay unstamped, so the first read
    computes them. No `generated` record, so a later recompute keeps the classes'
    colors as the author's; the data's minimum and maximum of numeric classes stay."""
    out = copy.deepcopy(doc)
    if not isinstance(out, dict) or out.get("kind") == "raster":
        return out
    stamp = {"at": at, "data": fingerprint, "scope": "dataset"}
    for _, c in _classifications(out):
        if (_breaks_key(c) or _top_key(c)) is not None and as_list(c.get("classes")):
            previous = c.get("computed")
            domain = previous.get("domain") if isinstance(previous, dict) else None
            c["computed"] = {**stamp, **({"domain": domain} if domain else {})}
    for v in _value_forms(out):
        previous = v.get("computed")
        if isinstance(previous, dict) and previous.get("domain") is not None:
            v["computed"] = {**stamp, "domain": previous["domain"]}
    return out


def without_stamps(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: (
                {
                    ck: without_stamps(cv)
                    for ck, cv in v.items()
                    if ck not in ("at", "data", "scope", "filter")
                }
                if k == "computed" and isinstance(v, dict)
                else without_stamps(v)
            )
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [without_stamps(x) for x in node]
    return node


def same_ignoring_stamps(a: Any, b: Any) -> bool:
    """Equal once every `computed.at`, `data`, `scope` and `filter` is left out (12, 13.1)."""
    return without_stamps(a) == without_stamps(b)
