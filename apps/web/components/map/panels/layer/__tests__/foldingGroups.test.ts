import { describe, expect, it } from "vitest";

import type { ProjectLayerTreeNode } from "@/lib/validations/project";

import { type ProjectTreeItem, foldingGroupChanges } from "@/components/map/panels/layer/layerTreeItems";

const row = (
  type: "group" | "layer",
  id: number,
  parent: number | null,
  extra: { visible?: boolean; collapsed?: boolean } = {}
): ProjectTreeItem => ({
  id: `${type}-${id}`,
  label: `${type}${id}`,
  parentId: parent === null ? null : `group-${parent}`,
  collapsed: extra.collapsed,
  data: { id, type, name: `${type}${id}`, order: 0, extent: "", visible: extra.visible } as ProjectLayerTreeNode,
});

// "Ergänzende Datensätze" (1) with a sub-group (2), layers 10, 11 and 20 under it
const tree = (open: boolean, groupShown: boolean, layersShown: boolean[]) => [
  row("group", 1, null, { visible: groupShown, collapsed: !open }),
  row("layer", 10, 1, { visible: layersShown[0] }),
  row("group", 2, 1, { visible: true }),
  row("layer", 20, 2, { visible: layersShown[2] }),
  row("layer", 11, 1, { visible: layersShown[1] }),
];

describe("folding groups", () => {
  it("opening one shows the group and switches no layer on", () => {
    const before = tree(false, false, [false, false, false]);
    const after = tree(true, false, [false, false, false]);
    expect(foldingGroupChanges(before, after, new Set([1]))).toEqual({ groups: [[1, true]], layers: [] });
  });

  it("closing one hides the group and every shown layer under it, sub-groups included", () => {
    const before = tree(true, true, [true, false, true]);
    const after = tree(false, true, [true, false, true]);
    expect(foldingGroupChanges(before, after, new Set([1]))).toEqual({ groups: [[1, false]], layers: [10, 20] });
  });

  it("leaves other groups alone", () => {
    const before = tree(true, true, [true, false, true]);
    const after = tree(false, true, [true, false, true]);
    expect(foldingGroupChanges(before, after, new Set([2]))).toEqual({ groups: [], layers: [] });
    expect(foldingGroupChanges(before, after, new Set())).toEqual({ groups: [], layers: [] });
  });
});
