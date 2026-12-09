"""GOAT Style documents for the layers tools create (spec 17).

Builders for the looks tools give their results, on top of `goatlib.style`: a
classification the server computes (`classified`), the default of a result
whose value is a number per feature (`numeric_default`), fixed categories
(`categories`), bands of a distance or travel cost (`bands`), and the few
looks tools and bundles always use. Classes of a `classified` style are
filled from the result data by the tool runner
(`BaseToolRunner.computed_style`), like any style the server computes; a
numeric default asks for classes fitted to the data (`fit`), which every
compute fits again with the decimals their labels need (`computed.decimals`);
`with_decimals` gives the tool's other numeric classes a number format in the
run. `fit_classes` fits the count of a numeric classification without `fit`
once, in the run.
"""

import copy
import logging
from typing import Any, Collection

import duckdb

from goatlib.analysis.schemas.aggregate import AggregationAreaType
from goatlib.analysis.schemas.base import FieldStatistic, StatisticOperation
from goatlib.analysis.statistics.columns import quote_identifier
from goatlib.i18n import DEFAULT_LANGUAGE, get_translator, supported_language
from goatlib.style.check import MAIN_COLOR
from goatlib.style.colors import sample_colors
from goatlib.style.compute import Breaks, class_decimals, records_decimals
from goatlib.style.compute import decimals_for as decimals_for
from goatlib.style.context import DataContext
from goatlib.style.data import centred, compute_stats, signed_rows
from goatlib.style.defaults import default_style
from goatlib.style.ids import assign_ids
from goatlib.style.models.classify import NUMERIC_METHODS
from goatlib.style.order import STANDARD_CLASS_COLORS
from goatlib.style.theme import active_theme
from goatlib.utils.column_types import column_types, type_class

logger = logging.getLogger(__name__)

#: CARTO's sequential palettes, which goatlib's palette catalogue does not carry.
EMRLD = ["#d3f2a3", "#97e196", "#6cc08b", "#4c9b82", "#217a79", "#105965", "#074050"]
TEAL = ["#d1eeea", "#a8dbd9", "#85c4c9", "#68abb8", "#4f90a6", "#3b738f", "#2a5674"]
SUNSET = ["#f3e79b", "#fac484", "#f8a07e", "#eb7f86", "#ce6693", "#a059a0", "#5c53a5"]

#: Classes a heatmap-like result is split into.
CLASS_COUNT = 7

#: Features without a value: the grey the style panel gives a new color
#: classification.
NO_DATA_GREY = "#cccccc"


def _part(geometry: str | None) -> str:
    return MAIN_COLOR[geometry or "polygon"].split(".")[0]


def styled(
    geometry: str | None,
    symbol: dict[str, Any] | None = None,
    *,
    seed: str | None = None,
) -> dict[str, Any]:
    """The default style of the geometry with `symbol`'s parts merged over it
    (`False` turns a part off)."""
    doc = default_style(DataContext(kind="vector", geometry=geometry), seed=seed)
    # A tool's polygons draw no outline unless `symbol` gives one, and a result is
    # more opaque than the light fill a new layer starts with.
    if "outline" in doc["symbol"]:
        doc["symbol"]["outline"] = False
    if "fill" in doc["symbol"]:
        doc["symbol"]["fill"]["opacity"] = active_theme().result_fill_opacity
    for part, value in (symbol or {}).items():
        current = doc["symbol"].get(part)
        doc["symbol"][part] = (
            {**current, **value}
            if isinstance(current, dict) and isinstance(value, dict)
            else value
        )
    return doc


#: The outline of a classified or categorized result's markers and outlined
#: areas: a darker shade of each feature's own color (`"auto"`), so a pale
#: class stays readable on a light basemap.
CLASS_OUTLINE = {"color": "auto", "width": 1}


#: The column the heatmaps write each H3 cell's id to.
H3_CELL_COLUMN = "h3_index"


def on_h3_cells(params: Any = None, columns: Collection[str] = ()) -> bool:
    """Whether a tool's result areas are H3 cells rather than polygons of the
    user's. A grid the tool makes itself is told by its parameters: an
    aggregation whose `area_type` is `AggregationAreaType.h3_grid` (the
    heatmaps' results are always H3 cells, so they never ask). Cells that
    arrive as an ordinary layer, a heatmap result an aggregation or a join
    runs onto, are told by the result's `columns`: they hold the heatmaps'
    cell column `H3_CELL_COLUMN`, which an aggregation onto polygons and a
    join copy from that layer. No other column name tells, since the user's
    polygons may carry any."""
    return (
        getattr(params, "area_type", None) == AggregationAreaType.h3_grid
        or H3_CELL_COLUMN in columns
    )


def result_styled(
    geometry: str | None, symbol: dict[str, Any], *, outline_areas: bool = False
) -> dict[str, Any]:
    """The document of a tool's classified or categorized default, before its
    classification (`styled` with `symbol`'s parts), with `CLASS_OUTLINE`
    unless `symbol` gives an outline (`False` draws none): on points always;
    on polygons with `outline_areas`, which a tool passes where its areas are
    the user's own polygons or areas side by side (aggregation onto polygons,
    join, dissolve, Huff, the ÖV-Güteklassen). Not on H3 cells (`on_h3_cells`,
    the heatmaps), whose many small cells an outline clutters, nor on bands of
    a distance or travel cost (`bands`): their palest band lies inside or
    beside a darker one, never alone on the ground, and the outlines draw
    above every fill, so the rings of overlapping bands (a buffer's discs
    around neighbouring points, nested catchment steps) would cross the bands
    drawn on top. Lines take no outline."""
    outlined = geometry == "point" or (geometry == "polygon" and outline_areas)
    if outlined and "outline" not in symbol:
        symbol = {**symbol, "outline": dict(CLASS_OUTLINE)}
    return styled(geometry, symbol)


def classified(
    field: str,
    palette: str | list[str],
    geometry: str | None,
    *,
    method: str = "quantile",
    count: int = CLASS_COUNT,
    symbol: dict[str, Any] | None = None,
    outline_areas: bool = False,
) -> dict[str, Any]:
    """A style whose main color is classified by `field`; the classes are computed
    from the data. The color without a class is the palette's middle, also where
    `symbol` gives the main part other properties. The outline follows
    `result_styled`."""
    part = _part(geometry)
    parts = {**(symbol or {})}
    parts[part] = {"color": sample_colors(palette, 1)[0], **parts.get(part, {})}
    doc = result_styled(geometry, parts, outline_areas=outline_areas)
    doc["classify"] = [
        {"field": field, "method": method, "count": count, "palette": palette}
    ]
    return assign_ids(doc)


def style_title(key: str, language: str | None = None, **values: str) -> str:
    """The legend title `key` of goatlib's translations (`style_titles`) in the
    run's `language`, English for a language they do not hold or none and for
    a title the language's texts lack, the key itself where English lacks it
    too, with each `{name}` replaced by its value. A value (a field name) is
    never translated."""
    path = f"style_titles.{key}"
    run_language = supported_language(language) or DEFAULT_LANGUAGE
    text = (
        get_translator(run_language).resolve_key(path)
        or get_translator(DEFAULT_LANGUAGE).resolve_key(path)
        or key
    )
    for name, value in values.items():
        text = text.replace("{" + name + "}", value)
    return text


def numeric_default(
    field: str,
    palette: str | list[str],
    geometry: str | None,
    title: str,
    *,
    reverse: bool = False,
    unit: str | None = None,
    count: int = CLASS_COUNT,
    symbol: dict[str, Any] | None = None,
    outline_areas: bool = False,
) -> dict[str, Any]:
    """The default of a result whose value is a number per feature: at most
    `count` quantile classes of `field` (`classified`), fitted to the data on
    every compute (`fit`), the ramp turned around with `reverse`, the legend's
    title and unit, and grey for features without a value. The decimals of
    its labels follow the data: every compute records them
    (`computed.decimals`)."""
    doc = classified(
        field,
        palette,
        geometry,
        count=count,
        symbol=symbol,
        outline_areas=outline_areas,
    )
    c = doc["classify"][0]
    c["fit"] = True
    if reverse:
        c["reverse"] = True
    c["title"] = title
    if unit:
        c["unit"] = unit
    c["no_data"] = {_part(geometry): {"color": NO_DATA_GREY}}
    return doc


def statistic_title(
    stat: FieldStatistic, *, area_weighted: bool = False, language: str | None = None
) -> str:
    """The legend title of a statistic: its custom result name as given, else
    the operation and the source field in words, in the run's `language`."""
    if stat.result_name:
        return stat.result_name
    title = style_title(stat.operation.value, language, field=stat.field or "")
    if area_weighted:
        return style_title("area_weighted", language, title=title)
    return title


def result_columns(runner: Any, relation: str) -> dict[str, str] | None:
    """The result's columns with their types, read with the runner's
    connection; None where the result cannot be read."""
    try:
        return column_types(runner.duckdb_con, relation)
    except Exception:  # the caller's default as without the columns
        logger.warning("Reading the result's columns failed", exc_info=True)
        return None


def read_range(
    runner: Any, relation: str, field: str, columns: Collection[str] | None = None
) -> tuple[Any, Any]:
    """The lowest and highest value of `field`, read with the runner's
    connection (and the result's `columns`, read too when not given); (None,
    None) where the result cannot be read, and without a warning where it has
    no such column (the run's style check reports that)."""
    column = quote_identifier(field)
    try:
        if columns is None:
            columns = column_types(runner.duckdb_con, relation)
        if field not in columns:
            return None, None
        low, high = runner.duckdb_con.execute(
            f"SELECT min({column}), max({column}) FROM {relation}"
        ).fetchone()
        return low, high
    except Exception:  # the ramp as it is
        logger.warning("Reading the result's value range failed", exc_info=True)
        return None, None


def read_signed_rows(runner: Any, relation: str, field: str) -> tuple[int, int]:
    """How many rows of `field` lie below 0 and above 0 (`signed_rows`), read
    with the runner's connection; (0, 0) where the result cannot be read."""
    try:
        return signed_rows(runner.duckdb_con, relation, field)
    except Exception:  # the ramp as it is
        logger.warning("Reading the result's signed rows failed", exc_info=True)
        return 0, 0


#: The palette of a statistic whose values lie on both sides of 0: red below,
#: blue above, its middle at 0 (`fit` centres classes on a diverging palette).
SIGNED_PALETTE = "colorbrewer:RdBu"


def statistic_default(
    runner: Any,
    stat: FieldStatistic,
    field: str,
    palette: str | list[str],
    geometry: str | None,
    relation: str,
    *,
    area_weighted: bool = False,
    value_range: tuple[Any, Any] | None = None,
    outline_areas: bool = False,
    columns: Collection[str] | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """The default of a statistics tool: its first statistic's column `field`
    (`numeric_default`) in the tool's sequential palette, turned around where
    the column holds only negative values, so the value farthest from 0 is the
    darkest, and in `SIGNED_PALETTE` where both sides of 0 hold a real share
    of its rows (`centred`; a count never does); with values on both sides but
    no such share, as the side that holds most rows. The column's lowest and highest value are
    `value_range`, read from `relation` when not given. Polygons with
    `outline_areas` take no outline where the result's `columns` show H3
    cells (`on_h3_cells`). The columns are read from `relation` once, where
    either needs them and they are not given. The title is in the run's
    `language`."""
    signed = stat.operation != StatisticOperation.count
    read = signed and value_range is None
    if columns is None and (read or (outline_areas and geometry == "polygon")):
        columns = result_columns(runner, relation)
    if read:
        value_range = read_range(runner, relation, field, columns)
    low, high = value_range if signed and value_range else (None, None)
    reverse = low is not None and low < 0 and high <= 0
    crosses = low is not None and low < 0 < high
    if crosses:
        # Centred only with a real share on both sides; else as the side that
        # holds most rows.
        below, above = read_signed_rows(runner, relation, field)
        reverse = below > above and not centred(below, above)
        crosses = centred(below, above)
    if columns is not None and on_h3_cells(columns=columns):
        outline_areas = False
    return numeric_default(
        field,
        SIGNED_PALETTE if crosses else palette,
        geometry,
        statistic_title(stat, area_weighted=area_weighted, language=language),
        reverse=reverse,
        outline_areas=outline_areas,
    )


def with_decimals(document: dict[str, Any]) -> dict[str, Any]:
    """A computed style with a number format on each numeric classification
    that has classes and no format of its own, and whose decimals the server
    does not record (`records_decimals`: those with `fit` read
    `computed.decimals`, which follows the data): the decimals its classes
    need (`class_decimals`)."""
    classify = document.get("classify")
    if not isinstance(classify, list):
        return document
    out, changed = [], False
    for c in classify:
        if (
            isinstance(c, dict)
            and c.get("method") in NUMERIC_METHODS
            and "format" not in c
            and not records_decimals(c)
        ):
            decimals = class_decimals(c)
            if decimals is not None:
                c = {**c, "format": {"decimals": decimals}}
                changed = True
        out.append(c)
    return _with_classify(document, out) if changed else document


def _asks_for_classes(c: Any) -> bool:
    """A numeric classification with a count and without `fit` (whose classes
    every compute fits to the data). Only the style a tool builds in its run is
    fitted (`BaseToolRunner.computed_style` with `fit`), so this does not tell a
    tool's style from anyone else's."""
    return (
        isinstance(c, dict)
        and c.get("method") in NUMERIC_METHODS
        and isinstance(c.get("field"), str)
        and isinstance(c.get("count"), int)
        and not isinstance(c.get("count"), bool)
        and c.get("fit") is not True
    )


def _classes_drawn(
    con: duckdb.DuckDBPyConnection,
    relation: str,
    c: dict[str, Any],
    counts: tuple[int, ...],
) -> dict[int, tuple[int, int]]:
    """Per count, the classes the shared break code makes that hold a feature
    (from inclusive, to exclusive) and those left empty: the breaks of all
    counts asked for in one `compute_stats` call, the classes counted for all
    of them in one pass over the data."""
    keys = {count: ("breaks", c["field"], c["method"], str(count)) for count in counts}
    stats = compute_stats(con, relation, list(keys.values()))
    breaks: dict[int, tuple[float, ...]] = {}
    for count, key in keys.items():
        found = stats.get(key)
        if isinstance(found, Breaks) and found.min is not None:
            breaks[count] = found.breaks
    if not breaks:
        return {count: (0, 0) for count in counts}
    column = quote_identifier(c["field"])
    held = ", ".join(
        "count(DISTINCT "
        + (" + ".join(f"({column} >= ?)::INTEGER" for _ in b) or "0")
        + ")"
        for b in breaks.values()
    )
    row = con.execute(
        f"SELECT {held} FROM {relation} WHERE {column} IS NOT NULL",
        [v for b in breaks.values() for v in b],
    ).fetchone()
    out = {count: (0, 0) for count in counts}
    for (count, b), holding in zip(breaks.items(), row):
        out[count] = (holding, len(b) + 1 - holding)
    return out


def _fitted_count(
    con: duckdb.DuckDBPyConnection, relation: str, c: dict[str, Any]
) -> int | None:
    """The count the classification stores: the count asked for while the field
    has at least as many distinct values. With fewer, of every count from the
    number of values up to the count asked for the one with the most classes
    holding a feature (`_classes_drawn`), then the one with fewer empty classes,
    then the smaller; 1 when that holds a single class or the field has one value
    or none. Tied values may still leave a class empty, the same on every
    recompute. None where there is nothing to fit: a field that is not a number
    in the data (the checks report it), or no rows, whose classes are computed
    when data arrives."""
    field, wish = c["field"], c["count"]
    if type_class(column_types(con, relation).get(field, "")) not in (
        "integer",
        "number",
    ):
        return None
    column = quote_identifier(field)
    # The distinct values are counted only up to one more than the wish.
    rows, values = con.execute(
        f"""SELECT EXISTS (SELECT 1 FROM {relation}),
                   (SELECT count(*) FROM (
                       SELECT DISTINCT {column} FROM {relation}
                       WHERE {column} IS NOT NULL LIMIT {wish + 1}))"""
    ).fetchone()
    if not rows:
        return None
    if values >= wish:
        return wish
    if values <= 1:
        return 1
    drawn = _classes_drawn(con, relation, c, tuple(range(values, wish + 1)))
    # More classes holding a feature, then fewer empty ones, then the smaller count.
    best = max(drawn, key=lambda k: (drawn[k][0], -drawn[k][1], -k))
    return best if drawn[best][0] > 1 else 1


def fit_classes(
    con: duckdb.DuckDBPyConnection, relation: str, document: dict[str, Any]
) -> dict[str, Any]:
    """The style a tool asks for in its run with the counts of its numeric
    classifications fitted to the result (`_fitted_count`). A classification
    left with one class is left out, so the layer draws in the style's own
    color, unless the field has rows without a value: then it keeps one class,
    and map and legend show those rows as no data beside it."""
    classify = document.get("classify")
    if not isinstance(classify, list) or not any(map(_asks_for_classes, classify)):
        return document
    kept = []
    for c in classify:
        count = _fitted_count(con, relation, c) if _asks_for_classes(c) else None
        if count is None:
            kept.append(c)
        elif count > 1 or _has_rows_without_value(con, relation, c["field"]):
            kept.append({**c, "count": count})
    return _with_classify(document, kept)


def _has_rows_without_value(
    con: duckdb.DuckDBPyConnection, relation: str, field: str
) -> bool:
    column = quote_identifier(field)
    return con.execute(
        f"SELECT EXISTS (SELECT 1 FROM {relation} WHERE {column} IS NULL)"
    ).fetchone()[0]


def _lists_no_data(c: dict[str, Any]) -> bool:
    """Whether a computed classification found features without a value."""
    computed = c.get("computed")
    return isinstance(computed, dict) and computed.get("no_data") is True


def without_single_classes(document: dict[str, Any]) -> dict[str, Any]:
    """A fitted style, once computed, without the numeric classifications whose
    breaks all fell together into one class: the style's own color instead of a
    class list of one. One class beside features without a value stays, so
    the legend lists both."""
    classify = document.get("classify")
    if not isinstance(classify, list):
        return document
    kept = [
        c
        for c in classify
        if not (
            _asks_for_classes(c)
            and len(c.get("classes") or []) == 1
            and not _lists_no_data(c)
        )
    ]
    return document if len(kept) == len(classify) else _with_classify(document, kept)


def _with_classify(document: dict[str, Any], classify: list[Any]) -> dict[str, Any]:
    out = {**document, "classify": classify}
    if not classify:
        del out["classify"]
    return out


def categories(
    field: str,
    values: list[Any],
    palette: str | list[str],
    geometry: str | None,
    *,
    symbol: dict[str, Any] | None = None,
    title: str | None = None,
    reverse: bool = False,
    outline_areas: bool = False,
) -> dict[str, Any]:
    """A style with one class per value of `field`, in the order given, colored
    along the palette (from its end with `reverse`, as the server and the style
    panel color classes of a reversed palette), and the legend's `title` where
    given. The color without a class is the middle class's, also where
    `symbol` gives the main part other properties. The classes are fixed:
    nothing is recomputed. The outline follows `result_styled`."""
    part = _part(geometry)
    colors = sample_colors(palette, len(values), reverse=reverse)
    parts = {**(symbol or {})}
    parts[part] = {
        "color": colors[len(colors) // 2] if colors else None,
        **parts.get(part, {}),
    }
    doc = result_styled(geometry, parts, outline_areas=outline_areas)
    classification: dict[str, Any] = {
        "field": field,
        "method": "categories",
        "classes": [
            {"values": [value], part: {"color": color}}
            for value, color in zip(values, colors)
        ],
    }
    # The palette new classes take in the editor; an inline one holds 2 to 12 colors.
    if isinstance(palette, str) or 2 <= len(palette) <= 12:
        classification["palette"] = palette
        if reverse:
            classification["reverse"] = True
    if title:
        classification["title"] = title
    doc["classify"] = [classification]
    return assign_ids(doc)


def bands(
    field: str,
    steps: list[int],
    palette: str | list[str],
    geometry: str | None,
    title: str,
    unit: str,
    *,
    symbol: dict[str, Any] | None = None,
    reverse: bool = False,
) -> dict[str, Any]:
    """Bands of a distance or travel cost in whole `unit`s: one class per step
    (`categories`, the palette turned around with `reverse`), the legend's
    title and unit, no decimals, and the first step, the smallest, drawn on
    top. Polygon bands take no outline (`result_styled`)."""
    doc = categories(
        field, steps, palette, geometry, symbol=symbol, title=title, reverse=reverse
    )
    c = doc["classify"][0]
    c["unit"] = unit
    c["format"] = {"decimals": 0}
    doc["order"] = {"by": "classes"}
    return doc


#: The house hue of accessibility results (the theme's default topic, light to
#: dark) and the opacity they are drawn with, so the basemap shows through.
CATCHMENT_ORANGE = active_theme().catchment_hue
CATCHMENT_OPACITY = active_theme().catchment_opacity


def catchment_bands(
    field: str,
    steps: list[int],
    geometry: str | None,
    title: str,
    unit: str,
    *,
    symbol: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`bands` in the house orange, the nearest step darkest, at `CATCHMENT_OPACITY`.

    The palette is the orange sampled to one color per step, so the server, which
    reads an inline list on categories as the colors themselves, gives a class
    added later the same colors and the same direction."""
    part = _part(geometry)
    parts = {**(symbol or {})}
    parts[part] = {"opacity": CATCHMENT_OPACITY, **parts.get(part, {})}
    palette = sample_colors(CATCHMENT_ORANGE, len(steps))
    return bands(
        field, steps, palette, geometry, title, unit, symbol=parts, reverse=True
    )


#: A network's bulk: mid grey, so it reads as the backdrop it is and whatever is
#: analysed on top of it keeps the colour. `#717171` is the same neutral the PT
#: service palette uses for "no service", so the two greys in the app are one
#: grey.
BUNDLE_BACKDROP_GREY = "#717171"

#: The part of a network worth picking out of that bulk: the nodes an edge
#: snaps to and splits at, the shapes a stop belongs to. Findable against the
#: grey without being a colour an analysis result would want.
BUNDLE_ACCENT_RED = "#e53935"

#: A halo, so a point stays a point wherever it lands: a grey stop sitting on
#: the red line it serves, or on a basemap the same value as itself, is only
#: separable from what is behind it by an outline. The same white the editor's
#: snapping indicator rings its vertices with.
BUNDLE_POINT_HALO_WHITE = "#ffffff"

#: The symbol of each bundle member, keyed by (bundle type, spec role).
#:
#: A bundle's members are one dataset drawn together, so a colour each (which
#: is what an ordinary upload gets, and reasonably: nothing is known about it)
#: makes a street network arrive as two unrelated layers. Thin and grey is also
#: what a network being *routed on* should look like: present, and not
#: competing with the result drawn over it.
BUNDLE_ROLE_SYMBOLS: dict[tuple[str, str], dict[str, Any]] = {
    # A street network is its edges, with the nodes picked out on top.
    ("street_network", "edges"): {"line": {"color": BUNDLE_BACKDROP_GREY, "width": 2}},
    ("street_network", "nodes"): {
        "marker": {"shape": "circle", "color": BUNDLE_ACCENT_RED, "size": 6}
    },
    # A PT network reads the other way round: the stops are the many, and the
    # shapes are the lines they sit along.
    ("pt_network_gtfs", "stops"): {
        "marker": {"shape": "circle", "color": BUNDLE_BACKDROP_GREY, "size": 8},
        "outline": {"color": BUNDLE_POINT_HALO_WHITE, "width": 2},
    },
    ("pt_network_gtfs", "shape_lines"): {
        "line": {"color": BUNDLE_ACCENT_RED, "width": 3}
    },
}


def bundle_role_style(
    bundle_type: Any, role: Any, geometry: str | None, *, seed: str | None = None
) -> dict[str, Any]:
    """The style a bundle member layer is created with: the role's symbol, or the
    geometry's default style for a role without one."""
    # `getattr(x, "value", x)`: a caller may hold the enum member or the raw
    # string, and `str()` on a `(str, Enum)` gives "BundleTypeName.x".
    key = (
        str(getattr(bundle_type, "value", bundle_type)),
        str(getattr(role, "value", role)),
    )
    if key[0] == "xplan":
        # Imported here: the bundles package imports this module.
        from goatlib.bundles.importers.xplan.styles import xplan_role_style

        doc = xplan_role_style(key[1], geometry, seed=seed)
        if doc is not None:
            return doc
    symbol = BUNDLE_ROLE_SYMBOLS.get(key)
    if symbol is None:
        return default_style(DataContext(kind="vector", geometry=geometry), seed=seed)
    return {"version": "1.0.0", "kind": "vector", "symbol": copy.deepcopy(symbol)}


#: ÖV-Güteklassen: A (best) to F (worst), the standard colours of the field
#: the tool writes (``goatlib.style.order``).
OEV_GUETEKLASSEN_COLORS = STANDARD_CLASS_COLORS["pt_class_label"][1]

#: Classes beyond F darken from F's red towards this.
OEV_GUETEKLASSEN_LAST = "#9e0142"


def _alpha_label(value: int) -> str:
    """A 1-based integer as a label: A, ..., Z, AA, ..."""
    result = ""
    while value > 0:
        value -= 1
        result = chr(65 + value % 26) + result
        value //= 26
    return result


def oev_gueteklassen_style(
    class_count: int = len(OEV_GUETEKLASSEN_COLORS), language: str | None = None
) -> dict[str, Any]:
    """The ÖV-Güteklassen polygons: one class per label, A to F in their
    established colors, later labels in darker reds; the title in the run's
    `language`."""
    labels = [_alpha_label(i) for i in range(1, max(1, class_count) + 1)]
    extra = [label for label in labels if label not in OEV_GUETEKLASSEN_COLORS]
    darker = sample_colors(
        [OEV_GUETEKLASSEN_COLORS["F"], OEV_GUETEKLASSEN_LAST], len(extra) + 1
    )[1:]
    colors = {**OEV_GUETEKLASSEN_COLORS, **dict(zip(extra, darker))}
    return categories(
        "pt_class_label",
        labels,
        [colors[label] for label in labels],
        "polygon",
        title=style_title("pt_class", language),
        outline_areas=True,
    )


#: Station categories I to VII, and 999 for a station without service.
OEV_STATION_NO_SERVICE = 999


def oev_gueteklassen_stations_style(language: str | None = None) -> dict[str, Any]:
    """The stations of an ÖV-Güteklassen run: black, grey without service; the
    title in the run's `language`."""
    values = [*range(1, 8), OEV_STATION_NO_SERVICE]
    colors = ["#000000"] * 7 + [BUNDLE_BACKDROP_GREY]
    return categories(
        "station_category",
        values,
        colors,
        "point",
        # Black markers need no outline to stand out.
        symbol={"marker": {"color": "#000000", "size": 6}, "outline": False},
        title=style_title("station_category", language),
    )


def starting_points_style() -> dict[str, Any]:
    """The starting points of a catchment area: a map pin standing on the point."""
    return {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {
            "marker": {
                "shape": "icon",
                "icon": "goat:foundation-marker",
                "color": "#000000",
                "size": 40,
                "anchor": "bottom",
                "allow_overlap": True,
            }
        },
    }
