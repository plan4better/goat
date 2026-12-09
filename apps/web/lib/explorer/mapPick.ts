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
