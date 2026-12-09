/**
 * The Explorer's one-off tips (decided 9 Dec 2026): a bubble the first time
 * a part of it shows, pointing at it (ExplorerTips), never again once
 * dismissed. For what is not plain from the part itself: above all the
 * edits found only a few steps in (a line extended from its first or last
 * stop, a stop added between two, a path dragged), then how a figure is
 * worked out, what an edit reaches and what saving does; and playback,
 * first, the network's vehicles run through the day. The search or a
 * line's tabs need none. Each points at the element marked `data-tip="<id>"`; the list
 * is in the order they are offered when several could show at once. Seen
 * ones are kept in this browser; "Show tips again" (the Explorer's settings)
 * forgets them.
 */
import type { PopperPlacementType } from "@mui/material";

export interface Tip {
  id: string;
  placement: PopperPlacementType;
}

export const TIPS: Tip[] = [
  { id: "explorer-play", placement: "top-start" },
  { id: "explorer-cost", placement: "right" },
  // The bars are wide: under their middle, the pointer straight out.
  { id: "explorer-edit-tools", placement: "bottom" },
  { id: "explorer-line-actions", placement: "bottom" },
  { id: "explorer-line-mode-stops", placement: "bottom" },
  { id: "explorer-line-mode-path", placement: "bottom" },
  { id: "explorer-apply", placement: "left" },
  { id: "explorer-edits", placement: "bottom" },
  // In a dialog, beside its top: the content scrolls, the tip stays.
  { id: "explorer-scheduler", placement: "right-start" },
  { id: "explorer-service-patterns", placement: "right-start" },
];

/** A tip's text keys: `explorer_tip_<id>_title` and `_body`. */
export const tipKey = (id: string, part: "title" | "body") =>
  `explorer_tip_${id.replace(/^explorer-/, "").replace(/-/g, "_")}_${part}`;

const KEY = "goat.explorer.tips.seen";
const listeners = new Set<() => void>();

/** The tips dismissed in this browser; none where storage is out of reach. */
export function seenTips(): Set<string> {
  try {
    const raw = window.localStorage.getItem(KEY);
    return new Set(raw ? (JSON.parse(raw) as string[]) : []);
  } catch {
    return new Set();
  }
}

export function markTipSeen(id: string): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify([...seenTips(), id]));
  } catch {
    // Kept for this page only, then.
  }
  listeners.forEach((l) => l());
}

/** Every tip offered again, from the next part of the Explorer shown. */
export function resetTips(): void {
  try {
    window.localStorage.removeItem(KEY);
  } catch {
    // Nothing kept to forget.
  }
  listeners.forEach((l) => l());
}

export function onTipsChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
