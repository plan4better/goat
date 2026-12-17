import { fireEvent, render } from "@testing-library/react";
import { type ReactElement, cloneElement } from "react";
import { describe, expect, it, vi } from "vitest";

import type { PieChartSchema } from "@/lib/validations/widget";

import { PieChartWidget } from "@/components/builder/widgets/chart/Pie";

const { t } = vi.hoisted(() => ({ t: (key: string) => key }));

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
  useChartWidget: (config: PieChartSchema) => ({
    config,
    queryParams: { group_by_column_name: "reach" },
    layerId: "layer-1",
    isLayerLocked: false,
  }),
}));
vi.mock("@/lib/api/projects", () => ({
  useProjectLayerAggregationStats: () => ({
    aggregationStats: {
      items: [
        { grouped_value: "ja", operation_value: 90 },
        { grouped_value: "nein", operation_value: 10 },
      ],
    },
    isLoading: false,
    isError: false,
  }),
}));

const config = (layout: "legend" | "center_active", chartType: "pie" | "donut") =>
  ({
    type: "pie_chart",
    setup: { layer_project_id: 1, operation_type: "sum", group_by_column_name: "reach" },
    options: {
      layout,
      chart_type: chartType,
      label_size: "lg",
      color_map: [
        ["ja", "#52A27E"],
        ["nein", "#C83C68"],
      ],
    },
  }) as unknown as PieChartSchema;

const sectorFills = (container: HTMLElement) =>
  [...container.querySelectorAll(".recharts-pie-sector path")].map((p) => p.getAttribute("fill"));

describe("Pie chart hover", () => {
  it("leaves every slice at full colour in the legend layout", () => {
    const { container } = render(<PieChartWidget config={config("legend", "pie")} />);
    const before = sectorFills(container);

    fireEvent.mouseEnter(container.querySelector(".recharts-wrapper")!);
    fireEvent.mouseEnter(container.querySelectorAll(".recharts-pie-sector")[1]);

    expect(sectorFills(container)).toEqual(before);
    expect(sectorFills(container).some((fill) => fill?.endsWith("33"))).toBe(false);
  });

  it("still fades the other slices in the centre-label layout", () => {
    const { container } = render(<PieChartWidget config={config("center_active", "donut")} />);

    fireEvent.mouseEnter(container.querySelector(".recharts-wrapper")!);

    expect(sectorFills(container).some((fill) => fill?.endsWith("33"))).toBe(true);
  });
});
