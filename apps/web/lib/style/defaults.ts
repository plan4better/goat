// The document a layer gets when it has none (goatlib's `default_style`, spec 18): a marker, a line or a fill with a
// thin outline in a darker shade of it, in GOAT's calm focus orange. The web needs it only where a result arrives
// without its style; goatlib picks the color from a calm palette by layer id and starts a layer of many points as
// small muted circles, which only matters for stored layers.
import type { Geometry } from "@/lib/style/compile/types";
import type { LayerStyle } from "@/lib/style/generated/types";
import { STYLE_VERSION } from "@/lib/style/version";

/** The focus color of a new layer, the first of goatlib's DEFAULT_COLORS (house style). */
export const DEFAULT_LAYER_COLOR = "#d3a174";
const COLOR = DEFAULT_LAYER_COLOR;

/** A new polygon layer's outline, a darker shade of its fill at 1 px; also what the panel's Outline switch starts
 * with. */
export const DEFAULT_OUTLINE: Readonly<{ color: string; width: number }> = { color: "auto", width: 1 };

export function defaultStyle(geometry: Geometry | undefined): LayerStyle {
  const symbol =
    geometry === "point"
      ? { marker: { shape: "circle", color: COLOR, size: 6 } }
      : geometry === "line"
        ? { line: { color: COLOR, width: 1.5 } }
        : { fill: { color: COLOR, opacity: 0.5 }, outline: { ...DEFAULT_OUTLINE } };
  return { version: STYLE_VERSION, kind: "vector", symbol } as LayerStyle;
}
