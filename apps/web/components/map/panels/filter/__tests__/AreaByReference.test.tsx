import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { FilterArea } from "@/lib/filter/area";
import { filterIssues } from "@/lib/filter/issues";
import type { Fields, FilterModel } from "@/lib/filter/model";

import { FilterPanel } from "@/components/map/panels/filter/FilterPanel";

import { renderWithProviders } from "../../styleEditor/__tests__/renderPanel";

// A workflow step's area: regions and a layer's features, kept as a reference. No map is there.
vi.mock("react-map-gl/maplibre", () => ({ useMap: () => ({}) }));
vi.mock("@/components/map/panels/filter/area/useAreaDraw", () => ({
  useAreaDraw: () => ({
    available: false,
    drawing: null,
    editing: false,
    start: vi.fn(),
    edit: vi.fn(),
    editCircle: vi.fn(),
    finish: vi.fn(),
    cancel: vi.fn(),
  }),
}));
vi.mock("@/components/map/panels/filter/area/outline", () => ({ useAreaOutline: vi.fn() }));
const items = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/layers", () => ({
  useLayerUniqueValues: () => ({ data: undefined, isLoading: false }),
  useLayerQueryables: () => ({
    queryables: { properties: { name: { type: "string" } } },
    isLoading: false,
  }),
  useDatasetCollectionItems: items,
}));
vi.mock("@/lib/api/projects", async (original) => ({
  ...(await original<object>()),
  useProjectLayerHistogramStats: () => ({ histogramStats: undefined, isLoading: false }),
}));
vi.mock("@/lib/api/processes", () => ({
  useFeatureCount: () => ({ featureCount: 10, isLoading: false, isError: undefined }),
}));
vi.mock("@/lib/api/catalog", () => ({ useCatalogNutsRegions: () => ({ regions: [], isLoading: false }) }));
vi.mock("@/hooks/catalog/useCatalogNutsGeometries", () => ({
  useCatalogNutsGeometries: () => ({ shapes: {}, geometries: {}, isLoading: false }),
}));

const FIELDS: Fields = { name: "string" };
const areaOf = (pieces: FilterArea["pieces"]): FilterArea => ({ pieces, op: "inside", enabled: true });

function setup(area?: FilterArea) {
  const model: FilterModel = { match: "all", rows: [], ...(area && { area }) };
  const onApply = vi.fn<(model: FilterModel) => Promise<void>>(async () => undefined);
  const view = renderWithProviders(
    <FilterPanel
      model={model}
      fields={FIELDS}
      issues={filterIssues(model, FIELDS)}
      canEdit
      canSwitch={false}
      onApply={onApply}
      layerId="dataset-1"
      areaByReference
      areaLayers={[{ id: "layer-1", name: "Districts", projectLayerId: 4 }]}
    />
  );
  return { ...view, onApply };
}

const row = () => document.querySelector("[data-filter-row='area']") as HTMLElement;
const applied = (onApply: ReturnType<typeof setup>["onApply"]) =>
  onApply.mock.calls.at(-1)?.[0] as FilterModel;
const openAddMenu = async () => {
  await userEvent.click(within(row()).getAllByRole("button")[0]);
  await userEvent.click(screen.getByRole("button", { name: "filter_panel.area_add" }));
};
const openList = async () => {
  await openAddMenu();
  await userEvent.click(screen.getByRole("menuitem", { name: /filter_panel.area_add_features/ }));
  await userEvent.click(await screen.findByRole("option", { name: /Districts/ }));
};

describe("a step's area by reference", () => {
  beforeEach(() => {
    items.mockReset();
    const answer = {
      numberMatched: 4,
      features: [
        { id: "1", properties: { name: "Mitte" }, geometry: null },
        { id: "2", properties: { name: "Pankow" }, geometry: null },
        { id: "3", properties: { name: "Mitte" }, geometry: null },
        { id: "4", properties: { name: "" }, geometry: null },
      ],
    };
    items.mockImplementation((layerId: string) => ({ data: layerId ? answer : undefined, isLoading: false }));
  });

  it("offers regions and features only, and no inside or outside", async () => {
    setup(undefined);
    await openAddMenu();
    const names = screen.getAllByRole("menuitem").map((item) => item.textContent);
    expect(names).toEqual([
      expect.stringContaining("filter_panel.area_add_regions"),
      expect.stringContaining("filter_panel.area_add_features"),
    ]);
    expect(screen.queryByRole("radio", { name: "filter_panel.area_outside" })).toBeNull();
  });

  it("picks features by name, once each and none without a name, and keeps no outline", async () => {
    const { onApply } = setup(undefined);
    await openList();
    expect(screen.getAllByRole("option", { name: /Mitte/ })).toHaveLength(1);
    await userEvent.click(screen.getByRole("option", { name: /Pankow/ }));
    expect(applied(onApply).area?.pieces).toEqual([
      {
        kind: "features",
        source: "layer-1",
        column: "name",
        features: [{ id: "Pankow", name: "Pankow", n: 0 }],
        polygons: [],
      },
    ]);
    // A second pick joins the layer's piece.
    await userEvent.click(screen.getByRole("option", { name: /Mitte/ }));
    expect(applied(onApply).area?.pieces).toHaveLength(1);
    expect(applied(onApply).area?.pieces[0]).toMatchObject({
      features: [{ id: "Pankow" }, { id: "Mitte" }],
    });
  });

  it("takes every feature of the layer", async () => {
    const { onApply } = setup(undefined);
    await openList();
    await userEvent.click(screen.getByRole("button", { name: "filter_panel.area_use_all_features" }));
    expect(applied(onApply).area?.pieces).toEqual([
      { kind: "features", source: "layer-1", features: [], polygons: [], all: true },
    ]);
  });

  it("says a saved layer reference by its layer and condition", () => {
    setup(
      areaOf([
        { kind: "features", source: "layer-1", features: [], polygons: [], all: true },
        {
          kind: "features",
          source: "layer-1",
          features: [],
          polygons: [],
          condition: { match: "all", rows: [{ field: "name", op: "is", value: "Mitte" }], stored: {} },
        },
      ])
    );
    const text = row().textContent ?? "";
    expect(text).toContain("filter_panel.area_all_of");
    expect(text).toContain("filter_panel.area_condition_of");
  });

  it("removes the area", async () => {
    const { onApply } = setup(
      areaOf([{ kind: "features", source: "layer-1", features: [], polygons: [], all: true }])
    );
    await userEvent.click(within(row()).getByRole("button", { name: "filter_panel.area_remove" }));
    expect(applied(onApply).area).toBeUndefined();
  });
});
