// Polygon parts (spec 3.1, 16): the fill, its pattern as a second fill layer (an image per look,
// lib/style/compile/patternImage.ts), the outline as a line layer. With a height (`extrude`, 3D spec 7.5) the fill is
// one fill-extrusion layer of the same id and the pattern is not drawn.
import type { LayerSpecification } from "maplibre-gl";

import { isNone } from "@/lib/style/colors";
import { cascade, isSet, partUsed, perLayer, setValues } from "@/lib/style/compile/cascade";
import { HIGHLIGHT } from "@/lib/style/compile/constants";
import { DASHES } from "@/lib/style/compile/constants";
import { derivedValue } from "@/lib/style/compile/derived";
import { colorText, concat, everyZoom, numberText } from "@/lib/style/compile/imageNames";
import {
  ACTIVE,
  type PartContext,
  always,
  drawsNothing,
  highlightColor,
  highlightWidth,
  isOutput,
  layerBlend,
  layerOpacity,
  makeLayer,
  put,
  ruleInputs,
  volumeLook,
} from "@/lib/style/compile/parts";
import { NO_PATTERN_IMAGE, PATTERN_IMAGE } from "@/lib/style/compile/patternImage";
import {
  type Expr,
  type Value,
  combine,
  fold,
  isZoomed,
  toProperty,
  valueAt,
} from "@/lib/style/compile/values";
import { DEFAULTS } from "@/lib/style/generated/defaults";
import { SCENE_DEFAULTS } from "@/lib/style/generated/scene";
import { type JsonObject, deepEqual, isObject } from "@/lib/style/json";

export const dashArray = (name: unknown) => ["literal", DASHES[name as string] ?? DASHES.solid];

/** Whether the style raises features: an H3 render by its `extrude`, other styles by any record's `extrude` part. */
export function extrudes(style: JsonObject): boolean {
  const render = isObject(style.render) ? style.render : null;
  if (render?.type === "h3") return isObject(render.extrude);
  return partUsed(style, "extrude");
}

/** The height part's zoom range: outside it the volumes stand at height 0. */
function heightGate(style: JsonObject, value: Value): Value {
  const symbol = isObject(style.symbol) ? style.symbol : {};
  const part = isObject(symbol.extrude) ? symbol.extrude : {};
  const min = typeof part.min_zoom === "number" && part.min_zoom > 0 ? part.min_zoom : null;
  const max = typeof part.max_zoom === "number" && part.max_zoom < 24 ? part.max_zoom : null;
  if (min === null && max === null) return value;
  const stops: Array<[number, Expr]> = [[0, min === null ? 1 : 0]];
  if (min !== null) stops.push([min, 1]);
  if (max !== null) stops.push([max, 0]);
  const gate: Value = { interpolate: "step", stops, kind: "number" };
  return combine([value, gate], ([v, g]) => ["*", v, g], { kind: "number" });
}

/** Raw fields count storeys of 3 m with `unit: "storeys"`; fixed values, zoom stops and ranges are metres. */
const rawHeight = (style: JsonObject) =>
  perLayer(style, "extrude.unit") === "storeys"
    ? (get: Expr): Expr => ["*", get, SCENE_DEFAULTS.storey_height]
    : undefined;

/**
 * The height of every feature in metres (3D spec 5.3, 7.5): the `extrude.height` cascade, 10 m where the part is on
 * without a height, 0 where it is off or the field has no value; raw fields count storeys with `unit: "storeys"`.
 */
export function heightValue(ctx: PartContext): Value {
  const { style } = ctx;
  const symbol = isObject(style.symbol) ? style.symbol : {};
  const part = symbol.extrude;
  const unset = isObject(part) && (part.height === undefined || part.height === null);
  const height = cascade(style, "extrude.height", {
    fields: ctx.fields,
    kind: "number",
    fallback: unset ? DEFAULTS["extrude.height"] : 0,
    raw: rawHeight(style),
  });
  return heightGate(style, height);
}

/** The fill as volumes: colour, height, base under the height, each feature at its own opacity (3D spec 7.5). */
function extrusionLayer(ctx: PartContext, fillColor: Value): LayerSpecification {
  const { style } = ctx;
  const height = heightValue(ctx);
  const raw = rawHeight(style);
  const base = combine(
    [cascade(style, "extrude.base", { fields: ctx.fields, kind: "number", raw }), height],
    ([b, h]) => (b === 0 ? 0 : ["min", b, h]),
    { kind: "number" }
  );
  // A record whose fill is a fixed None (spec 4.6), off, or at a fixed opacity of 0 leaves the volumes through a
  // filter: MapLibre's hover and clicks take a volume at its full height whatever its opacity.
  const none = cascade(style, "fill.color", { fields: ctx.fields, map: (v) => isNone(v) });
  const noneDrop = droppedFilter(none);
  // The volumes' alpha leaves out the None colors where the filter takes off all of them (no None changes with zoom).
  const noneAll =
    noneDrop !== undefined &&
    (!isZoomed(none) ||
      none.stops.every(([, e]) => deepEqual(noneOutputs(e), noneOutputs(none.stops[0][1]))));
  const zeroDrop = droppedFilter(cascade(style, "fill.opacity", { fields: ctx.fields, map: (v) => v === 0 }));
  const filters = [noneDrop, zeroDrop].filter((f) => f !== undefined);
  const filter = filters.length > 1 ? ["all", ...filters] : filters[0];
  // The fill opacity as the flat fill cascades it; the fill color's alpha goes into it.
  const opacity = cascade(style, "fill.opacity", { fields: ctx.fields });
  const look = volumeLook(ctx, opacity, fillColor, noneAll);
  const paint: Record<string, unknown> = {};
  put(paint, "fill-extrusion-color", highlightColor(ctx, look.color), ctx, "fill.color");
  paint["fill-extrusion-height"] = toProperty(height);
  const baseProperty = toProperty(base);
  if (baseProperty !== 0) paint["fill-extrusion-base"] = baseProperty;
  paint["fill-extrusion-opacity"] = toProperty(look.opacity);
  return makeLayer(ctx, "fill", "fill-extrusion", "fill", {}, paint, "default", {
    ordered: false,
    ...(filter ? { filter } : {}),
  });
}

/** The filter that takes off the records `drops` says (a cascade with each fixed value turned into whether it drops its
 * features); by zoom, those that drop their features at every stop; none where no record drops its features. */
function droppedFilter(drops: Value): Expr | undefined {
  return noneFilter(
    isZoomed(drops) ? atEveryStop(drops.stops.map(([, e]) => noneOutputs(e))) : noneOutputs(drops.expr)
  );
}

/** Stop expressions of one cascade (the same case, match or step at each stop) as one: an output is true where it is
 * true at every stop. */
function atEveryStop(stops: Expr[]): Expr {
  const [first] = stops;
  if (stops.every((e) => typeof e === "boolean")) return stops.every((e) => e === true);
  if (
    !Array.isArray(first) ||
    !stops.every((e) => Array.isArray(e) && e.length === first.length && e[0] === first[0])
  )
    return false;
  return first.map((e, i) => (isOutput(first, i) ? atEveryStop(stops.map((s) => (s as Expr[])[i])) : e));
}

/** `expr` (a cascade with each fixed value turned into whether it drops its features: a fill color into whether it is
 * None) with every output that is no fixed value (one read from a field, a palette or range over one) turned into
 * `false`. */
function noneOutputs(expr: Expr): Expr {
  if (typeof expr === "boolean") return expr;
  if (!Array.isArray(expr) || !["case", "match", "step"].includes(expr[0] as string)) return false;
  return expr.map((e, i) => (isOutput(expr, i) ? noneOutputs(e) : e));
}

/** Whether some output of `none` drops its features. */
const anyNone = (none: Expr): boolean =>
  none === true || (Array.isArray(none) && none.some((e, i) => isOutput(none, i) && anyNone(e)));

/** The filter that keeps the features `none` (whether a feature is dropped) says are drawn; none where all are. */
const noneFilter = (none: Expr): Expr | undefined => (anyNone(none) ? ["!", none] : undefined);

/** How far before a position's zoom stop the offset of a blending width jumps to the new side. */
const SIDE_CHANGE = 0.001;

/** The offset of an outline at its position: half its width into the polygon, out of it, or none on the edge. A
 * position by zoom changes side at its stops while a width by zoom blends between its own: the offset then follows the
 * width's curve, with a stop at every stop of either and one just before each side change, so it stays half the drawn
 * width at every zoom. */
function outlineOffset(position: Value, width: Value): Value {
  const half = (w: Expr): Expr => ["/", w, 2];
  const at = ([p, w]: Expr[]): Expr =>
    p === "inside"
      ? half(w)
      : p === "outside"
        ? ["-", 0, half(w)]
        : typeof p === "string"
          ? 0
          : ["match", p, "inside", half(w), "outside", ["-", 0, half(w)], 0];
  if (!isZoomed(position) || !isZoomed(width) || width.interpolate === "step")
    return combine([position, width], at, { kind: "number" });
  const changes = position.stops.slice(1).map(([z]) => z - SIDE_CHANGE);
  const zooms = [...new Set([...position.stops.map(([z]) => z), ...changes, ...width.stops.map(([z]) => z)])];
  return {
    interpolate: width.interpolate,
    stops: zooms
      .sort((a, b) => a - b)
      .map((z) => [z, fold(at([valueAt(position, z), valueAt(width, z)]))] as [number, Expr]),
    kind: "number",
  };
}

export function polygonLayers(ctx: PartContext): LayerSpecification[] {
  const { style } = ctx;
  const c = { fields: ctx.fields };
  const layers: LayerSpecification[] = [];
  const opacity = layerOpacity(ctx);
  const blend = layerBlend(style);
  const fillColor = cascade(style, "fill.color", c);
  const derived = { geometry: "polygon" as const, fields: ctx.fields, inputs: ruleInputs(ctx) };
  // A fill that is None for all draws no layer (spec 4.6); its pattern still draws, unless its color is None too.
  const filled = !drawsNothing(fillColor);

  if (extrudes(style)) {
    // A fill off or at opacity 0 for every feature draws no volumes, as one that is None for all.
    if (filled && !always(cascade(style, "fill.opacity", c), 0)) layers.push(extrusionLayer(ctx, fillColor));
  } else if (partUsed(style, "fill", "polygon")) {
    if (filled) {
      const fillOpacity = cascade(style, "fill.opacity", c);
      const paint: Record<string, unknown> = {};
      put(paint, "fill-color", fillColor, ctx, "fill.color");
      put(paint, "fill-opacity", fillOpacity, ctx, "fill.opacity");
      if (opacity) paint["fill-layer-opacity"] = toProperty(opacity);
      if (blend) paint["fill-layer-blend"] = blend;
      layers.push(makeLayer(ctx, "fill", "fill", "fill", {}, paint));
    }

    const patterns = setValues(style, "fill.pattern").filter(
      (p): p is string => typeof p === "string" && p !== "none"
    );
    const patternColor = patterns.length ? derivedValue(style, "fill.pattern_color", derived) : null;
    if (patternColor && !drawsNothing(patternColor)) {
      const shown = cascade(style, "fill.pattern", { ...c, map: (n) => (n === "none" ? 0 : 1) });
      // The image's name carries the look, feature by feature and stop by stop; lines in the fill color by default.
      const name = combine(
        [
          cascade(style, "fill.pattern", c),
          cascade(style, "fill.pattern_spacing", c),
          cascade(style, "fill.pattern_width", c),
          everyZoom(patternColor),
        ],
        ([kind, spacing, width, color]) => {
          if (kind === "none") return NO_PATTERN_IMAGE;
          const image = concat([
            PATTERN_IMAGE,
            kind,
            "|",
            numberText(spacing),
            "|",
            numberText(width),
            "|",
            colorText(color),
          ]);
          return typeof kind === "string" ? image : ["case", ["==", kind, "none"], NO_PATTERN_IMAGE, image];
        },
        { step: true, kind: "choice" }
      );
      const pattern: Record<string, unknown> = { "fill-pattern": toProperty(name) };
      // The pattern draws at full opacity whatever the fill's (spec 3.1); "none" leaves a feature without one.
      put(pattern, "fill-opacity", shown, ctx);
      if (opacity) pattern["fill-layer-opacity"] = toProperty(opacity);
      if (blend) pattern["fill-layer-blend"] = blend;
      layers.push(makeLayer(ctx, "pattern", "fill", "fill", {}, pattern));
    }
  }

  const color = partUsed(style, "outline", "polygon") ? derivedValue(style, "outline.color", derived) : null;
  // An outline that is None for all draws as one switched off.
  if (color && !drawsNothing(color)) {
    const paint: Record<string, unknown> = {};
    put(paint, "line-color", highlightColor(ctx, color), ctx, "outline.color");
    const width = cascade(style, "outline.width", c);
    put(paint, "line-width", highlightWidth(ctx, width), ctx, "outline.width");
    put(paint, "line-opacity", cascade(style, "outline.opacity", c), ctx, "outline.opacity");
    // Inside or outside: the line moves by half its width; MapLibre insets a polygon's ring by a positive offset.
    if (setValues(style, "outline.position").some((p) => p === "inside" || p === "outside"))
      put(paint, "line-offset", outlineOffset(cascade(style, "outline.position", c), width), ctx);
    if (isSet(style, "outline.dash"))
      paint["line-dasharray"] = toProperty(cascade(style, "outline.dash", { ...c, map: dashArray }));
    if (opacity) paint["line-layer-opacity"] = toProperty(opacity);
    if (blend) paint["line-layer-blend"] = blend;
    layers.push(makeLayer(ctx, "outline", "line", "outline", {}, paint));
  } else if (ctx.input.highlight) {
    // Without an outline, the active feature still gets GOAT's highlight edge, drawn as on every layer: no blend.
    const paint = {
      "line-color": HIGHLIGHT.color,
      "line-width": HIGHLIGHT.width,
      "line-opacity": ["case", ACTIVE, 1, 0],
    };
    layers.push(makeLayer(ctx, "outline", "line", "outline", {}, paint));
  }
  return layers;
}
