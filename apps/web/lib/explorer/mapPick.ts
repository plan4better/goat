/**
 * Whether the Explorer takes a click or a hover at a point of the map, for
 * the map viewer's own handling of GOAT's layers (popups, highlights): the
 * Explorer draws on top of the layers, and what is on top is what a click
 * takes. Set by the Explorer's map layers (ExplorerMapLayers) while it is
 * open; with none set, nothing is the Explorer's.
 */
type Picker = (point: { x: number; y: number }) => boolean;

let picker: Picker | null = null;

export function setExplorerPicker(next: Picker | null): void {
  picker = next;
}

/** The Explorer takes what is at `point`: one of its stops, lines or
 * vehicles, or anything while one of its tools picks on the map. */
export function explorerTakes(point: { x: number; y: number }): boolean {
  return picker ? picker(point) : false;
}

type Px = { x: number; y: number };

/** How much nearer, in pixels, a line must be than another to be the one
 * clicked: within it, both are under the pointer (one track, one street). */
export const NEAREST_TIE_PX = 1;

/** Pixels from `p` to the segment `a` to `b`. */
function toSegment(p: Px, a: Px, b: Px): number {
  const [dx, dy] = [b.x - a.x, b.y - a.y];
  const len = dx * dx + dy * dy;
  const t = len ? Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len)) : 0;
  return Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy));
}

/** Of the lines found around a click (each its id and its drawn parts, in
 * screen pixels), those nearest it: a line's other direction a few metres
 * off falls in the same box at a city's zoom, but is not what was clicked. */
export function nearestLines(p: Px, lines: { id: string; parts: Px[][] }[]): string[] {
  const dist = lines.map((l) => {
    let best = Infinity;
    for (const part of l.parts)
      for (let i = 0; i < part.length; i++)
        best = Math.min(best, toSegment(p, part[i], part[i + 1] ?? part[i]));
    return { id: l.id, best };
  });
  const min = Math.min(...dist.map((d) => d.best));
  return [...new Set(dist.filter((d) => d.best <= min + NEAREST_TIE_PX).map((d) => d.id))];
}
