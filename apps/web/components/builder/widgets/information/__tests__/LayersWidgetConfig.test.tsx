import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { LayerInformationSchema } from "@/lib/validations/widget";

import LayersWidgetConfig from "@/components/builder/widgets/information/LayersWidgetConfig";

/**
 * The Layers widget's settings list every group, a subgroup below its parent with the
 * same row: its own icon, info and layers. A group's checkbox covers its subgroups' layers.
 */

const layer = (id: number, name: string, group: number | null) => ({
  id,
  name,
  layer_id: `l${id}`,
  layer_project_group_id: group,
  type: "feature",
});

const layers = [
  layer(1, "Oberflächentemperatur", 11),
  layer(2, "Beschirmungsgrad", 12),
  layer(3, "Ortslage", null),
];
const groups = [
  { id: 10, name: "Ergänzende Datensätze", order: 0, parent_id: null },
  { id: 12, name: "Klimatische Entlastung", order: 1, parent_id: 10 },
  { id: 11, name: "Klimatische Belastung", order: 0, parent_id: 10 },
];

vi.mock("next/navigation", () => ({ useParams: () => ({ projectId: "p" }) }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("@/lib/api/projects", () => ({
  useProjectLayers: () => ({ layers }),
  useProjectLayerGroups: () => ({ layerGroups: groups }),
}));
vi.mock("@/components/map/panels/style/marker/MarkerPopper", () => ({ default: () => null }));

const config = { type: "layers", setup: {}, options: {} } as unknown as LayerInformationSchema;

const groupRow = (name: string) => screen.getByText(name).parentElement as HTMLElement;

describe("LayersWidgetConfig", () => {
  it("lists subgroups below their parent, in order, each with an icon button and its layers", () => {
    render(<LayersWidgetConfig config={config} onChange={vi.fn()} />);

    const text = document.body.textContent ?? "";
    const order = [
      "Ergänzende Datensätze",
      "Klimatische Belastung",
      "Oberflächentemperatur",
      "Klimatische Entlastung",
      "Beschirmungsgrad",
    ];
    const positions = order.map((name) => text.indexOf(name));
    expect(positions.every((p) => p >= 0)).toBe(true);
    expect([...positions].sort((a, b) => a - b)).toEqual(positions);
    expect(screen.getAllByLabelText("change_icon")).toHaveLength(3);
  });

  it("excludes a subgroup's layers with its parent's checkbox", () => {
    const onChange = vi.fn();
    render(<LayersWidgetConfig config={config} onChange={onChange} />);

    fireEvent.click(groupRow("Ergänzende Datensätze").querySelector("input[type=checkbox]") as HTMLElement);

    expect(onChange.mock.calls[0][0].options.excluded_layers).toEqual([1, 2]);
  });

  it("keeps an icon picked for a subgroup under that subgroup's id", () => {
    render(
      <LayersWidgetConfig
        config={
          {
            ...config,
            options: { group_icon_11: { name: "sun", url: "https://x/sun.svg", source: "custom" } },
          } as unknown as LayerInformationSchema
        }
        onChange={vi.fn()}
      />
    );

    expect(groupRow("Klimatische Belastung").querySelector("img, [style*='sun.svg']")).not.toBeNull();
  });
});
