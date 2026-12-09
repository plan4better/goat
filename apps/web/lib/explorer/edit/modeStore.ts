/**
 * A line mode ("Edit stops", "Edit path"; 26 Nov 2026): the line it edits,
 * as the map needs it to place the pointer along it — the pattern shown,
 * its stops along its shape and the shape's points, and where an edit on it
 * starts — handed from the mode's resolver, which reads it from the
 * snapshot, to the map's layers, which sit outside the Explorer's data (as
 * the selection store hands them the path pointed at). With it, where the
 * reading of it is, for the edit bar's hint (ToolHint).
 */
import type { PatternLine } from "@/lib/explorer/derive/path";
import type { LineScope } from "@/lib/explorer/edit/ops/lineStops";

export interface ModeLine {
  line: PatternLine;
  scope: LineScope;
}

/** Where the line is: read first (the hint says it is being worked out),
 * read again after a change (the map has none meanwhile, the hint is the
 * mode's), read, or not to be read (none: no path to edit). */
export type ModeState = "reading" | "rereading" | "ready" | "none";

let current: ModeLine | null = null;
let state: ModeState = "reading";
const listeners = new Set<() => void>();

export const modeStore = {
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  getSnapshot(): ModeLine | null {
    return current;
  },
  /** Where the reading of it is. */
  getState(): ModeState {
    return state;
  },
  set(next: ModeLine | null, now: ModeState = next ? "ready" : "reading"): void {
    current = next;
    state = now;
    listeners.forEach((l) => l());
  },
};
