// Volumes at each feature's own opacity (3D spec 7.5): a raised fill draws every feature at the layer opacity x its
// fill opacity x its fill color's alpha, the transparency the same fill draws flat; H3 columns likewise.
import { describe, expect, it } from "vitest";

import { compileLayer } from "@/lib/style/compile";
import { fromForm, valueAt } from "@/lib/style/compile/values";
import type { LayerStyle } from "@/lib/style/generated/types";

import { colorOf, mapLook, paintValue } from "./legend/mapSwatch";
import { maplibreErrors } from "./maplibre";

const tiles = { type: "tiles" as const, id: "s", tiles: ["https://tiles.example/{z}/{x}/{y}"] };
const FIELDS = { kind: "string", h: "number", flag: "boolean", v: "number", c: "string" } as const;

type Doc = { symbol: Record<string, unknown> } & Record<string, unknown>;

const compile = (doc: Doc, highlight = true) =>
  compileLayer({
    id: "7",
    style: { version: "1.0.0", kind: "vector", ...doc } as LayerStyle,
    geometry: "polygon",
    source: tiles,
    fields: { ...FIELDS },
    highlight,
  });

/** The same style raised: a height of 10 m on the symbol. */
const raised = (doc: Doc): Doc => ({
  ...doc,
  symbol: { ...doc.symbol, extrude: { height: 10 } },
});

const opacityOf = (doc: Doc) => {
  const out = compile(raised(doc));
  expect(maplibreErrors(out.layers, out.sources, out.state)).toEqual([]);
  return (out.layers.find((l) => l.id === "7-fill") as { paint: Record<string, unknown> }).paint[
    "fill-extrusion-opacity"
  ];
};

/** For each feature and zoom: the volume's opacity next to the layer opacity x the flat fill's opacity x the alpha of
 * its color, as MapLibre evaluates both. */
function compare(doc: Doc, features: Array<Record<string, unknown>>, zooms = [12]) {
  const flat = compile(doc);
  const up = compile(raised(doc));
  expect(maplibreErrors(up.layers, up.sources, up.state)).toEqual([]);
  for (const zoom of zooms)
    for (const properties of features) {
      const layer = valueAt(fromForm(doc.opacity, "number", 1), zoom) as number;
      const look = mapLook(flat, properties, zoom, "polygon");
      const alpha = colorOf(look["fill.color"])?.alpha ?? 0;
      const want = layer * (look["fill.opacity"] as number) * alpha;
      const drawn = paintValue(up, "7-fill", "fill-extrusion-opacity", properties, zoom) as number;
      expect(drawn, `${JSON.stringify(properties)} at ${zoom}`).toBeCloseTo(want, 3);
    }
}

const CLASSES: Doc = {
  opacity: 0.5,
  symbol: { fill: { color: "#d9d9d9", opacity: 0.9 } },
  classify: [
    {
      id: "k",
      field: "kind",
      method: "categories",
      classes: [
        { values: ["a"], fill: { color: "#1b9e7780" } },
        { values: ["b"], fill: { opacity: 0.4 } },
        { values: ["c"], fill: { color: "#7570b3cc", opacity: 0.5 } },
        { values: ["d"], fill: false },
        { values: ["e"], fill: { color: "#e7298a" } },
      ],
    },
    {
      id: "n",
      field: "h",
      method: "manual",
      target: "fill.opacity",
      classes: [
        { from: 0, to: 50 },
        { from: 50, to: 100, fill: { opacity: 0.6 } },
      ],
    },
  ],
  rules: [{ id: "r", when: { op: "=", args: [{ property: "flag" }, true] }, fill: { color: "#ff000066" } }],
};

describe("volumes at each feature's own opacity", () => {
  it("a see-through class color and a class opacity: per feature as the flat fill draws them", () => {
    compare(CLASSES, [
      { kind: "a" },
      { kind: "b" },
      { kind: "c" },
      { kind: "d" },
      { kind: "e" },
      { kind: "z" },
      {},
      { kind: "a", h: 70 },
      { kind: "c", h: 70 },
      { kind: "e", h: 20 },
      { kind: "b", flag: true },
    ]);
    // A class whose fill is off draws no volume: opacity 0.
    expect(paintValue(compile(raised(CLASSES)), "7-fill", "fill-extrusion-opacity", { kind: "d" })).toBe(0);
  });

  it("a palette with a see-through color, by attribute", () => {
    compare(
      {
        symbol: {
          fill: { color: { field: "v", palette: ["#44015480", "#21918c", "#fde725"], domain: [0, 1] } },
        },
      },
      [{ v: 0 }, { v: 0.25 }, { v: 0.5 }, { v: 1 }, {}]
    );
  });

  it("colors read from a field, with and without alpha", () => {
    compare({ symbol: { fill: { color: { field: "c" }, opacity: 0.8 } } }, [
      { c: "#11223380" },
      { c: "#112233" },
      { c: "not a color" },
      {},
    ]);
  });

  it("a color by zoom whose alpha changes with the zoom: the alpha's curve, between the stops too", () => {
    const color = {
      zoom: [
        [10, "#ff000040"],
        [16, "#0000ffff"],
      ],
    };
    compare({ symbol: { fill: { color, opacity: 0.7 } } }, [{}], [9, 10, 11.5, 13, 16, 18]);
    // With an opacity by zoom too, the product at every stop; MapLibre blends the products between them.
    const opacity = {
      zoom: [
        [10, 0.5],
        [16, 1],
      ],
    };
    compare({ symbol: { fill: { color, opacity } } }, [{}], [10, 16]);
    // A layer opacity by zoom with stops of its own: the product of all three at every stop of any of them.
    const layer = {
      zoom: [
        [12, 0.5],
        [14, 1],
      ],
    };
    compare({ opacity: layer, symbol: { fill: { color, opacity } } }, [{}], [10, 12, 14, 16]);
  });

  it("see-through classes by zoom: the alpha per class at every stop", () => {
    compare(
      {
        symbol: {
          fill: {
            color: {
              zoom: [
                [10, "#d9d9d9"],
                [16, "#999999"],
              ],
            },
          },
        },
        classify: [
          {
            field: "kind",
            method: "categories",
            classes: [{ values: ["a"], fill: { color: "#1b9e7740" } }],
          },
        ],
      },
      [{ kind: "a" }, { kind: "b" }],
      [10, 13, 16]
    );
  });

  it("a class whose fill is None still leaves the volumes beside see-through classes", () => {
    const out = compile(
      raised({
        symbol: { fill: { color: "#d9d9d9" } },
        classify: [
          {
            field: "kind",
            method: "categories",
            classes: [
              { values: ["a"], fill: { color: "#d95f0200" } },
              { values: ["b"], fill: { color: "#1b9e7780" } },
            ],
          },
        ],
      })
    );
    const drawn = (properties: Record<string, unknown>) =>
      mapLook(out, properties, 12, "polygon")["extrude.height"] !== undefined;
    expect(drawn({ kind: "a" })).toBe(false);
    expect(drawn({ kind: "b" })).toBe(true);
    expect(paintValue(out, "7-fill", "fill-extrusion-opacity", { kind: "b" })).toBeCloseTo(128 / 255, 6);
  });

  it("the volumes' color is opaque, its hue the flat fill's: MapLibre would darken a see-through one", () => {
    const docs: Doc[] = [
      CLASSES,
      { symbol: { fill: { color: "#ff000080" } } },
      { symbol: { fill: { color: { field: "v", palette: ["#44015480", "#fde725"], domain: [0, 1] } } } },
      { symbol: { fill: { color: { field: "c" } } } },
    ];
    const features = [{ kind: "a" }, { kind: "c", flag: true }, {}, { v: 0 }, { v: 0.5 }, { c: "#11223380" }];
    for (const doc of docs) {
      const flat = compile(doc);
      const up = compile(raised(doc));
      for (const properties of features) {
        const color = colorOf(paintValue(up, "7-fill", "fill-extrusion-color", properties));
        const want = colorOf(mapLook(flat, properties, 12, "polygon")["fill.color"]);
        expect(color, JSON.stringify(properties)).toEqual(want && { hex: want.hex, alpha: 1 });
      }
    }
  });

  it("an opaque color stays as it is", () => {
    const out = compile(raised({ symbol: { fill: { color: "#336699", opacity: 0.5 } } }), false);
    const fill = out.layers.find((l) => l.id === "7-fill") as { paint: Record<string, unknown> };
    expect(fill.paint["fill-extrusion-color"]).toBe("#336699");
  });

  it("a record at a fixed fill opacity of 0 or with its fill off leaves the volumes: no hover or clicks there", () => {
    const doc: Doc = {
      symbol: { fill: { color: "#d9d9d9" } },
      classify: [
        {
          field: "kind",
          method: "categories",
          classes: [
            { values: ["z"], fill: { opacity: 0 } },
            { values: ["d"], fill: false },
            { values: ["n"], fill: { color: "#d95f0200" } },
            { values: ["a"], fill: { color: "#1b9e7780" } },
            {
              values: ["zoomed"],
              fill: {
                opacity: {
                  zoom: [
                    [10, 0],
                    [16, 1],
                  ],
                },
              },
            },
          ],
        },
      ],
      rules: [{ id: "r", when: { op: "=", args: [{ property: "flag" }, true] }, fill: { opacity: 0 } }],
    };
    const up = compile(raised(doc));
    expect(maplibreErrors(up.layers, up.sources, up.state)).toEqual([]);
    const drawn = (properties: Record<string, unknown>) =>
      mapLook(up, properties, 12, "polygon")["extrude.height"] !== undefined;
    expect(drawn({ kind: "z" })).toBe(false);
    expect(drawn({ kind: "d" })).toBe(false);
    expect(drawn({ kind: "n" })).toBe(false);
    expect(drawn({ kind: "a", flag: true })).toBe(false);
    expect(drawn({ kind: "a" })).toBe(true);
    expect(drawn({})).toBe(true);
    // An opacity by zoom that reaches 0 stays on the layer: it is 0 only at some zooms.
    expect(drawn({ kind: "zoomed" })).toBe(true);
    // Flat, the fill keeps those records on its layer, as before.
    const flat = compile(doc);
    expect(mapLook(flat, { kind: "z" }, 12, "polygon")["fill.opacity"]).toBe(0);
    expect(mapLook(flat, { kind: "d" }, 12, "polygon")["fill.opacity"]).toBe(0);
    // A layer whose fill is off, or at opacity 0, for all has no volumes, as a fill that is None for all.
    for (const fill of [false, { color: "#d9d9d9", opacity: 0 }]) {
      const off = compile(raised({ symbol: { fill } }));
      expect(off.layers.map((l) => l.id)).not.toContain("7-fill");
    }
  });

  it("the highlight keeps the feature's own opacity", () => {
    const out = compile(raised(CLASSES));
    const fill = out.layers.find((l) => l.id === "7-fill") as { paint: Record<string, unknown> };
    expect(JSON.stringify(fill.paint["fill-extrusion-opacity"])).not.toContain("feature-state");
  });
});

describe("an opacity by zoom keeps its curve where the alpha does not change with the zoom", () => {
  const color = {
    zoom: [
      [10, "#d9d9d9"],
      [14, "#999999"],
    ],
    interpolate: "step",
  };
  const classes = [
    { field: "kind", method: "categories", classes: [{ values: ["a"], fill: { color: "#1b9e7780" } }] },
  ];
  const stops = [
    [10, 0.4],
    [16, 0.9],
  ];

  it("linear, under a step color by zoom with a see-through class", () => {
    const opacity = opacityOf({ symbol: { fill: { color, opacity: { zoom: stops } } }, classify: classes });
    expect(Array.isArray(opacity) && opacity.slice(0, 3)).toEqual(["interpolate", ["linear"], ["zoom"]]);
    expect((opacity as unknown[]).filter((e) => typeof e === "number")).toEqual([10, 16]);
    compare(
      { symbol: { fill: { color, opacity: { zoom: stops } } }, classify: classes },
      [{ kind: "a" }, {}],
      [10, 12, 13.5, 16]
    );
  });

  it("exponential, under a step color by zoom with a see-through class", () => {
    const opacity = opacityOf({
      symbol: { fill: { color, opacity: { zoom: stops, interpolate: "exponential", base: 2 } } },
      classify: classes,
    });
    expect(Array.isArray(opacity) && opacity.slice(0, 3)).toEqual([
      "interpolate",
      ["exponential", 2],
      ["zoom"],
    ]);
  });
});

describe("volumes with one opacity compile as before", () => {
  it("opaque classes, an opaque palette, an opaque color by zoom: one number", () => {
    expect(
      opacityOf({
        symbol: { fill: { color: "#d9d9d9", opacity: 0.7 } },
        classify: [
          {
            field: "kind",
            method: "categories",
            classes: [
              { values: ["a"], fill: { color: "#1b9e77" } },
              { values: ["b"], fill: { color: "#d95f0200" } },
            ],
          },
        ],
      })
    ).toBe(0.7);
    expect(
      opacityOf({
        symbol: { fill: { color: { field: "v", palette: ["#440154", "#fde725"], domain: [0, 1] } } },
      })
    ).toBe(1);
    expect(
      opacityOf({
        symbol: {
          fill: {
            color: {
              zoom: [
                [10, "#ff0000"],
                [16, "#0000ff"],
              ],
            },
            opacity: 0.6,
          },
        },
      })
    ).toBe(0.6);
  });

  it("classes with one alpha: the alpha goes into the one number", () => {
    expect(
      opacityOf({
        symbol: { fill: { color: "#d9d9d980" } },
        classify: [
          {
            field: "kind",
            method: "categories",
            classes: [{ values: ["a"], fill: { color: "#1b9e7780" } }],
          },
        ],
      })
    ).toBeCloseTo(128 / 255, 6);
  });
});

describe("H3 columns at each hexagon's own opacity", () => {
  const h3 = (render: object) =>
    compileLayer({
      id: "9",
      style: {
        version: "1.0.0",
        kind: "vector",
        opacity: 0.5,
        render: { type: "h3", ...render },
      } as LayerStyle,
      geometry: "point",
      source: tiles,
    });

  it("a see-through class color: the column at the opacity x its alpha", () => {
    const render = {
      opacity: 0.8,
      classify: {
        method: "manual",
        classes: [{ color: "#ff000080" }, { from: 10, color: "#00ff00" }],
      },
    };
    const columns = h3({ ...render, extrude: { tallest: 1000 } });
    expect(maplibreErrors(columns.layers, columns.sources, columns.state)).toEqual([]);
    const opacity = (value: number) =>
      paintValue(columns, "9-h3-fill", "fill-extrusion-opacity", { value }) as number;
    expect(opacity(5)).toBeCloseTo(0.5 * 0.8 * (128 / 255), 6);
    expect(opacity(20)).toBeCloseTo(0.5 * 0.8, 6);
    // The column's color opaque, its alpha in the opacity.
    expect(colorOf(paintValue(columns, "9-h3-fill", "fill-extrusion-color", { value: 5 }))).toEqual({
      hex: "#ff0000",
      alpha: 1,
    });
    // The flat hexagons draw the same: the color's alpha times their opacity.
    const flat = h3(render);
    const alpha = (value: number) =>
      colorOf(paintValue(flat, "9-h3-fill", "fill-color", { value }))?.alpha ?? 0;
    const flatOpacity = paintValue(flat, "9-h3-fill", "fill-opacity", {}) as number;
    expect(opacity(5)).toBeCloseTo(flatOpacity * alpha(5), 3);
  });

  it("opaque colors: the one number as before", () => {
    const columns = h3({ opacity: 0.8, extrude: { tallest: 1000 } });
    const fill = columns.layers.find((l) => l.id === "9-h3-fill") as { paint: Record<string, unknown> };
    expect(fill.paint["fill-extrusion-opacity"]).toBe(0.4);
  });
});
