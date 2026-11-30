import { render } from "@testing-library/react";
import { type ReactElement, cloneElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ProjectLayer } from "@/lib/validations/project";
import type {
  CategoriesChartSchema,
  NumbersDataSchema,
  PieChartSchema,
  RichTextDataSchema,
} from "@/lib/validations/widget";

import { CategoriesChartWidget } from "@/components/builder/widgets/chart/Categories";
import { PieChartWidget } from "@/components/builder/widgets/chart/Pie";
import { NumbersDataWidget } from "@/components/builder/widgets/data/Numbers";
import { RichTextDataWidget } from "@/components/builder/widgets/data/RichText";

/**
 * A chart group without a value: aggregation-stats answers null for it (every
 * value of the column is empty, e.g. the mean of areas without features). The
 * widgets show "No data" for it, never 0, and draw nothing for it.
 */

const { t, answer } = vi.hoisted(() => ({
  t: (key: string) => key,
  answer: { items: [] as Array<{ grouped_value: string | null; operation_value: number | null }> },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t, i18n: { language: "en" } }),
}));
// jsdom has no layout, so ResponsiveContainer would measure 0×0 and draw nothing.
vi.mock("recharts", async (importOriginal) => ({
  ...(await importOriginal<typeof import("recharts")>()),
  ResponsiveContainer: ({ children }: { children: ReactElement }) =>
    cloneElement(children, { width: 400, height: 280 } as Record<string, unknown>),
}));
vi.mock("@/hooks/map/DashboardBuilderHooks", () => ({
  useChartWidget: (config: unknown) => ({
    config,
    queryParams: { operation_type: "mean", operation_value: "mean_value", group_by_column_name: "district" },
    baseQueryParams: {
      operation_type: "mean",
      operation_value: "mean_value",
      group_by_column_name: "district",
    },
    layerId: "layer-1",
    isLayerLocked: false,
  }),
  useTemporaryFilters: () => undefined,
}));
vi.mock("@/hooks/store/ContextHooks", () => ({
  useAppSelector: (select: (state: unknown) => unknown) => select({ map: { temporaryFilters: [] } }),
}));
vi.mock("react-map-gl/maplibre", () => ({ useMap: () => ({ map: undefined }) }));
vi.mock("@/lib/api/projects", () => ({
  useProjectLayerAggregationStats: () => ({
    aggregationStats: { items: answer.items, total_items: answer.items.length, total_count: 6 },
    isLoading: false,
    isError: false,
  }),
}));

const setup = { layer_project_id: 1, operation_type: "mean", operation_value: "mean_value" };

beforeEach(() => {
  answer.items = [
    { grouped_value: "full", operation_value: 4 },
    { grouped_value: "empty", operation_value: null },
  ];
});

describe("Categories chart", () => {
  const config = { type: "categories", setup, options: {} } as unknown as CategoriesChartSchema;

  it("reads No data for a group without a value and draws no bar for it", () => {
    const { container, getByText } = render(<CategoriesChartWidget config={config} />);

    const emptyRow = getByText("empty").parentElement!.parentElement!;
    expect(emptyRow.textContent).toContain("no_data");
    expect(emptyRow.textContent).not.toMatch(/\d/);
    expect(emptyRow.querySelector("[role=progressbar]")?.getAttribute("aria-valuenow")).toBe("0");

    const fullRow = getByText("full").parentElement!.parentElement!;
    expect(fullRow.textContent).toContain("4");
    expect(fullRow.querySelector("[role=progressbar]")?.getAttribute("aria-valuenow")).toBe("100");
    expect(container.textContent).not.toContain("NaN");
  });

  it("draws no bar when no group has a value", () => {
    answer.items = [{ grouped_value: "empty", operation_value: null }];
    const { container } = render(<CategoriesChartWidget config={config} />);

    expect(container.querySelector("[role=progressbar]")?.getAttribute("aria-valuenow")).toBe("0");
    expect(container.textContent).not.toContain("NaN");
  });
});

describe("Pie chart", () => {
  const config = {
    type: "pie",
    setup,
    options: { chart_type: "donut", layout: "legend", label_size: "sm" },
  } as unknown as PieChartSchema;

  it("gives a group without a value no slice and no share", () => {
    const { container } = render(<PieChartWidget config={config} />);

    expect(container.textContent).toContain("full");
    expect(container.textContent).toContain("100.0%");
    expect(container.textContent).not.toContain("empty");
    expect(container.textContent).not.toContain("NaN");
  });

  it("shows No data when no group has a value", () => {
    answer.items = [{ grouped_value: "empty", operation_value: null }];
    const { container } = render(<PieChartWidget config={config} />);

    expect(container.textContent).toContain("no_data");
    expect(container.textContent).not.toContain("empty");
  });
});

describe("Numbers widget", () => {
  const config = { type: "numbers", setup, options: {} } as unknown as NumbersDataSchema;

  it("reads No data for a layer without a value", () => {
    answer.items = [{ grouped_value: null, operation_value: null }];
    const { container } = render(<NumbersDataWidget config={config} projectLayers={[]} />);

    expect(container.textContent).toBe("no_data");
  });

  it("shows a value of 0 as 0", () => {
    answer.items = [{ grouped_value: null, operation_value: 0 }];
    const { container } = render(<NumbersDataWidget config={config} projectLayers={[]} />);

    expect(container.textContent).toBe("0");
  });
});

describe("Rich text variable", () => {
  const config = {
    type: "rich_text",
    setup: {
      text: '<p>Mean: <span data-variable="mean">mean</span></p>',
      variables: [{ id: "v1", name: "mean", ...setup }],
    },
    options: {},
  } as unknown as RichTextDataSchema;
  const layers = [{ id: 1, layer_id: "layer-1" }] as unknown as ProjectLayer[];

  it("reads No data for a layer without a value", async () => {
    answer.items = [{ grouped_value: null, operation_value: null }];
    const { findByText } = render(<RichTextDataWidget config={config} projectLayers={layers} viewOnly />);

    expect((await findByText(/Mean:/)).textContent).toBe("Mean: no_data");
  });

  it("shows a value of 0 as 0", async () => {
    answer.items = [{ grouped_value: null, operation_value: 0 }];
    const { findByText } = render(<RichTextDataWidget config={config} projectLayers={layers} viewOnly />);

    expect((await findByText(/Mean:/)).textContent).toBe("Mean: 0");
  });
});
