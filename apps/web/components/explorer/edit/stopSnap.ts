/**
 * The stop a click while picking stops on the map takes (a new line's, a
 * line extended): the nearest stop or platform within SNAP_PX of the
 * pointer, so it need not be aimed at. The same one is ringed while the
 * pointer moves (PickStopLayers), so what a click takes is seen first.
 */
import type { Map as MapLibre } from "maplibre-gl";

import type { EditDraft } from "@/lib/explorer/edit/drafts";

type LonLat = [number, number];

/** The layers drawing stops and platforms (not stations, not entrances). */
const PICK_LAYERS = ["explorer-route-stop", "explorer-stop-dot"];
/** How near the pointer a stop is taken, in pixels. */
export const SNAP_PX = 24;

/** The stops a click while picking would not take, so never snapped to (a
 * nearer one of them would hide the one meant): a new line's last, a line
 * extended's terminus and the stops it already runs on to, the two a stop
 * is added between. */
export function notPickable(draft: EditDraft | null): Set<number> {
  if (draft?.kind === "stop-new") return new Set(draft.platforms ?? []);
  if (draft?.kind === "line-new") return new Set(draft.stops.slice(-1));
  if (draft?.kind === "line-extend") return new Set([draft.stop_idx, ...draft.adds]);
  if (draft?.kind === "line-stop-add") return new Set([draft.a, draft.b]);
  return new Set();
}

/** A station being created: the stops a click on the map adds to it, those
 * in no station yet (the Stop tool's click places it elsewhere). */
export const pickingPlatforms = (draft: EditDraft | null) =>
  draft?.kind === "stop-new" && draft.values.location_type === 1;

export function snapStop(
  map: MapLibre,
  point: { x: number; y: number },
  skip: Set<number> = new Set(),
  px = SNAP_PX,
  /** Only stops in no station (a station's platforms to pick). */
  free = false
): { stop_idx: number; at: LonLat } | null {
  const layers = PICK_LAYERS.filter((l) => map.getLayer(l));
  if (!layers.length) return null;
  let best: { stop_idx: number; at: LonLat; d: number } | null = null;
  const box: [[number, number], [number, number]] = [
    [point.x - px, point.y - px],
    [point.x + px, point.y + px],
  ];
  for (const f of map.queryRenderedFeatures(box, { layers })) {
    if (f.geometry.type !== "Point") continue;
    const kind = f.properties?.kind;
    if (kind !== undefined && kind !== "stop") continue;
    if (skip.has(Number(f.properties?.stop_idx))) continue;
    if (free && f.properties?.in_station !== false) continue;
    const at = f.geometry.coordinates as LonLat;
    const p = map.project(at);
    const d = Math.hypot(p.x - point.x, p.y - point.y);
    if (d <= px && (!best || d < best.d)) best = { stop_idx: Number(f.properties?.stop_idx), at, d };
  }
  return best && { stop_idx: best.stop_idx, at: best.at };
}
