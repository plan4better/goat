/**
 * While a line mode ("Edit stops", "Edit path") is on: the line it edits, read from the
 * snapshot for the map (modeStore) — the pattern shown, the variant picked
 * else the direction's main one — read again after each change applied or
 * undone, as the line it draws may have changed with it. Read again, the
 * hint stays the mode's; a line with no path to read is said so
 * (modeStore's state).
 */
import { useEffect, useRef } from "react";

import { patternLine } from "@/lib/explorer/derive/path";
import { shownPattern } from "@/lib/explorer/directionChoice";
import { modeStore } from "@/lib/explorer/edit/modeStore";

import { useEdition } from "@/hooks/explorer/useEdition";
import { lineScope } from "@/hooks/explorer/useLineStopEdits";
import { useAppSelector } from "@/hooks/store/ContextHooks";

import { useExplorer } from "@/components/explorer/ExplorerContext";

export function EditModeResolver() {
  const { db } = useExplorer();
  const mode = useAppSelector((s) => s.explorer.edit.mode);
  const drawing = useAppSelector((s) => s.explorer.drawing);
  const choice = useAppSelector((s) => s.explorer.pattern);
  // Moved on by every apply, undo and redo.
  const edition = useEdition(db);
  // The line last read: the same one read again (after a change) is not
  // read anew for the hint.
  const read = useRef<string | null>(null);
  // The line last read and the edition it was read at: the line drawn again
  // (its summary refreshed for a date, a setting) with nothing changed is
  // not read again. Reading it, the mode stands still (no line to point
  // at), behind whatever else the snapshot is busy with.
  const readAt = useRef<string | null>(null);

  useEffect(() => {
    const pattern = drawing ? shownPattern(choice, drawing.directions) : null;
    const key = mode && drawing ? `${mode.kind}|${mode.route_idx}|${pattern}` : null;
    const kept = modeStore.getSnapshot();
    if (mode && drawing && key !== null && readAt.current === `${key}|${edition}` && kept) {
      // The same line: only its scope taken anew, its patterns as drawn now
      // (an edit applied may have made one the direction runs on).
      const scope = lineScope(mode.route_idx, drawing, choice);
      if (scope && JSON.stringify(scope) !== JSON.stringify(kept.scope))
        modeStore.set({ ...kept, scope }, "ready");
      return;
    }
    // Until the line is read again, the map has none: a direction left, or
    // a line changed, is never edited where it was.
    modeStore.set(null, key !== null && key === read.current ? "rereading" : "reading");
    // Left: opened again, the line is read anew.
    if (!mode) read.current = readAt.current = null;
    // The line not drawn yet: read once it is.
    if (!mode || !db || !drawing) return;
    const scope = lineScope(mode.route_idx, drawing, choice);
    if (!scope || pattern === null) {
      modeStore.set(null, "none");
      return;
    }
    let current = true;
    patternLine(db, pattern)
      .then((line) => {
        if (!current) return;
        read.current = line ? key : null;
        readAt.current = line ? `${key}|${edition}` : null;
        modeStore.set(line ? { line, scope } : null, line ? "ready" : "none");
      })
      .catch(() => current && modeStore.set(null, "none"));
    return () => {
      current = false;
    };
  }, [mode, db, drawing, choice, edition]);

  useEffect(() => () => modeStore.set(null), []);
  return null;
}
