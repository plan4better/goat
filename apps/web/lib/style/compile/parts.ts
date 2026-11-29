// What every part compiler shares: the layer factory (source, filter, zooms), the rule for writing a property, the
// layer opacity and blend.
import type { LayerSpecification } from "maplibre-gl";

import { alphaOf, isNone, opaque } from "@/lib/style/colors";
import { featureFilter, isSet } from "@/lib/style/compile/cascade";
import { HIGHLIGHT } from "@/lib/style/compile/constants";
import type { RuleInputs } from "@/lib/style/compile/derived";
import type { ImageCollector } from "@/lib/style/compile/images";
import type { CompileInput, CompiledLayer, FieldType, Geometry } from "@/lib/style/compile/types";
import { type Expr, type Value, combine, fromForm, isZoomed, toProperty } from "@/lib/style/compile/values";
import { type JsonObject, deepEqual, isObject } from "@/lib/style/json";

export interface PartContext {
  id: string;
  sourceId: string;
  /** Vector tiles name a source layer; GeoJSON sources do not. */
  vectorSource: boolean;
  style: JsonObject;
  geometry: Geometry;
  fields?: Record<string, FieldType>;
  filter?: Expr;
  /** `*-sort-key` values (spec 7.1): for circles, fills and lines higher keys draw on top; symbols place lower first. */
  sortKey?: { draw: Expr; symbol: Expr };
  images: ImageCollector;
  out: CompiledLayer;
  input: CompileInput;
  /** The marker icon when it is not the cascade's (a cluster drawn like its points takes the icon of the category it
   * mostly holds): the icons it can pick, and its expression with each icon `map`ped, `fallback` where the base sets
   * none. */
  icon?: { refs: string[]; pick: (map: (ref: string) => Expr, fallback: Expr) => Expr };
  /** The marker color when it is not the cascade's (a cluster drawn like its points takes the color of the category it
   * mostly holds), with each color `map`ped. */
  color?: (map: (color: unknown) => Expr) => Expr;
  /** The context draws the clusters (spec 8.2): its label is the cluster's number, its colors are a cluster symbol's. */
  cluster?: boolean;
}

/** MapLibre's own defaults: a property equal to one of these that no record sets is left out. */
const MAPLIBRE_DEFAULTS: Record<string, unknown> = {
  "fill-opacity": 1,
  "line-opacity": 1,
  "line-width": 1,
  "line-offset": 0,
  "line-blur": 0,
  "line-cap": "butt",
  "circle-opacity": 1,
  "circle-stroke-opacity": 1,
  "icon-opacity": 1,
  "icon-rotate": 0,
  "text-opacity": 1,
  "text-max-width": 10,
  "text-transform": "none",
  "text-letter-spacing": 0,
  "text-line-height": 1.2,
  "heatmap-intensity": 1,
  "heatmap-opacity": 1,
  "heatmap-weight": 1,
};

/** Writes `key` unless no record sets `path` and the value is MapLibre's default anyway. */
export function put(
  target: Record<string, unknown>,
  key: string,
  value: Value | Expr,
  ctx: PartContext,
  path?: string
): void {
  const property =
    isObject(value) && ("expr" in value || "stops" in value) ? toProperty(value as Value) : value;
  if (
    key in MAPLIBRE_DEFAULTS &&
    deepEqual(property, MAPLIBRE_DEFAULTS[key]) &&
    !(path && isSet(ctx.style, path))
  )
    return;
  target[key] = property;
}

/** What the rules of derived colors read besides the followed color: the basemap's tone, light where none is given. */
export const ruleInputs = (ctx: PartContext): RuleInputs => ({ tone: ctx.input.tone ?? "light" });

/** The active or hovered feature (spec 16 "highlight"). */
export const ACTIVE: Expr = [
  "any",
  ["boolean", ["feature-state", "active"], false],
  ["boolean", ["feature-state", "hover"], false],
];

/** A color that turns into GOAT's highlight color on the active feature, at every zoom stop. */
export const highlightColor = (ctx: PartContext, value: Value): Value =>
  ctx.input.highlight
    ? combine([value], ([v]) => ["case", ACTIVE, HIGHLIGHT.color, v], { kind: "color" })
    : value;

/** A width at least GOAT's highlight width on the active feature, at every zoom stop. */
export const highlightWidth = (ctx: PartContext, value: Value): Value =>
  ctx.input.highlight
    ? combine([value], ([v]) => ["case", ACTIVE, ["max", v, HIGHLIGHT.width], v], { kind: "number" })
    : value;

/** Whether a value is `expr` for every feature at every zoom. */
export const always = (value: Value, expr: Expr) => !isZoomed(value) && value.expr === expr;

/** Whether a color is one color at alpha 0 ("None", spec 4.6) for every feature at every zoom: its part gets no layer,
 * so it takes no clicks. A color that varies draws nothing through its alpha where it is None. */
export const drawsNothing = (color: Value): boolean => !isZoomed(color) && isNone(color.expr);

/** `filled` where a feature's marker has its fill (`marker.fill`), `hollow` where it has none. */
export function byFill(fill: Value, filled: Value, hollow: Value, kind: "number" | "color"): Value {
  return combine(
    [fill, filled, hollow],
    ([f, a, b]) => (f === true ? a : f === false ? b : ["case", ["==", f, false], b, a]),
    { kind }
  );
}

/** A part opacity times the layer opacity, for layers without a layer opacity of their own (spec 4.6). */
export function withLayerOpacity(ctx: PartContext, opacity: Value): Value {
  const layer = layerOpacity(ctx);
  return layer ? combine([opacity, layer], ([a, b]) => ["*", a, b], { kind: "number" }) : opacity;
}

/** Whether the `i`th item of a match, case or step is one of its outputs. */
export function isOutput(expr: Expr[], i: number): boolean {
  const last = expr.length - 1;
  if (expr[0] === "case") return i >= 2 && (i % 2 === 0 || i === last);
  if (expr[0] === "match") return i >= 3 && (i % 2 === 1 || i === last);
  if (expr[0] === "step") return i >= 2 && i % 2 === 0;
  return false;
}

const INTERPOLATIONS = ["interpolate", "interpolate-lab", "interpolate-hcl"];

/** The one number all `outputs` are (those at alpha 0 aside where `noneDropped`), else undefined. */
function oneAlpha(outputs: Expr[], noneDropped: boolean): number | undefined {
  const kept = noneDropped ? outputs.filter((o) => o !== 0) : outputs;
  if (!kept.length) return noneDropped ? 0 : undefined;
  return kept.every((o) => typeof o === "number" && o === kept[0]) ? (kept[0] as number) : undefined;
}

/**
 * The alpha (0 to 1) of every color `color` gives: a fixed color's own, each output of a case, match or step, each stop
 * of an interpolation (whose alpha MapLibre interpolates linearly in every color space), any other color (one read
 * from a field) as MapLibre reads it. One number where all agree; with `noneDropped` the outputs at alpha 0 (fixed None
 * colors, whose features a filter takes off the layer) do not count.
 */
function alphaExpr(color: Expr, noneDropped: boolean): Expr {
  if (!Array.isArray(color)) {
    const alpha = alphaOf(color);
    return alpha === undefined ? 1 : alpha / 255;
  }
  const [op] = color;
  if (op === "case" || op === "match" || op === "step") {
    const mapped = color.map((e, i) => (isOutput(color, i) ? alphaExpr(e, noneDropped) : e));
    return (
      oneAlpha(
        mapped.filter((_, i) => isOutput(color, i)),
        noneDropped
      ) ?? mapped
    );
  }
  if (INTERPOLATIONS.includes(op as string)) {
    const stops = color.slice(3).map((e, i) => (i % 2 === 1 ? alphaExpr(e, false) : e));
    return (
      oneAlpha(
        stops.filter((_, i) => i % 2 === 1),
        false
      ) ?? ["interpolate", color[1], color[2], ...stops]
    );
  }
  return ["at", 3, ["to-rgba", color]];
}

/** `color` with every color it gives opaque: a fixed color without its alpha, each output of a case, match or step and
 * each stop of an interpolation likewise, any other color (one read from a field) rebuilt from its red, green and blue. */
function opaqueExpr(color: Expr): Expr {
  if (!Array.isArray(color)) {
    const alpha = alphaOf(color);
    return alpha !== undefined && alpha < 255 ? opaque(color as string) : color;
  }
  const [op] = color;
  if (op === "case" || op === "match" || op === "step")
    return color.map((e, i) => (isOutput(color, i) ? opaqueExpr(e) : e));
  if (INTERPOLATIONS.includes(op as string))
    return [...color.slice(0, 3), ...color.slice(3).map((e, i) => (i % 2 === 1 ? opaqueExpr(e) : e))];
  const channel = (i: number): Expr => ["at", i, ["var", "rgba"]];
  return ["let", "rgba", ["to-rgba", color], ["rgb", channel(0), channel(1), channel(2)]];
}

/**
 * The color and opacity of volumes (fill-extrusion). MapLibre draws an extrusion's color without its alpha, and a color
 * with an alpha darker (its red, green and blue premultiplied by it): the color is drawn opaque and its alpha goes into
 * the opacity, per feature the layer opacity x `opacity` x the alpha of `color`, the transparency a flat fill of that
 * color and opacity draws (3D spec 7.5). Where every feature's color is opaque both are as given (the opacity times the
 * layer's). `noneDropped`: a filter takes the features whose color is a fixed None off the layer.
 */
export function volumeLook(
  ctx: PartContext,
  opacity: Value,
  color: Value,
  noneDropped = false
): { color: Value; opacity: Value } {
  const alpha = combine([color], ([c]) => alphaExpr(c, noneDropped), { kind: "number" });
  const steady =
    isZoomed(alpha) && alpha.stops.every(([, a]) => deepEqual(a, alpha.stops[0][1]))
      ? { expr: alpha.stops[0][1] }
      : alpha;
  if (!isZoomed(steady) && steady.expr === 1) return { color, opacity: withLayerOpacity(ctx, opacity) };
  const layer = layerOpacity(ctx);
  // An alpha by zoom beside another factor by zoom: their product at every stop of any of them, linear between.
  const factors = [opacity, steady, ...(layer ? [layer] : [])];
  return {
    color: combine([color], ([c]) => opaqueExpr(c), { kind: "color" }),
    opacity:
      isZoomed(steady) && factors.filter(isZoomed).length > 1
        ? combine(factors, (f) => ["*", ...f], { kind: "number" })
        : withLayerOpacity(
            ctx,
            combine([opacity, steady], ([o, a]) => ["*", o, a], { kind: "number" })
          ),
  };
}

/** The layer opacity when the style sets one other than 1 (spec 4.6). */
export function layerOpacity(ctx: PartContext): Value | null {
  if (ctx.style.opacity === undefined || ctx.style.opacity === 1) return null;
  return fromForm(ctx.style.opacity, "number", 1);
}

/** The blends other than `normal`, which MapLibre's `*-layer-blend` takes as they are named (spec 4.7). */
const BLENDS: readonly unknown[] = [
  "darken",
  "multiply",
  "color-burn",
  "lighten",
  "screen",
  "color-dodge",
  "plus-lighter",
  "overlay",
  "soft-light",
  "hard-light",
  "difference",
  "exclusion",
  "hue",
  "saturation",
  "color",
  "luminosity",
];

/** The style's blend when it is one other than `normal` (spec 4.7): the `*-layer-blend` of its fill, line and raster
 * layers that draw its own look; null writes nothing. Takes the whole style, vector or raster. */
export function layerBlend(style: JsonObject): string | null {
  return BLENDS.includes(style.blend) ? (style.blend as string) : null;
}

function zooms(ctx: PartContext, part: string): { minzoom?: number; maxzoom?: number } {
  const symbol = isObject(ctx.style.symbol) ? ctx.style.symbol : {};
  const node = isObject(symbol[part]) ? symbol[part] : {};
  const num = (v: unknown, d: number) => (typeof v === "number" ? v : d);
  const min = Math.max(num(ctx.style.min_zoom, 0), num(node.min_zoom, 0));
  const max = Math.min(num(ctx.style.max_zoom, 24), num(node.max_zoom, 24));
  return { ...(min > 0 ? { minzoom: min } : {}), ...(max < 24 ? { maxzoom: max } : {}) };
}

/** A kind of geoapi's decoration points (spec 15): a line's start, end or center. */
export type Decoration = "start" | "end" | "center";

const DECORATIONS: readonly Decoration[] = ["start", "end", "center"];

/** The kinds of decoration points each layer on them draws on. */
const decorated = new WeakMap<object, Decoration[]>();

/** `layer` draws on the decoration points of `kinds`: the tile URL asks for them (spec 15). */
export function onDecorations<T extends LayerSpecification>(
  ctx: PartContext,
  kinds: Decoration[],
  layer: T
): T {
  // GeoJSON features are the lines themselves.
  if (!ctx.vectorSource) return layer;
  const all = new Set([...(ctx.out.tileParams.decorations ?? []), ...kinds]);
  ctx.out.tileParams.decorations = DECORATIONS.filter((k) => all.has(k));
  decorated.set(layer, kinds);
  return layer;
}

/** Where the tiles carry decoration points of more kinds than a layer draws on, the layer keeps to its own (spec 16). */
export function keepDecorations(out: CompiledLayer): void {
  const all = out.tileParams.decorations ?? [];
  for (const layer of out.layers) {
    const kinds = decorated.get(layer);
    if (!kinds || all.every((k) => kinds.includes(k))) continue;
    const own: Expr = ["match", ["get", "_decoration"], kinds, true, false];
    const target = layer as { filter?: unknown };
    target.filter = target.filter === undefined ? own : ["all", target.filter, own];
  }
}

/** One MapLibre layer of a part: `${id}-${suffix}` on the layer's source, with the feature filter and zooms. */
export function makeLayer(
  ctx: PartContext,
  suffix: string,
  type: LayerSpecification["type"],
  part: string,
  layout: Record<string, unknown>,
  paint: Record<string, unknown>,
  sourceLayer = "default",
  opts: { filter?: Expr; ordered?: boolean } = {}
): LayerSpecification {
  const layer: Record<string, unknown> = { id: `${ctx.id}-${suffix}`, type, source: ctx.sourceId };
  if (ctx.vectorSource) layer["source-layer"] = sourceLayer;
  const filters = [ctx.filter, featureFilter(ctx.style, { fields: ctx.fields }, part), opts.filter].filter(
    (f) => f !== undefined
  );
  if (filters.length) layer.filter = filters.length === 1 ? filters[0] : ["all", ...filters];
  Object.assign(layer, zooms(ctx, part));
  const ordered =
    ctx.sortKey && opts.ordered !== false && type !== "raster" && type !== "heatmap"
      ? { ...layout, [`${type}-sort-key`]: type === "symbol" ? ctx.sortKey.symbol : ctx.sortKey.draw }
      : layout;
  if (Object.keys(ordered).length) layer.layout = ordered;
  layer.paint = paint;
  return layer as unknown as LayerSpecification;
}
