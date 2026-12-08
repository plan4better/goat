"""The house style check: what can be decided from the stored styles and the map.

`house_issues` reads the styles of a map's layers (and the basemap's tone) and
says where the map leaves the house style (`MapTheme`): a result that is too
faint or too opaque, a context layer in loud colours, a pale lowest class that
disappears into a light basemap, class limits that do not read round, a palette
colour-blind readers cannot tell apart, a layer another layer covers, more than
one result or hundreds of loud points beside it, one class only, areas coloured
by a count, a legend headed by a field name or by a repeated title. Every
finding is an issue of level `info` (`warning` for a covered result) that goes
back to the assistant like any check issue; the style panel does not show them.
Defaults, not limits: a user's choice stays, the issue only tells the model what
to keep legible. Pure; the caller reads the map.
"""

import colorsys
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from goatlib.style.catalog import palette_colors, palettes
from goatlib.style.colors import (
    alpha,
    contrast_ratio,
    hex_to_rgb,
    is_none,
    opaque,
    sample_colors,
)
from goatlib.style.compute import is_nice
from goatlib.style.cql import as_text
from goatlib.style.issues import CODES, Issue, Level, make_issue
from goatlib.style.order import class_ranks, class_values, standard_colors
from goatlib.style.theme import MapTheme, active_theme

#: The house codes and their levels. They are not in the specification's
#: table: the style panel does not word them.
HOUSE_CODES: dict[str, Level] = {
    "opacity_out_of_range": "info",
    "pale_lowest_class": "info",
    "unrounded_breaks": "info",
    "saturated_context": "info",
    "many_saturated_icons": "info",
    "red_to_green": "info",
    "result_covered": "warning",
    "several_results": "info",
    "busy_points": "info",
    "single_class": "info",
    "count_on_areas": "info",
    "legend_title": "info",
    "ordered_categories": "info",
    "standard_colors": "warning",
    "unlabelled_rest": "info",
    "hidden_under_result": "warning",
    "fills_mixed": "warning",
}
assert not set(HOUSE_CODES) & set(CODES)

MAIN_PART = {"point": "marker", "line": "line", "polygon": "fill"}
#: The colour of a light and of a dark basemap's ground (house style).
GROUND = {"light": "#f5f5f3", "dark": "#1f2328"}
#: A class whose colour, as drawn on the basemap, contrasts less than this is hard to see.
MIN_VISIBLE_CONTRAST = 1.1
#: A fill drawn with at least this effective opacity (a new layer's default)
#: covers what lies under it; a layer of points, with more than it.
COVERING_OPACITY = 0.5
#: Features from which a layer of icons counts as many.
MANY_ICONS = 200
#: Parts of a field name that say it holds a share, a density or a mean, not a
#: count (German compounds included: "einwohnerdichte").
RELATIVE_PARTS = (
    "anteil",
    "share",
    "percent",
    "prozent",
    "pct",
    "quote",
    "rate",
    "ratio",
    "dichte",
    "density",
    "mean",
    "avg",
    "average",
    "median",
    # Accessibility values are indices or ratios (2SFCA's places per person),
    # also when the tool names them total_accessibility.
    "accessibility",
    "erreichbarkeit",
    "per_",
    "_per",
    "je_",
    "_je",
    "pro_",
    "_pro",
)
#: Parts of a field name that say it counts people or things.
COUNT_PARTS = (
    "einwohner",
    "bevoelkerung",
    "bevölkerung",
    "resident",
    "population",
    "anzahl",
    "summe",
)
COUNT_WORDS = frozenset({"count", "sum", "total", "people", "persons", "n"})
#: A field name as stored, not words: lower case, digits and underscores.
RAW_NAME = re.compile(r"[a-z0-9_]+")


@dataclass(frozen=True)
class MapLayer:
    """One layer of the map as the check sees it, in drawing order top first."""

    id: int
    name: str
    geometry: str | None
    visible: bool
    document: dict[str, Any] | None
    features: int | None = None


def _is_obj(value: Any) -> bool:
    return isinstance(value, dict)


def _num(value: Any, default: float = 1.0) -> float:
    return (
        float(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else default
    )


def _part(doc: dict[str, Any], geometry: str) -> dict[str, Any]:
    symbol = doc.get("symbol")
    part = symbol.get(MAIN_PART[geometry]) if _is_obj(symbol) else None
    return part if _is_obj(part) else {}


def _classification(doc: dict[str, Any], geometry: str) -> dict[str, Any] | None:
    """The numeric or category classification that colours the main part."""
    main = f"{MAIN_PART[geometry]}.color"
    for c in doc.get("classify") or []:
        if not _is_obj(c) or not c.get("field"):
            continue
        target = c.get("target")
        if (target is None or target == main) and (
            c.get("classes") or c.get("palette") or c.get("method") != "categories"
        ):
            return c
    return None


def _ramp(doc: dict[str, Any], geometry: str) -> dict[str, Any] | None:
    color = _part(doc, geometry).get("color")
    return color if _is_obj(color) and "palette" in color else None


def is_result(doc: dict[str, Any] | None, geometry: str | None) -> bool:
    """A layer whose main colour follows data: a classification or a ramp."""
    if not doc or geometry not in MAIN_PART or doc.get("kind") == "raster":
        return False
    return (
        _classification(doc, geometry) is not None or _ramp(doc, geometry) is not None
    )


def _opacity_factor(value: Any) -> float | None:
    """A number's opacity; 1 for a missing one; `None` for a form that is no
    single number (by zoom, by attribute), whose opacity is not one value."""
    if value is None:
        return 1.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def effective_opacity(
    doc: dict[str, Any], geometry: str, color: str | None = None
) -> float | None:
    """The opacity a feature draws with: the layer's, the part's and the colour's
    alpha; `None` when the layer's or the part's opacity is a zoom or by-attribute
    form, which no single number stands for."""
    part = _part(doc, geometry)
    layer_opacity, part_opacity = (
        _opacity_factor(doc.get("opacity")),
        _opacity_factor(part.get("opacity")),
    )
    if layer_opacity is None or part_opacity is None:
        return None
    value = layer_opacity * part_opacity
    a = alpha(color) if isinstance(color, str) else None
    return value * (a / 255 if a is not None else 1)


def _class_colors(doc: dict[str, Any], geometry: str) -> list[str]:
    """The colours of a result layer's classes or ramp, lowest first."""
    key = MAIN_PART[geometry]
    c = _classification(doc, geometry)
    if c is not None:
        colors = []
        for k in c.get("classes") or []:
            color = (k.get(key) or {}).get("color") if _is_obj(k) else None
            if isinstance(color, str):
                colors.append(color)
        if colors:
            return colors
        palette = c.get("palette")
        if palette is not None:
            try:
                return sample_colors(
                    palette, int(c.get("count") or 5), reverse=bool(c.get("reverse"))
                )
            except ValueError:
                return []
        return []
    ramp = _ramp(doc, geometry)
    if ramp is not None:
        try:
            return sample_colors(ramp["palette"], 5, reverse=bool(ramp.get("reverse")))
        except ValueError:
            return []
    return []


def _fixed_color(doc: dict[str, Any], geometry: str) -> str | None:
    color = _part(doc, geometry).get("color")
    return color if isinstance(color, str) and color.startswith("#") else None


def _hsv(color: str) -> tuple[float, float, float]:
    r, g, b = (c / 255 for c in hex_to_rgb(opaque(color)))
    return colorsys.rgb_to_hsv(r, g, b)


def _blend(color: str, over: str, opacity: float) -> str:
    fg, bg = hex_to_rgb(opaque(color)), hex_to_rgb(opaque(over))
    return "#" + "".join(
        f"{round(f * opacity + b * (1 - opacity)):02x}" for f, b in zip(fg, bg)
    )


def _has_outline(doc: dict[str, Any]) -> bool:
    symbol = doc.get("symbol")
    outline = symbol.get("outline") if _is_obj(symbol) else None
    return (
        _is_obj(outline)
        and _num(outline.get("width"), 1) > 0
        and not is_none(outline.get("color"))
    )


def _fill_shows(doc: dict[str, Any]) -> bool:
    symbol = doc.get("symbol")
    fill = symbol.get("fill") if _is_obj(symbol) else None
    if not _is_obj(fill):
        return False
    color = fill.get("color")
    return (
        not (isinstance(color, str) and is_none(color))
        and _num(fill.get("opacity")) > 0
    )


def _red_to_green(colors: Sequence[str]) -> bool:
    """A scale from a red end to a green end (or back): colour-blind readers
    cannot tell the ends apart. Muted ends (low saturation) do not count."""
    if len(colors) < 3:
        return False
    first, last = _hsv(colors[0]), _hsv(colors[-1])

    def red(h: tuple[float, float, float]) -> bool:
        return (h[0] < 0.07 or h[0] > 0.94) and h[1] > 0.5

    def green(h: tuple[float, float, float]) -> bool:
        return 0.2 < h[0] < 0.46 and h[1] > 0.5

    return (red(first) and green(last)) or (green(first) and red(last))


def _palette_colors_of(doc: dict[str, Any], geometry: str) -> list[str]:
    c = _classification(doc, geometry)
    if c is not None and c.get("method") == "categories":
        # Categories are told apart by more than their hue, and have no scale
        # with a red end and a green end.
        return []
    palette = (c or {}).get("palette") if c else None
    if palette is None:
        ramp = _ramp(doc, geometry)
        palette = ramp.get("palette") if ramp else None
        reverse = bool(ramp.get("reverse")) if ramp else False
    else:
        reverse = bool((c or {}).get("reverse"))
    colors = _class_colors(doc, geometry)
    if colors:
        return colors
    if palette is not None:
        full = palette_colors(palette) or []
        return full[::-1] if reverse else full
    return []


def _limits(c: dict[str, Any]) -> list[float]:
    out: list[float] = []
    for k in c.get("classes") or []:
        if _is_obj(k):
            for key in ("from", "to"):
                v = k.get(key)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out.append(float(v))
    return sorted(set(out))


def _sig_digits(value: float) -> int:
    return len(Decimal(repr(float(value))).normalize().as_tuple().digits)


def _decimals(value: float) -> int:
    text = f"{value:.10f}".rstrip("0")
    return len(text.split(".")[1]) if "." in text else 0


def looks_like_count(field: str) -> bool:
    """Whether a field's name says it counts people or things, not a share,
    a density or a mean."""
    name = field.lower()
    if any(part in name for part in RELATIVE_PARTS):
        return False
    words = set(re.split(r"[^a-z0-9äöüß]+", name))
    return bool(words & COUNT_WORDS) or any(part in name for part in COUNT_PARTS)


def _class_count(c: dict[str, Any]) -> int | None:
    ks = c.get("classes")
    if isinstance(ks, list) and ks:
        return len(ks)
    count = c.get("count")
    return count if isinstance(count, int) else None


def _legend_title(doc: dict[str, Any]) -> str | None:
    legend = doc.get("legend")
    title = legend.get("title") if _is_obj(legend) else None
    return title.strip() if isinstance(title, str) and title.strip() else None


def _drawn_classes(c: dict[str, Any], geometry: str) -> dict[str, str]:
    """Each class's first value (as text) and the colour it draws."""
    key = MAIN_PART[geometry]
    drawn: dict[str, str] = {}
    for k in c.get("classes") or []:
        if not _is_obj(k):
            continue
        values = k.get("values")
        part = k.get(key)
        color = part.get("color") if _is_obj(part) else None
        if isinstance(values, list) and values and isinstance(color, str):
            drawn[as_text(values[0])] = color
    return drawn


def _category_issues(
    layer: MapLayer, c: dict[str, Any], geometry: str, cpath: str
) -> list[Issue]:
    """Categories that are ordered classes (A to F, I to VII, 1 to 5) drawn so
    their order does not show, or a GOAT tool's classes in other colours than
    its own."""
    field = str(c.get("field"))
    values = class_values(c)
    ranks = class_ranks(values)
    out_of_order = ranks is not None and ranks != sorted(ranks)
    standard = standard_colors(field)
    if standard is not None:
        tool, wanted = standard
        drawn = _drawn_classes(c, geometry)
        differs = any(
            v in wanted and color.lower() != wanted[v].lower()
            for v, color in drawn.items()
        )
        if not (differs or out_of_order):
            return []
        listed = ", ".join(f"{v} {color}" for v, color in wanted.items())
        return [
            make_issue(
                "standard_colors",
                cpath,
                f"{field!r} in {layer.name!r} holds the classes of GOAT's {tool}, "
                f"which have standard colours: {listed}. List the classes in this "
                f"order, each in its colour, so the map reads like other {tool} "
                "maps. Point at some classes in the answer, never by greying or "
                "merging the others.",
                level="warning",
                codes=HOUSE_CODES,
                params={"layer": layer.name, "field": field, "tool": tool},
            )
        ]
    if ranks is None:
        return []
    ref = c.get("palette")
    palette = palettes().get(ref) if isinstance(ref, str) else None
    unordered = palette is not None and palette.kind == "qualitative"
    if not (out_of_order or unordered):
        return []
    wrong = []
    if out_of_order:
        wrong.append("its classes are not listed in their order")
    if unordered and palette is not None:
        wrong.append(f"{palette.name} gives them unrelated colours")
    shown = ", ".join(as_text(v) for v in values[:7])
    return [
        make_issue(
            "ordered_categories",
            cpath,
            f"The categories of {layer.name!r} ({shown}) are ordered classes, but "
            + " and ".join(wrong)
            + ", so the order does not show. List the classes in their order "
            "and use a sequential palette whose lightness follows it (reverse "
            "it when the first class is the best).",
            level="info",
            codes=HOUSE_CODES,
            params={"layer": layer.name, "field": field},
        )
    ]


def _unlabelled_rest(
    layer: MapLayer, doc: dict[str, Any], c: dict[str, Any], geometry: str, cpath: str
) -> list[Issue]:
    """Features outside every class (no value, or a value no category
    lists) drawn in the layer's base colour, which the legend does not name.
    Known from what the server found in the data (``computed``)."""
    computed = c.get("computed")
    if not _is_obj(computed):
        return []
    base = _fixed_color(doc, geometry)
    if base is None or (geometry == "polygon" and not _fill_shows(doc)):
        return []
    field = str(c.get("field"))
    rests = []
    if computed.get("no_data") is True and not _is_obj(c.get("no_data")):
        rests.append(("no_data", f"have no value in {field!r}"))
    if (
        c.get("method") == "categories"
        and computed.get("other") is True
        and not _is_obj(c.get("other"))
    ):
        rests.append(("other", f"hold a value of {field!r} that no class lists"))
    if not rests:
        return []
    said = " or ".join(text for _, text in rests)
    keys = " and ".join(f"{cpath}/{key}" for key, _ in rests)
    return [
        make_issue(
            "unlabelled_rest",
            cpath,
            f"Some features of {layer.name!r} {said}: they are drawn in the "
            f"layer's base colour {base}, which the legend does not name. Give "
            f"them a record of their own ({keys}) with a name and a colour: a "
            "quiet grey for a rest, a strong colour when the question is about "
            "them.",
            level="info",
            codes=HOUSE_CODES,
            params={"layer": layer.name, "field": field},
        )
    ]


def _check_result(
    layer: MapLayer, tone: str | None, imagery: bool, theme: MapTheme
) -> list[Issue]:
    doc, geometry = layer.document or {}, layer.geometry or ""
    issues: list[Issue] = []
    c = _classification(doc, geometry)
    colors = _class_colors(doc, geometry)
    cpath = f"/classify/{c['id']}" if c and c.get("id") else "/classify"

    # Opacity: a result that is too faint or too opaque for the basemap to show through.
    eff = effective_opacity(doc, geometry)
    if geometry == "polygon" and _fill_shows(doc) and eff is not None:
        # A classification or ramp on the fill is a choropleth.
        lo, hi = theme.fill_opacity[
            "choropleth" if c is not None or _ramp(doc, geometry) else "result"
        ]
        if eff < lo - 0.05 or eff > hi + 0.02:
            issues.append(
                make_issue(
                    "opacity_out_of_range",
                    "/symbol/fill/opacity",
                    f"The result fill is drawn at {eff:.2f} opacity. Results read best between "
                    f"{lo:.2f} and {hi:.2f}: the basemap shows through and the colours stay visible.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"opacity": round(eff, 2), "min": lo, "max": hi},
                )
            )

    # The lowest class must stay visible on a light basemap.
    if (
        geometry == "polygon"
        and tone == "light"
        and not imagery
        and colors
        and not _has_outline(doc)
    ):
        eff = effective_opacity(doc, geometry, colors[0])
        drawn = _blend(colors[0], GROUND["light"], eff) if eff is not None else None
        ratio = contrast_ratio(drawn, GROUND["light"]) if drawn is not None else None
        if ratio is not None and ratio < MIN_VISIBLE_CONTRAST:
            issues.append(
                make_issue(
                    "pale_lowest_class",
                    cpath,
                    "The lowest class is almost the colour of the basemap, so it reads as empty. "
                    "Start the palette darker, raise the opacity or give the layer a thin outline.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"contrast": round(ratio, 2)},
                )
            )

    # Class limits that read round.
    if c is not None and c.get("method") != "categories" and c.get("fit") is not True:
        limits = _limits(c)
        manual = c.get("method") == "manual"
        too_fine = [v for v in limits if _decimals(v) > 3]
        unround = (
            []
            if manual or c.get("round") is True
            else [v for v in limits if not is_nice(v) and _sig_digits(v) > 3]
        )
        if too_fine or unround:
            issues.append(
                make_issue(
                    "unrounded_breaks",
                    cpath,
                    "Class limits such as "
                    f"{(too_fine or unround)[0]:g} are hard to read in a legend. "
                    + (
                        "Write round limits (manual classes)."
                        if manual
                        else 'Set "round": true on the classification, or write round limits (manual classes).'
                    ),
                    level="info",
                    codes=HOUSE_CODES,
                    params={"example": (too_fine or unround)[0]},
                )
            )

    # Red to green.
    if _red_to_green(_palette_colors_of(doc, geometry)):
        issues.append(
            make_issue(
                "red_to_green",
                cpath,
                "The palette runs from red to green: readers with colour blindness cannot tell "
                "these colours apart. Say so once in one sentence, offer a safe variant (orange to "
                "blue, PuOr, BrBG) and do not repeat it. If the user keeps it: lightness steps in "
                "order and labelled classes.",
                level="info",
                codes=HOUSE_CODES,
            )
        )

    if c is not None and c.get("method") != "categories":
        field = str(c.get("field"))
        # One class: the legend tells nothing.
        if _class_count(c) == 1:
            issues.append(
                make_issue(
                    "single_class",
                    cpath,
                    f"{layer.name!r} is classified into one class only, so its legend tells "
                    "nothing. Use 3 to 5 classes, or one colour without a classification.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"layer": layer.name},
                )
            )
        # A count on areas of different size reads as their size.
        if geometry == "polygon" and looks_like_count(field):
            issues.append(
                make_issue(
                    "count_on_areas",
                    cpath,
                    f"{layer.name!r} colours its areas by {field!r}, which looks like a count. "
                    "On areas of different size a count reads as their size: a share or a "
                    "density usually answers better. Keep the count only if the user asked "
                    "for it.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"layer": layer.name, "field": field},
                )
            )

    if c is not None and c.get("method") == "categories":
        issues.extend(_category_issues(layer, c, geometry, cpath))
    if c is not None:
        issues.extend(_unlabelled_rest(layer, doc, c, geometry, cpath))

    # The legend heading: words in the user's language, said once.
    if c is not None:
        field = str(c.get("field"))
        raw_title = c.get("title")
        title = raw_title.strip() if isinstance(raw_title, str) else ""
        heading = _legend_title(doc)
        if not title and RAW_NAME.fullmatch(field):
            text = (
                f"The legend of {layer.name!r} is headed by the field name {field!r}. Give "
                f"the classification a title ({cpath}/title): what it shows and its unit, "
                "in the user's language."
            )
        elif title and title in {heading, layer.name}:
            text = (
                f"The legend of {layer.name!r} repeats {title!r}. Say it once: leave out the "
                "heading that repeats the layer name, or name the measure and its unit."
            )
        elif heading and heading == layer.name:
            text = (
                f"The legend heading of {layer.name!r} repeats the layer name. Leave it out "
                "(/legend/title) or name the measure and its unit."
            )
        else:
            text = ""
        if text:
            issues.append(
                make_issue(
                    "legend_title",
                    f"{cpath}/title",
                    text,
                    level="info",
                    codes=HOUSE_CODES,
                    params={"layer": layer.name},
                )
            )
    return issues


def _check_context(layer: MapLayer, theme: MapTheme) -> list[Issue]:
    doc, geometry = layer.document or {}, layer.geometry or ""
    issues: list[Issue] = []
    color = _fixed_color(doc, geometry)
    if color is not None and not is_none(color):
        h, s, v = _hsv(color)
        shows = _fill_shows(doc) if geometry == "polygon" else True
        eff = effective_opacity(doc, geometry, color)
        if (
            shows
            and eff is not None
            and s >= 0.55
            and v >= 0.45
            and eff > theme.context_fill_opacity_max
        ):
            issues.append(
                make_issue(
                    "saturated_context",
                    f"/symbol/{MAIN_PART[geometry]}/color",
                    f"{layer.name!r} is not the result but draws a saturated colour at {eff:.2f} "
                    f"opacity. Context layers read best grey ({theme.context_color}) or as an outline.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"layer": layer.name},
                )
            )
        if (
            geometry == "polygon"
            and _fill_shows(doc)
            and eff is not None
            and eff > theme.context_fill_opacity_max
            and not (s >= 0.55 and v >= 0.45)
        ):
            issues.append(
                make_issue(
                    "opacity_out_of_range",
                    "/symbol/fill/opacity",
                    f"{layer.name!r} is context but its fill is drawn at {eff:.2f} opacity and covers "
                    f"the basemap. Use an outline, or a fill at {theme.context_fill_opacity_max:.2f} or less.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"layer": layer.name, "opacity": round(eff, 2)},
                )
            )
    marker = _part(doc, "point") if geometry == "point" else {}
    iconic = (
        geometry == "point"
        and isinstance(marker.get("icon"), str)
        and not doc.get("render")
    )
    if (
        iconic
        and layer.features is not None
        and layer.features > MANY_ICONS
        and color is not None
    ):
        _, s, v = _hsv(color)
        if s >= 0.55 and v >= 0.45:
            issues.append(
                make_issue(
                    "many_saturated_icons",
                    "/symbol/marker",
                    f"{layer.name!r} draws {layer.features} saturated icons at every zoom. Hide it, show "
                    "small grey dots, or draw the icons only from a close zoom.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"layer": layer.name, "features": layer.features},
                )
            )
    return issues


def _covers(layer: MapLayer, geometry: str) -> bool:
    doc = layer.document or {}
    if not layer.visible or not doc or layer.geometry != geometry:
        return False
    if geometry == "polygon":
        eff = effective_opacity(doc, geometry, _fixed_color(doc, geometry))
        return _fill_shows(doc) and eff is not None and eff >= COVERING_OPACITY
    if geometry == "point":
        many = layer.features is not None and layer.features > MANY_ICONS
        eff = effective_opacity(doc, geometry)
        return many and eff is not None and eff > COVERING_OPACITY
    return False


def _hides(result: MapLayer) -> bool:
    """A polygon result whose fill hides the points and lines drawn under it."""
    return _covers(result, "polygon")


def _map_image(layer: MapLayer) -> bool:
    """A map service or raster layer: a picture drawn on the map, no features."""
    return layer.geometry is None and (layer.document or {}).get("kind") == "raster"


def _hidden_under(
    layer: MapLayer, visible: Sequence[MapLayer], results: Sequence[MapLayer]
) -> list[Issue]:
    """Points or lines drawn under a result whose fill hides them: the
    stations the question is about, moved below the result by mistake."""
    if layer in results and layer.geometry == "polygon" and _hides(layer):
        below = visible[visible.index(layer) + 1 :]
        hidden = [
            lyr
            for lyr in below
            if lyr.geometry in ("point", "line") and lyr not in results
        ]
        pairs = [(lyr, layer) for lyr in hidden[:2]]
    elif layer not in results and layer.geometry in ("point", "line"):
        above = visible[: visible.index(layer)]
        cover = next((r for r in above if r in results and _hides(r)), None)
        pairs = [(layer, cover)] if cover is not None else []
    else:
        pairs = []
    return [
        make_issue(
            "hidden_under_result",
            "/symbol",
            f"{lyr.name!r} lies under the result {result.name!r}, whose fill hides "
            f"it. Move {lyr.name!r} on top (map_update move without after) or hide it.",
            level="warning",
            codes=HOUSE_CODES,
            params={"layer": lyr.name, "result": result.name},
        )
        for lyr, result in pairs
    ]


def _images_hidden_under(layer: MapLayer, visible: Sequence[MapLayer]) -> list[Issue]:
    """A map service or raster drawn under a polygon layer whose fill hides it,
    on any map, plain or with a result: a picture below an opaque fill is never
    seen (live, Landsberg 07.12.2026: the heavy rain hint maps under the
    retention and settlement areas, both in one plain colour)."""
    if layer.geometry != "polygon" or not _covers(layer, "polygon"):
        return []
    below = [lyr for lyr in visible[visible.index(layer) + 1 :] if _map_image(lyr)]
    return [
        make_issue(
            "hidden_under_result",
            "/symbol",
            f"{image.name!r} lies under {layer.name!r}, whose fill hides it. Move "
            f"{image.name!r} on top (map_update move without after), or draw "
            f"{layer.name!r} as an outline or at 0.3 opacity.",
            level="warning",
            codes=HOUSE_CODES,
            params={"layer": image.name, "result": layer.name},
        )
        for image in below[:2]
    ]


def _fills_mixed(
    layer: MapLayer,
    visible: Sequence[MapLayer],
    results: Sequence[MapLayer],
    theme: MapTheme,
) -> list[Issue]:
    """A filled area that is not quiet, drawn under a result's fill: where they
    overlap the two colours mix and neither legend reads (Landsberg 07.12.2026:
    a classified hexagon grid over districts in orange turned brown). Named
    from both layers; two results so stacked are this, not `result_covered`,
    as only one of them can keep its fill."""

    def loud(lower: MapLayer) -> bool:
        # A zoom or by-attribute opacity is no one value: left alone, as above.
        doc = lower.document or {}
        return (
            lower.geometry == "polygon"
            and _fill_shows(doc)
            and effective_opacity(doc, "polygon", _fixed_color(doc, "polygon"))
            is not None
            and not is_quiet(lower, theme)
        )

    if layer.geometry != "polygon" or not _fill_shows(layer.document or {}):
        return []
    pairs: list[tuple[MapLayer, MapLayer]] = []
    if layer in results:
        pairs += [
            (lower, layer)
            for lower in visible[visible.index(layer) + 1 :]
            if loud(lower)
        ][:2]
    if loud(layer):
        top = next(
            (
                r
                for r in visible[: visible.index(layer)]
                if r in results
                and r.geometry == "polygon"
                and _fill_shows(r.document or {})
            ),
            None,
        )
        if top is not None:
            pairs.append((layer, top))
    return [
        make_issue(
            "fills_mixed",
            "/symbol",
            f"{lower.name!r} lies under the result {top.name!r} and is filled too: "
            "where they overlap the colours mix and neither legend reads. Draw "
            f"{lower.name!r} as an outline or hide it.",
            level="warning",
            codes=HOUSE_CODES,
            params={"layer": lower.name, "result": top.name},
        )
        for lower, top in pairs
    ]


def is_quiet(layer: MapLayer, theme: MapTheme | None = None) -> bool:
    """Whether a layer stays in the background: hidden, an outline only, a fill at
    the context opacity or less, or a grey (low saturation) symbol."""
    theme = theme or active_theme()
    doc, geometry = layer.document or {}, layer.geometry or ""
    if not layer.visible or not doc or geometry not in MAIN_PART:
        return True
    if doc.get("kind") == "raster":
        return False
    if is_result(doc, geometry):
        return False
    color = _fixed_color(doc, geometry)
    eff = effective_opacity(doc, geometry, color)
    if geometry == "polygon" and not _fill_shows(doc):
        return True
    if eff is not None and eff <= theme.context_fill_opacity_max:
        return True
    return color is not None and _hsv(color)[1] < 0.25


def house_issues(
    layer_id: int,
    layers: Sequence[MapLayer],
    *,
    basemap_tone: str | None = None,
    imagery: bool = False,
    theme: MapTheme | None = None,
) -> list[Issue]:
    """The house style issues of layer `layer_id` on a map whose `layers` are
    listed in drawing order, top first. A hidden layer, a raster and a layer
    without a style give none; roles are told apart only when the map holds a
    visible result layer (a classification or ramp on the main colour), so a map
    of plain layers is never flagged."""
    theme = theme or active_theme()
    layer = next((lyr for lyr in layers if lyr.id == layer_id), None)
    if (
        layer is None
        or not layer.visible
        or not layer.document
        or layer.geometry not in MAIN_PART
    ):
        return []
    if layer.document.get("kind") == "raster":
        return []
    visible = [lyr for lyr in layers if lyr.visible and lyr.document]
    results = [lyr for lyr in visible if is_result(lyr.document, lyr.geometry)]
    images = _images_hidden_under(layer, visible)
    if not results:
        return images
    if layer in results:
        issues = _check_result(layer, basemap_tone, imagery, theme)
        covering = None
        for other in visible[: visible.index(layer)]:
            if layer.geometry == "polygon" and other in results:
                continue  # two filled results: fills_mixed
            if other.id != layer.id and _covers(other, layer.geometry or ""):
                covering = other
                issues.append(
                    make_issue(
                        "result_covered",
                        "/symbol",
                        f"{other.name!r} lies above the result {layer.name!r} and covers it. Draw "
                        f"{other.name!r} as an outline or at {theme.context_fill_opacity_max:.2f} "
                        "opacity or less, hide it, or move the result up.",
                        level="warning",
                        codes=HOUSE_CODES,
                        params={"layer": other.name, "result": layer.name},
                    )
                )
                break
        others = [lyr for lyr in results if lyr.id != layer.id]
        if others:
            names = ", ".join(repr(lyr.name) for lyr in others[:3])
            issues.append(
                make_issue(
                    "several_results",
                    "/symbol",
                    f"Besides {layer.name!r} the map shows {len(others)} more layer(s) coloured "
                    f"by data ({names}). One result per map reads best: hide the others, or "
                    "draw start points and destinations as small grey dots, unless the user "
                    "wants them compared.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={
                        "layer": layer.name,
                        "others": [lyr.name for lyr in others],
                    },
                )
            )
        busy = [
            lyr
            for lyr in visible
            if lyr.id != layer.id
            and lyr is not covering
            and lyr not in results
            and lyr.geometry == "point"
            and lyr.features is not None
            and lyr.features > MANY_ICONS
            and not is_quiet(lyr, theme)
        ]
        for other in busy[:2]:
            issues.append(
                make_issue(
                    "busy_points",
                    "/symbol",
                    f"{other.name!r} draws {other.features} points that are not small and grey: "
                    f"they compete with the result {layer.name!r}. Hide it, or draw small grey "
                    "dots filtered to the ones the result used.",
                    level="info",
                    codes=HOUSE_CODES,
                    params={"layer": other.name, "features": other.features},
                )
            )
        return [
            *images,
            *_hidden_under(layer, visible, results),
            *_fills_mixed(layer, visible, results, theme),
            *issues,
        ]
    return [
        *images,
        *_hidden_under(layer, visible, results),
        *_fills_mixed(layer, visible, results, theme),
        *_check_context(layer, theme),
    ]
