/**
 * Leaving the Explorer with unsaved changes: whatever was about to happen —
 * closing it, opening another bundle's, switching away from the map — waits
 * here while the "Save changes to …?" dialog asks, then goes ahead after a
 * save or a discard, or is dropped by Keep editing.
 *
 * Held outside Redux because it is a function, not state; the dialog's being
 * open is Redux's (`edit.exit`).
 */
let pending: { proceed: () => void; keep?: () => void } | null = null;

/** Hold `proceed` until the dialog is answered; `keep`, what to do when it
 * is answered Keep editing (the leaving dropped). */
export function holdLeave(proceed: () => void, keep?: () => void): void {
  pending = { proceed, keep };
}

/** What was waiting, once: run it after a save or a discard. */
export function takeLeave(): (() => void) | null {
  const proceed = pending?.proceed ?? null;
  pending = null;
  return proceed;
}

/** Keep editing: what was waiting is dropped, told so. */
export function dropLeave(): void {
  const keep = pending?.keep;
  pending = null;
  keep?.();
}
