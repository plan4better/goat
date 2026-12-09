import { beforeEach, describe, expect, it, vi } from "vitest";

import { areaLayerRefs, nodeFilterCqlWithLayers } from "@/lib/utils/workflowFilter";

import { drawAreaLayers } from "@/hooks/workflows/useAreaLayerPolygons";

const { fetcherMock } = vi.hoisted(() => ({ fetcherMock: vi.fn() }));
vi.mock("@/lib/api/fetcher", () => ({ fetcher: fetcherMock, getAccessToken: vi.fn() }));

const DISTRICTS = "ac32f277-5ed8-4c8b-b569-dde8fa7bb114";

// As GOAT AI stored it on the census step of a Mannheim workflow: keep the cells that touch the districts.
const FILTER = {
  op: "and",
  expressions: [
    {
      id: "area",
      type: "spatial",
      value: "",
      layers: [{ name: "Stadtteile - Mannheim", layerId: DISTRICTS, projectLayerId: 87904 }],
      attribute: "geom",
      expression: "s_intersects",
    },
  ],
};

const square = (x: number, y: number, d = 0.01) => [
  [
    [x, y],
    [x + d, y],
    [x + d, y + d],
    [x, y + d],
    [x, y],
  ],
];

const items = (features: unknown[], numberMatched = features.length) => ({ features, numberMatched });

describe("an area that takes another layer's features", () => {
  beforeEach(() => fetcherMock.mockReset());

  it("names the layers it takes", () => {
    expect(areaLayerRefs(FILTER)).toEqual([{ layerId: DISTRICTS }]);
    expect(areaLayerRefs({ op: "and", expressions: [] })).toEqual([]);
  });

  it("counts with the layers' polygons, which the stored filter only refers to", async () => {
    fetcherMock.mockResolvedValueOnce(
      items([
        { geometry: { type: "Polygon", coordinates: square(8.46, 49.48) } },
        { geometry: { type: "MultiPolygon", coordinates: [square(8.5, 49.5)] } },
      ])
    );
    const drawn = await drawAreaLayers(areaLayerRefs(FILTER), 0);
    expect(drawn).toMatchObject({ state: "ready", simplified: false });
    if (drawn.state !== "ready") throw new Error("not drawn");
    expect(drawn.polygons).toHaveLength(2);
    const cql = nodeFilterCqlWithLayers(FILTER, {}, drawn.polygons);
    expect(cql).toMatchObject({
      op: "and",
      args: [{ op: "s_intersects", args: [{ property: "geom" }, { type: "MultiPolygon" }] }],
    });
    // Without the layers' polygons, the area says nothing a preview can filter by: the count was the whole dataset.
    expect(nodeFilterCqlWithLayers(FILTER, {}, [])).toBeUndefined();
  });

  it("is counted on the run when its layer holds too many features or no polygons", async () => {
    fetcherMock.mockResolvedValueOnce(items([], 5000));
    expect(await drawAreaLayers(areaLayerRefs(FILTER), 0)).toEqual({ state: "unknown" });
    fetcherMock.mockResolvedValueOnce(items([{ geometry: { type: "Point", coordinates: [8.46, 49.48] } }]));
    expect(await drawAreaLayers(areaLayerRefs(FILTER), 0)).toEqual({ state: "unknown" });
  });

  it("reads a layer's own condition with its fields", async () => {
    const withCondition = {
      ...FILTER,
      expressions: [
        {
          ...FILTER.expressions[0],
          layers: [
            {
              layerId: DISTRICTS,
              filter: {
                op: "and",
                expressions: [
                  {
                    id: "c1",
                    type: "logical",
                    attribute: "name",
                    expression: "is",
                    value: "Neckarstadt-West",
                  },
                ],
              },
            },
          ],
        },
      ],
    };
    fetcherMock
      .mockResolvedValueOnce({ properties: { name: { type: "string" } } })
      .mockResolvedValueOnce(items([{ geometry: { type: "Polygon", coordinates: square(8.46, 49.48) } }]));
    expect(await drawAreaLayers(areaLayerRefs(withCondition), 0)).toMatchObject({ state: "ready" });
    const [, query] = fetcherMock.mock.calls[1][0];
    expect(JSON.stringify(JSON.parse(query.filter))).toContain('"Neckarstadt-West"');
    expect(JSON.stringify(JSON.parse(query.filter))).toContain('{"property":"name"}');
  });
});
