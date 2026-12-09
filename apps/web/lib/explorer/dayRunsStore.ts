/**
 * Each route's runs on the Explorer's date (route_idx → runs), as the
 * Explorer tab reads them for its list (useRouteDayRuns), handed to the map's
 * layers, which have no snapshot of their own: the lines under a click that
 * do not run that day are dimmed there as in the list. Null until known.
 */
let current: Map<number, number> | null = null;
const listeners = new Set<() => void>();

export const dayRunsStore = {
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  getSnapshot(): Map<number, number> | null {
    return current;
  },
  set(next: Map<number, number> | null): void {
    current = next;
    listeners.forEach((l) => l());
  },
};
