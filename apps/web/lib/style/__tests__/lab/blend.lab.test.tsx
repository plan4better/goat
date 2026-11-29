// A layer's blend (spec 4.7) as the browser draws it: MapLibre composites a fill, line or raster layer with a blend
// onto what is drawn below it by the W3C compositing formulas. Most cases draw on a basemap's land with two grey
// streets and a name across it (a picture the test draws); each check reads a pixel of the layer and the
// ground beside it on the same row, where the layer is not, and compares the pixel with the formula over that ground.
import type { GeoJSONSource } from "maplibre-gl";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { BUILDINGS_LAYER, buildingsLayer } from "@/lib/scene/buildings";
import { compileLayer } from "@/lib/style/compile";
import type { CompileInput } from "@/lib/style/compile/types";
import type { LayerStyle } from "@/lib/style/generated/types";
import type { JsonObject } from "@/lib/style/json";
import { applyCompiled, removeCompiled } from "@/lib/style/render/apply";
import {
  type MapLayersState,
  type RenderLayer,
  basemapAnchorsOf,
  syncMapLayers,
} from "@/lib/style/render/mapLayers";

import { type Rgb, WHITE, distance, readRect } from "./checks";
import tiles from "./fixtures/raster/tiles.json";
import {
  BASEMAP_LAND,
  LAB_FONT,
  LAB_GROUNDS,
  type LabCase,
  type LabGround,
  MAP,
  type Scene,
  closeScenes,
  renderScene,
} from "./scene";

/** How far a drawn channel may be from the formula's, of 255. */
const TOLERANCE = 3;
/** Where the ground is read on a row: left of every shape the cases draw. */
const GROUND_X = 60;
/** The rows of the middles of the two streets across the ground, each 8 px wide, as a basemap draws them; the street
 * name above them. */
const STREET_ROWS = [180, 300];
const STREET_WIDTH = 8;
const NAME = { text: "Lindenallee", y: 140 };
/** A row of the ground with neither street nor name. */
const PLAIN_ROW = 240;

const FILL = "#fcbba1";
const scenes: Scene[] = [];

/** The light and the dark ground with the streets and the name: filled in before the tests. */
let streets: LabGround;
let darkStreets: LabGround;
/** A muted green land with a yellow and a blue street, for the blends that take a hue or a saturation from below. */
let coloredStreets: LabGround;

/** A basemap's ground with the streets (the first at STREET_ROWS[0]) and the name drawn over its land, as a picture. */
function streetGround(ground: LabGround, colors: [string, string], name: string): LabGround {
  const canvas = document.createElement("canvas");
  canvas.width = MAP.width;
  canvas.height = MAP.height;
  const context = canvas.getContext("2d")!;
  context.fillStyle = ground.color;
  context.fillRect(0, 0, MAP.width, MAP.height);
  STREET_ROWS.forEach((y, i) => {
    context.fillStyle = colors[i];
    context.fillRect(0, y - STREET_WIDTH / 2, MAP.width, STREET_WIDTH);
  });
  context.fillStyle = name;
  context.font = `700 28px ${LAB_FONT}`;
  context.textAlign = "center";
  context.textBaseline = "middle";
  context.fillText(NAME.text, MAP.width / 2, NAME.y);
  return { ...ground, picture: canvas.toDataURL("image/png") };
}

beforeAll(async () => {
  // The name in the lab's font, loaded before the pictures are drawn.
  await document.fonts.load(`700 28px ${LAB_FONT}`);
  // On the light ground a light grey street (above half of white) and a darker one (below half); on the dark ground
  // streets lighter than its land, the lighter one first.
  streets = streetGround(LAB_GROUNDS.light, ["#b4b4b4", "#7a7a7a"], "#333333");
  darkStreets = streetGround(LAB_GROUNDS.dark, ["#6e6e6e", "#3c3c3c"], "#c8c8c8");
  coloredStreets = streetGround(
    { name: "colored", color: "#b7c9a8", tone: LAB_GROUNDS.light.tone },
    ["#e6b450", "#6a8fc4"],
    "#333333"
  );
});

beforeEach(() => performance.clearResourceTimings());

// The scenes' errors once more: those the map reported after a test changed it.
afterEach(() => {
  expect(closeScenes(scenes)).toEqual([]);
});

async function scene(c: LabCase, ground?: LabGround): Promise<Scene> {
  const drawn = await renderScene(c, ground ? { ground } : {});
  scenes.push(drawn);
  expect(drawn.errors).toEqual([]);
  return drawn;
}

const vector = (id: string, style: JsonObject, geometry: "polygon" | "line" = "polygon"): LabCase => ({
  id,
  style: { version: "1.0.0", kind: "vector", ...style },
  geometry,
  zoom: 4,
  fields: {},
});

const rgbOf = (hex: string): Rgb => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) as Rgb;

/** The pixel at a point of the map, in CSS pixels. */
const pixel = (s: Scene, [x, y]: [number, number]): Rgb => readRect(s, { x, y, w: 1, h: 1 })[0];

/** A point of the map rounded to its pixel. */
const at = ({ x, y }: { x: number; y: number }): [number, number] => [Math.round(x), Math.round(y)];

/** The ground on a row, read where no shape is. */
const groundAt = (s: Scene, y: number): Rgb => pixel(s, [GROUND_X, y]);

const multiply = (a: Rgb, b: Rgb): Rgb => a.map((c, i) => (c * b[i]) / 255) as Rgb;
const screen = (a: Rgb, b: Rgb): Rgb => a.map((c, i) => 255 - ((255 - c) * (255 - b[i])) / 255) as Rgb;
const halfway = (a: Rgb, b: Rgb): Rgb => a.map((c, i) => (c + b[i]) / 2) as Rgb;
/** Overlay of the color `a` over the ground `b`: multiplied twice where the ground's channel is below half, screened
 * twice where it is at or above half (W3C hard light with the two swapped). */
const overlay = (a: Rgb, b: Rgb): Rgb =>
  a.map((c, i) =>
    2 * b[i] < 255 ? (2 * c * b[i]) / 255 : 255 - (2 * (255 - c) * (255 - b[i])) / 255
  ) as Rgb;
/** Luminosity as the W3C formulas weigh it, on the scale of the channels given. */
const lum = ([r, g, b]: number[]) => 0.3 * r + 0.59 * g + 0.11 * b;
/** Color of `a` over the ground `b` (W3C SetLum): the color moved by the difference of the two luminosities, then
 * pulled toward its luminosity where a channel left 0 to 1, so its hue and saturation stay and its luminosity is the
 * ground's. */
function color(a: Rgb, b: Rgb): Rgb {
  const out = setLum(
    a.map((c) => c / 255),
    lum(b.map((c) => c / 255))
  );
  return out.map((c) => c * 255) as Rgb;
}

/** Add (plus-lighter): the two colors added, each channel at most 255. */
const add = (a: Rgb, b: Rgb): Rgb => a.map((c, i) => Math.min(255, c + b[i])) as Rgb;
/** Luminosity of `a` over the ground `b`: the ground's hue and saturation with the luminosity of `a`, which is Color
 * with the two swapped. */
const luminosity = (a: Rgb, b: Rgb): Rgb => color(b, a);
/** The hue of a color in degrees, null for a grey (channels within 2 of each other). */
function hue([r, g, b]: Rgb): number | null {
  const [x, n] = [Math.max(r, g, b), Math.min(r, g, b)];
  if (x - n <= 2) return null;
  const d = x - n;
  const h = x === r ? ((g - b) / d) % 6 : x === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return (h * 60 + 360) % 360;
}

/** The W3C separable blends of a channel of the layer `s` over the ground `b`, both 0 to 1. Dodge and burn keep their
 * divisor above zero as MapLibre's shader does, which gives the formulas' own results at 0 and 1. */
const SEPARABLE: Record<string, (s: number, b: number) => number> = {
  darken: (s, b) => Math.min(s, b),
  lighten: (s, b) => Math.max(s, b),
  "color-burn": (s, b) => 1 - Math.min(1, (1 - b) / Math.max(s, 1e-3)),
  "color-dodge": (s, b) => Math.min(1, b / Math.max(1 - s, 1e-3)),
  // Multiplied by twice the layer where it is below half, screened above.
  "hard-light": (s, b) => (s < 0.5 ? 2 * s * b : 1 - (1 - b) * (2 - 2 * s)),
  "soft-light": (s, b) => {
    const d = b <= 0.25 ? ((16 * b - 12) * b + 4) * b : Math.sqrt(b);
    return s < 0.5 ? b - (1 - 2 * s) * b * (1 - b) : b + (2 * s - 1) * (d - b);
  },
  difference: (s, b) => Math.abs(s - b),
  exclusion: (s, b) => s + b - 2 * s * b,
};

/** A color moved to the luminosity `l`, then pulled toward it where a channel left 0 to 1 (W3C SetLum), 0 to 1. */
function setLum(c: number[], l: number): number[] {
  let out = c.map((v) => v + (l - lum(c)));
  const [n, x] = [Math.min(...out), Math.max(...out)];
  if (n < 0) out = out.map((v) => l + ((v - l) * l) / (l - n));
  if (x > 1) out = out.map((v) => l + ((v - l) * (1 - l)) / (x - l));
  return out;
}
/** A color's saturation set to `s` with its hue kept (W3C SetSat); a grey has no hue and gives black. */
function setSat(c: number[], s: number): number[] {
  const [n, x] = [Math.min(...c), Math.max(...c)];
  return x > n ? c.map((v) => ((v - n) * s) / (x - n)) : [0, 0, 0];
}
const sat = (c: number[]) => Math.max(...c) - Math.min(...c);

/** The layer's color `a` over the ground `b` in a blend of SEPARABLE, `hue` or `saturation`, by the W3C formulas. */
function blendOf(mode: string, a: Rgb, b: Rgb): Rgb {
  const [s, d] = [a, b].map((c) => c.map((v) => v / 255));
  const separable = SEPARABLE[mode];
  const out = separable
    ? s.map((v, i) => separable(v, d[i]))
    : mode === "hue"
      ? setLum(setSat(s, sat(d)), lum(d))
      : setLum(setSat(d, sat(s)), lum(d));
  return out.map((v) => v * 255) as Rgb;
}

/** A pixel against the color a formula gives, both in the message where they differ. */
function expectNear(drawn: Rgb, want: Rgb, what: string): void {
  const rounded = want.map(Math.round);
  expect(distance(drawn, want) <= TOLERANCE, `${what}: drawn ${drawn}, want ${rounded}`).toBe(true);
}

/** A ring of a square around a pixel, as map coordinates, counterclockwise on the map. */
function square(s: Scene, [x, y]: [number, number], side: number): number[][] {
  const at = (px: number, py: number) => s.map.unproject([px, py]).toArray();
  const h = side / 2;
  const ring = [at(x - h, y - h), at(x - h, y + h), at(x + h, y + h), at(x + h, y - h)];
  return [...ring, ring[0]];
}

const polygons = (s: Scene, squares: Array<{ at: [number, number]; side: number }>): GeoJSON.Feature[] =>
  squares.map(({ at, side }, i) => ({
    type: "Feature",
    id: i + 1,
    properties: {},
    geometry: { type: "Polygon", coordinates: [square(s, at, side)] },
  }));

/** Draws `features` in place of the scene's samples and waits until the map has drawn them. */
async function draw(s: Scene, features: GeoJSON.Feature[]): Promise<void> {
  const source = Object.keys(s.compiled!.sources)[0];
  const idle = s.map.once("idle");
  (s.map.getSource(source) as GeoJSONSource).setData({ type: "FeatureCollection", features });
  await idle;
}

/** Compiles a vector style over `features` and draws it on the scene's map, below the layer `beforeId` or on top. */
async function addLayer(
  s: Scene,
  id: string,
  style: JsonObject,
  geometry: "point" | "line" | "polygon",
  features: GeoJSON.Feature[],
  beforeId?: string
): Promise<void> {
  const compiled = compileLayer({
    id,
    style: { version: "1.0.0", kind: "vector", ...style } as LayerStyle,
    geometry,
    source: { type: "points", id, data: { type: "FeatureCollection", features } },
  });
  const idle = s.map.once("idle");
  applyCompiled(s.map, null, compiled, { beforeId });
  await idle;
  expect(s.errors).toEqual([]);
}

/** A line between two pixels of the map. */
const lineBetween = (s: Scene, from: [number, number], to: [number, number]): GeoJSON.Feature => ({
  type: "Feature",
  id: 1,
  properties: {},
  geometry: {
    type: "LineString",
    coordinates: [s.map.unproject(from).toArray(), s.map.unproject(to).toArray()],
  },
});

/** The square most cases draw: across both streets and the name, its edges at x 200 and 440. */
const AREA = { at: [320, 240] as [number, number], side: 240 };
const INSIDE_X = 320;

/** The blend properties of the scene's layers, by layer id. */
const blendsOf = (s: Scene) =>
  Object.fromEntries(
    (s.compiled?.layers ?? []).map((l) => [
      l.id,
      Object.entries((l.paint ?? {}) as Record<string, unknown>).find(([k]) =>
        k.endsWith("-layer-blend")
      )?.[1],
    ])
  );

const linux = navigator.userAgent.includes("Linux");

/** The scene against its screenshot baseline, on Linux only (baselines are made there). */
async function matchesScreenshot(s: Scene, name: string): Promise<void> {
  if (linux) await expect(s.root).toMatchScreenshot(name);
}

describe("blend over the basemap (spec 4.7)", () => {
  const area = (blend?: string, extra: JsonObject = {}): JsonObject => ({
    ...(blend ? { blend } : {}),
    ...extra,
    symbol: { fill: { color: FILL }, outline: false },
  });

  it("an area in normal covers the streets; in multiply each pixel is the product of its color and the ground", async () => {
    const normal = await scene(vector("blend-area-normal", area()), streets);
    await draw(normal, polygons(normal, [AREA]));
    for (const y of STREET_ROWS)
      expectNear(pixel(normal, [INSIDE_X, y]), rgbOf(FILL), `normal over the street at ${y}`);
    await matchesScreenshot(normal, "blend-area-normal");

    const s = await scene(vector("blend-area-multiply", area("multiply")), streets);
    expect(blendsOf(s)).toEqual({ "blend-area-multiply-fill": "multiply" });
    await draw(s, polygons(s, [AREA]));
    for (const y of [PLAIN_ROW, ...STREET_ROWS])
      expectNear(pixel(s, [INSIDE_X, y]), multiply(rgbOf(FILL), groundAt(s, y)), `multiply at row ${y}`);
    // The streets show through: darker than the area over the plain ground, the darker street the darkest.
    const [plain, light, dark] = [PLAIN_ROW, ...STREET_ROWS].map((y) => pixel(s, [INSIDE_X, y]));
    for (let i = 0; i < 3; i++) {
      expect(light[i]).toBeLessThan(plain[i]);
      expect(dark[i]).toBeLessThan(light[i]);
    }
    await matchesScreenshot(s, "blend-area-multiply");
  });

  it("at layer opacity 0.5 a multiplied area lies halfway between the ground and the product", async () => {
    const s = await scene(vector("blend-opacity", area("multiply", { opacity: 0.5 })), streets);
    await draw(s, polygons(s, [AREA]));
    for (const y of [PLAIN_ROW, ...STREET_ROWS]) {
      const ground = groundAt(s, y);
      expectNear(pixel(s, [INSIDE_X, y]), halfway(ground, multiply(rgbOf(FILL), ground)), `row ${y}`);
    }
  });

  it("overlapping areas of one layer do not darken each other", async () => {
    const s = await scene(vector("blend-overlap", area("multiply")), streets);
    // Two squares across the streets, overlapping between x 270 and 370.
    await draw(
      s,
      polygons(s, [
        { at: [270, 240], side: 200 },
        { at: [370, 240], side: 200 },
      ])
    );
    for (const y of [PLAIN_ROW, ...STREET_ROWS]) {
      const want = multiply(rgbOf(FILL), groundAt(s, y));
      expectNear(pixel(s, [200, y]), want, `the first square alone at row ${y}`);
      expectNear(pixel(s, [440, y]), want, `the second square alone at row ${y}`);
      expectNear(pixel(s, [320, y]), want, `the overlap at row ${y}`);
    }
  });

  it("an outline mixes over the mixed fill: its inner half is darker than its outer half", async () => {
    const OUTLINE = "#2166ac";
    const style = {
      blend: "multiply",
      symbol: { fill: { color: FILL }, outline: { color: OUTLINE, width: 4 } },
    };
    const s = await scene(vector("blend-outline", style), streets);
    expect(blendsOf(s)).toEqual({ "blend-outline-fill": "multiply", "blend-outline-outline": "multiply" });
    await draw(s, polygons(s, [AREA]));
    const ground = groundAt(s, PLAIN_ROW);
    // The left edge at x 200: the outline from 198 to 202, its pixels 198 and 199 over the ground, 200 and 201 over
    // the fill. Pixel 199 also holds the fill's antialiased edge: the outer half is read at 198, the inner at 201.
    const outer = pixel(s, [198, PLAIN_ROW]);
    const inner = pixel(s, [201, PLAIN_ROW]);
    expectNear(outer, multiply(rgbOf(OUTLINE), ground), "outer half");
    expectNear(inner, multiply(rgbOf(OUTLINE), multiply(rgbOf(FILL), ground)), "inner half");
    // Darker: no channel lighter, all of them together less (the fill's red is close to white and darkens it little).
    for (let i = 0; i < 3; i++) expect(inner[i]).toBeLessThanOrEqual(outer[i]);
    expect(inner[0] + inner[1] + inner[2]).toBeLessThan(outer[0] + outer[1] + outer[2]);
    await matchesScreenshot(s, "blend-outline");
  });

  it("a white casing disappears in multiply; in normal it covers the streets", async () => {
    const LINE = "#2166ac";
    const line = (blend?: string): JsonObject => ({
      ...(blend ? { blend } : {}),
      symbol: { line: { color: LINE, width: 6 }, casing: { color: "#ffffff", width: 4 } },
    });
    // A vertical line at x 320 across the streets: the line from 317 to 323, the casing 4 px on each side of it.
    const vertical = (s: Scene): GeoJSON.Feature[] => [
      {
        type: "Feature",
        id: 1,
        properties: {},
        geometry: {
          type: "LineString",
          coordinates: [s.map.unproject([320, 40]).toArray(), s.map.unproject([320, 440]).toArray()],
        },
      },
    ];
    const CASING_X = 315;
    const normal = await scene(vector("blend-casing-normal", line(), "line"), streets);
    await draw(normal, vertical(normal));
    for (const y of STREET_ROWS) expectNear(pixel(normal, [CASING_X, y]), WHITE, `normal casing at ${y}`);

    const s = await scene(vector("blend-casing-multiply", line("multiply"), "line"), streets);
    expect(blendsOf(s)).toEqual({
      "blend-casing-multiply-casing": "multiply",
      "blend-casing-multiply-line": "multiply",
    });
    await draw(s, vertical(s));
    for (const y of [PLAIN_ROW, ...STREET_ROWS]) {
      const ground = groundAt(s, y);
      expectNear(pixel(s, [CASING_X, y]), ground, `the casing at row ${y} is the ground`);
      expectNear(pixel(s, [INSIDE_X, y]), multiply(rgbOf(LINE), ground), `the line at row ${y}`);
    }
  });

  it("overlay multiplies over the dark street and screens over the light one", async () => {
    const s = await scene(vector("blend-overlay", area("overlay")), streets);
    expect(blendsOf(s)).toEqual({ "blend-overlay-fill": "overlay" });
    await draw(s, polygons(s, [AREA]));
    // The two streets fall into the formula's two branches: the light one above half of white, the dark one below.
    const [light, dark] = STREET_ROWS.map((y) => groundAt(s, y));
    for (let i = 0; i < 3; i++) {
      expect(2 * light[i]).toBeGreaterThanOrEqual(255);
      expect(2 * dark[i]).toBeLessThan(255);
    }
    for (const y of [PLAIN_ROW, ...STREET_ROWS])
      expectNear(pixel(s, [INSIDE_X, y]), overlay(rgbOf(FILL), groundAt(s, y)), `overlay at row ${y}`);
  });

  it("color keeps the area's hue and saturation with the luminosity of the ground below", async () => {
    const s = await scene(vector("blend-color", area("color")), streets);
    expect(blendsOf(s)).toEqual({ "blend-color-fill": "color" });
    await draw(s, polygons(s, [AREA]));
    for (const y of [PLAIN_ROW, ...STREET_ROWS]) {
      const ground = groundAt(s, y);
      const drawn = pixel(s, [INSIDE_X, y]);
      expectNear(drawn, color(rgbOf(FILL), ground), `color at row ${y}`);
      // The luminosity is the ground's, within a step.
      expect(Math.abs(lum(drawn) - lum(ground))).toBeLessThanOrEqual(1.5);
    }
  });

  it("screen on the dark basemap lightens: each channel 255 - (255 - a)(255 - b) / 255", async () => {
    // A dark blue: screen over a near black ground lifts a dark color clearly, a light one hardly at all.
    const BLUE = "#2166ac";
    const style = { blend: "screen", symbol: { fill: { color: BLUE }, outline: false } };
    const s = await scene(vector("blend-screen-dark", style), darkStreets);
    await draw(s, polygons(s, [AREA]));
    expect(distance(groundAt(s, PLAIN_ROW), rgbOf(BASEMAP_LAND.dark))).toBeLessThanOrEqual(TOLERANCE);
    for (const y of [PLAIN_ROW, ...STREET_ROWS])
      expectNear(pixel(s, [INSIDE_X, y]), screen(rgbOf(BLUE), groundAt(s, y)), `screen at row ${y}`);
    // Lighter than the color drawn without a blend, by more than the tolerance, and the streets show through: the
    // lighter street the lightest.
    const [plain, light, dark] = [PLAIN_ROW, ...STREET_ROWS].map((y) => pixel(s, [INSIDE_X, y]));
    expect(distance(plain, rgbOf(BLUE))).toBeGreaterThan(TOLERANCE);
    for (let i = 0; i < 3; i++) {
      expect(dark[i]).toBeGreaterThan(plain[i]);
      expect(light[i]).toBeGreaterThan(dark[i]);
    }
    await matchesScreenshot(s, "blend-screen-dark");
  });

  it("Add on the dark basemap adds the colors: two areas and a line add up where they overlap, toward white", async () => {
    // Two lights of two layers overlapping between x 270 and 370, and a line of a third layer down through the overlap
    // at x 320, all three in Add.
    const FIRST = "#a0641e";
    const SECOND = "#1e64a0";
    const LINE = "#3c3c3c";
    const light = (fill: string): JsonObject => ({
      blend: "plus-lighter",
      symbol: { fill: { color: fill }, outline: false },
    });
    const s = await scene(vector("blend-add", light(FIRST)), darkStreets);
    expect(blendsOf(s)).toEqual({ "blend-add-fill": "plus-lighter" });
    await draw(s, polygons(s, [{ at: [270, 240], side: 200 }]));
    await addLayer(
      s,
      "blend-add-second",
      light(SECOND),
      "polygon",
      polygons(s, [{ at: [370, 240], side: 200 }])
    );
    await addLayer(
      s,
      "blend-add-line",
      { blend: "plus-lighter", symbol: { line: { color: LINE, width: 6 } } },
      "line",
      [lineBetween(s, [320, 40], [320, 440])]
    );
    expect(s.map.getPaintProperty("blend-add-second-fill", "fill-layer-blend")).toBe("plus-lighter");
    expect(s.map.getPaintProperty("blend-add-line-line", "line-layer-blend")).toBe("plus-lighter");
    const [first, second, line] = [FIRST, SECOND, LINE].map(rgbOf);
    for (const y of [PLAIN_ROW, ...STREET_ROWS]) {
      const ground = groundAt(s, y);
      const alone = [pixel(s, [200, y]), pixel(s, [440, y])];
      expectNear(alone[0], add(first, ground), `the first area alone at row ${y}`);
      expectNear(alone[1], add(second, ground), `the second area alone at row ${y}`);
      const overlap = pixel(s, [295, y]);
      expectNear(overlap, add(add(first, second), ground), `the overlap at row ${y}`);
      // Lighter than either area alone: no channel darker (a channel at 255 stays there), all of them together more.
      const sum = (c: Rgb) => c[0] + c[1] + c[2];
      for (const one of alone) {
        for (let i = 0; i < 3; i++) expect(overlap[i], `row ${y}`).toBeGreaterThanOrEqual(one[i]);
        expect(sum(overlap), `row ${y}`).toBeGreaterThan(sum(one) + TOLERANCE);
      }
      expectNear(
        pixel(s, [320, y]),
        add(line, add(add(first, second), ground)),
        `the line over the overlap at ${y}`
      );
    }
    // The line alone over the plain ground, above the areas.
    expectNear(pixel(s, [320, 100]), add(line, groundAt(s, 100)), "the line alone");
    // Where all three add up past 255, white.
    expectNear(pixel(s, [320, PLAIN_ROW]), WHITE, "the line over the overlap on the plain ground");
    await matchesScreenshot(s, "blend-add-dark");
  });

  it("with terrain the multiplied area still holds the product at the scene's center", async () => {
    const s = await scene(vector("blend-terrain", area("multiply")), streets);
    await draw(s, polygons(s, [AREA]));
    // Terrain of the lab's cone tiles, as the raster lab sets it up: the map draws on a mesh of their heights.
    s.map.addSource("terrain", {
      type: "raster-dem",
      tiles: [`${location.origin}/lab-raster/cone/{z}/{x}/{y}.webp`],
      tileSize: tiles.cone.size,
      encoding: "custom",
      ...tiles.cone.encoding,
    });
    const idle = s.map.once("idle");
    s.map.setTerrain({ source: "terrain" });
    s.map.jumpTo({ pitch: 55 });
    await idle;
    expect(s.map.getTerrain()).not.toBeNull();
    expect(s.errors).toEqual([]);
    const center: [number, number] = [MAP.width / 2, MAP.height / 2];
    expectNear(pixel(s, center), multiply(rgbOf(FILL), rgbOf(BASEMAP_LAND.light)), "multiply at the center");
  });

  // Circles stand on the terrain; fills and the ground are drawn onto it. With a point layer above a multiplied area,
  // the area mixes with the ground as it does without terrain. With the point layer below it, the area draws under
  // terrain in its own color, unmixed and over the circles, as with normal (spec 4.7): the "below" case and its
  // screenshot record that limit, not the look a blend is meant to give.
  const TERRAIN_CASES = {
    below: {
      name: "with terrain a multiplied area above a point layer draws unmixed, in its own color (the 3D limit)",
      screenshot: "blend-terrain-points-below-draws-unmixed",
    },
    above: {
      name: "with terrain a multiplied area below a point layer mixes as without terrain",
      screenshot: "blend-terrain-points-above",
    },
  } as const;
  for (const order of ["below", "above"] as const)
    it(TERRAIN_CASES[order].name, async () => {
      const id = `blend-terrain-points-${order}`;
      const s = await scene(vector(id, area("multiply")), streets);
      await draw(s, polygons(s, [AREA]));
      const center: [number, number] = [MAP.width / 2, MAP.height / 2];
      // Two blue circles on the area, left and right of the center on its row.
      const MARKER = "#2166ac";
      const places = [center[0] - 70, center[0] + 70].map((px) => s.map.unproject([px, center[1]]));
      await addLayer(
        s,
        `${id}-points`,
        { symbol: { marker: { color: MARKER, size: 20 }, outline: false } },
        "point",
        places.map((place, i) => ({
          type: "Feature",
          id: i + 1,
          properties: {},
          geometry: { type: "Point", coordinates: place.toArray() },
        })),
        order === "below" ? `${id}-fill` : undefined
      );
      const ids = (s.map.getStyle().layers ?? []).map((l) => l.id);
      const [points, fill] = [`${id}-points-marker`, `${id}-fill`].map((l) => ids.indexOf(l));
      expect([points >= 0 && fill >= 0, points < fill]).toEqual([true, order === "below"]);
      // Without terrain: the area mixes over the ground, and over the circles where they are below it.
      const product = multiply(rgbOf(FILL), rgbOf(BASEMAP_LAND.light));
      const circle = order === "below" ? multiply(rgbOf(FILL), rgbOf(MARKER)) : rgbOf(MARKER);
      const flat = pixel(s, center);
      expectNear(flat, product, "the center without terrain");
      for (const place of places)
        expectNear(pixel(s, at(s.map.project(place))), circle, "a circle without terrain");

      s.map.addSource("terrain", {
        type: "raster-dem",
        tiles: [`${location.origin}/lab-raster/cone/{z}/{x}/{y}.webp`],
        tileSize: tiles.cone.size,
        encoding: "custom",
        ...tiles.cone.encoding,
      });
      const idle = s.map.once("idle");
      s.map.setTerrain({ source: "terrain" });
      s.map.jumpTo({ pitch: 55 });
      await idle;
      expect(s.map.getTerrain()).not.toBeNull();
      expect(s.errors).toEqual([]);
      // The circles where they stand on the terrain, clear of the center.
      const onTerrain = places.map((place) => {
        const point = at(s.map.project(place));
        expect(
          Math.hypot(point[0] - center[0], point[1] - center[1]),
          "a circle clear of the center"
        ).toBeGreaterThan(30);
        return pixel(s, point);
      });
      if (order === "above") {
        expectNear(pixel(s, center), flat, "the center with terrain, as without");
        for (const drawn of onTerrain) expectNear(drawn, rgbOf(MARKER), "a circle with terrain");
      } else {
        // The limit: the area's own color at the center and over the circles, as with normal.
        expectNear(pixel(s, center), rgbOf(FILL), "the center with terrain");
        for (const drawn of onTerrain) expectNear(drawn, rgbOf(FILL), "a circle with terrain");
      }
      await matchesScreenshot(s, TERRAIN_CASES[order].screenshot);
    });

  // A basemap's land, the scene's buildings (drawn from zoom 14) and a block of labels, under project layers placed by
  // the renderer with terrain on.
  const LAND = "#c8e0b0";
  /** The scene's map with that basemap in place of the scene's layer, and the renderer's placement of `layers` on it
   * at a zoom, tilted over terrain. With `names`, the basemap draws names among its areas and lines: a symbol layer
   * right above the land, two road layers above it. */
  async function placedOnTerrain(s: Scene, buildings: boolean, names = false) {
    removeCompiled(s.map, s.compiled!);
    s.map.addSource("base-land", {
      type: "geojson",
      data: {
        type: "Feature",
        properties: {},
        geometry: { type: "Polygon", coordinates: [square(s, [320, 240], 4000)] },
      },
    });
    s.map.addLayer({ id: "base-land", type: "fill", source: "base-land", paint: { "fill-color": LAND } });
    // Vector tiles without features: a symbol layer splits the terrain's drape whether it draws text or not.
    s.map.addSource("base-tiles", { type: "vector", tiles: [`${location.origin}/lab-h3/{z}/{x}/{y}.pbf`] });
    if (names) {
      s.map.addLayer({
        id: "base-names",
        type: "symbol",
        source: "base-tiles",
        "source-layer": "default",
        layout: { "text-field": "Lindenallee", "text-font": ["Noto Sans Regular"] },
      });
      for (const id of ["base-road", "base-road-2"])
        s.map.addLayer({ id, type: "line", source: "base-tiles", "source-layer": "default" });
    }
    if (buildings) s.map.addLayer(buildingsLayer("base-tiles", "#dddddd", 0.9));
    s.map.addLayer({
      id: "base-label",
      type: "symbol",
      source: "base-tiles",
      "source-layer": "default",
      layout: { "text-field": "Lindenallee", "text-font": ["Noto Sans Regular"] },
    });
    s.map.addSource("terrain", {
      type: "raster-dem",
      tiles: [`${location.origin}/lab-raster/cone/{z}/{x}/{y}.webp`],
      tileSize: tiles.cone.size,
      encoding: "custom",
      ...tiles.cone.encoding,
    });
    const anchors = basemapAnchorsOf(s.map);
    expect(anchors.labels).toBe("base-label");
    let state: MapLayersState | null = null;
    return async (layers: RenderLayer[], zoom: number) => {
      const idle = s.map.once("idle");
      s.map.setTerrain({ source: "terrain" });
      s.map.jumpTo({ zoom, pitch: 55 });
      state = syncMapLayers(s.map, state, layers, {
        locale: "en",
        anchors,
        ...(buildings ? { ground: BUILDINGS_LAYER } : {}),
        terrain: true,
      });
      await idle;
      expect(s.errors).toEqual([]);
      return (s.map.getStyle().layers ?? []).map((l) => l.id);
    };
  }

  /** A project layer on top: an area of `color` over the square of `side` at the map's center. */
  const onTop = (s: Scene, key: string, color: string, side: number, blend?: string): RenderLayer => ({
    key,
    style: {
      version: "1.0.0",
      kind: "vector",
      ...(blend ? { blend } : {}),
      symbol: { fill: { color }, outline: false },
    } as LayerStyle,
    geometry: "polygon",
    entry: {},
    source: {
      type: "points",
      id: key,
      data: { type: "FeatureCollection", features: polygons(s, [{ at: [320, 240], side }]) },
    },
  });

  // With terrain the multiplied area's fill stays below the labels, so it mixes with the land at every zoom.
  for (const buildings of [true, false])
    it(`with terrain a multiplied area on top mixes with the land below and above zoom 14 (buildings ${buildings ? "on" : "off"})`, async () => {
      const s = await scene(vector("blend-terrain-on-top", area("multiply")), streets);
      const place = await placedOnTerrain(s, buildings);
      const layer = onTop(s, "on-top", FILL, 2000, "multiply");
      const center: [number, number] = [MAP.width / 2, MAP.height / 2];
      const product = multiply(rgbOf(FILL), rgbOf(LAND));
      for (const zoom of [12, 15, 13]) {
        const ids = await place([layer], zoom);
        expectNear(pixel(s, center), product, `zoom ${zoom}: the center`);
        expectNear(pixel(s, [center[0], 420]), product, `zoom ${zoom}: the near ground`);
        expect(ids.indexOf("on-top-fill"), `zoom ${zoom}: the fill below the labels`).toBeLessThan(
          ids.indexOf("base-label")
        );
      }
    });

  // Names among the basemap's areas and lines split the terrain's drape: they move up to right below the place the
  // blended area goes below, so that it mixes with the land below them.
  for (const position of [undefined, "below_labels"] as const)
    it(`with terrain a multiplied area ${position ? "below the labels" : "on top"} mixes with the land under names drawn among the basemap's areas and lines`, async () => {
      const s = await scene(vector(`blend-terrain-names-${position ?? "top"}`, area("multiply")), streets);
      const place = await placedOnTerrain(s, true, true);
      const center: [number, number] = [MAP.width / 2, MAP.height / 2];
      const product = multiply(rgbOf(FILL), rgbOf(LAND));
      const layer = { ...onTop(s, "blended", FILL, 2000, "multiply"), entry: position ? { position } : {} };
      for (const zoom of [12, 15]) {
        const ids = await place([layer], zoom);
        expectNear(pixel(s, center), product, `zoom ${zoom}: the center`);
        expectNear(pixel(s, [center[0], 420]), product, `zoom ${zoom}: the near ground`);
        expect(ids.indexOf("base-names"), `zoom ${zoom}: ${ids.join(" ")}`).toBeGreaterThan(
          ids.indexOf("blended-fill")
        );
      }
    });

  // The same layer moved from below the labels to on top is placed again without a new compile of its data: made
  // once, before the camera tilts, its square covers the map's center in both places.
  it("with terrain a multiplied area moved from below the labels to on top keeps mixing with the land", async () => {
    const s = await scene(vector("blend-terrain-position", area("multiply")), streets);
    const place = await placedOnTerrain(s, true);
    const center: [number, number] = [MAP.width / 2, MAP.height / 2];
    const product = multiply(rgbOf(FILL), rgbOf(LAND));
    const area2 = onTop(s, "blended", FILL, 2000, "multiply");
    for (const entry of [{ position: "below_labels" as const }, {}])
      for (const zoom of [12, 15]) {
        await place([{ ...area2, entry }], zoom);
        expectNear(pixel(s, center), product, `${entry.position ?? "top"}, zoom ${zoom}: the center`);
      }
  });

  it("with terrain a multiplied area on top over markers, a plain area and another blended area, all on top, mixes with them and the land at zoom 12 and 15", async () => {
    const s = await scene(vector("blend-terrain-stack", area("multiply")), streets);
    const place = await placedOnTerrain(s, true);
    const BELOW = "#9ecae1";
    // Measured at the zoom 12 they are first drawn at: the plain area covers the center, the other blended area lies
    // right of it, the markers left of it, and the multiplied area reaches beyond them all.
    s.map.jumpTo({ zoom: 12 });
    const at = (x: number) => s.map.unproject([x, MAP.height / 2]).toArray();
    const markers: RenderLayer = {
      key: "markers",
      style: {
        version: "1.0.0",
        kind: "vector",
        symbol: { marker: { color: "#2166ac", size: 20 }, outline: false },
      } as LayerStyle,
      geometry: "point",
      entry: {},
      source: {
        type: "points",
        id: "markers",
        data: {
          type: "FeatureCollection",
          features: [
            { type: "Feature", id: 1, properties: {}, geometry: { type: "Point", coordinates: at(200) } },
          ],
        },
      },
    };
    const other = onTop(s, "other", "#fdd0a2", 80, "multiply");
    other.source = {
      type: "points",
      id: "other",
      data: { type: "FeatureCollection", features: polygons(s, [{ at: [480, 240], side: 80 }]) },
    };
    const layers = [onTop(s, "over", FILL, 2000, "multiply"), markers, onTop(s, "under", BELOW, 40), other];
    const center: [number, number] = [MAP.width / 2, MAP.height / 2];
    for (const zoom of [12, 15]) {
      const ids = await place(layers, zoom);
      expectNear(
        pixel(s, [40, center[1]]),
        multiply(rgbOf(FILL), rgbOf(LAND)),
        `zoom ${zoom}: over the land`
      );
      expectNear(pixel(s, center), multiply(rgbOf(FILL), rgbOf(BELOW)), `zoom ${zoom}: over the plain area`);
      const order = ["other-fill", "under-fill", "over-fill", "base-label", "markers-marker"].map((id) =>
        ids.indexOf(id)
      );
      expect(order, `zoom ${zoom}: ${ids.join(" ")}`).toEqual([...order].sort((a, b) => a - b));
    }
  });
});

/** Darken, lighten, burn, dodge, the two lights, difference, exclusion, hue and saturation, each with a ground and a
 * fill that show it: light colors on the light ground darken; dark ones on the dark ground lighten; the land's own
 * color in difference and exclusion, so the plain ground turns black and the streets and the name show; the colored
 * ground for the blends that take a hue or a saturation from below, which a grey ground leaves grey. */
const MODES: Array<{ blend: string; ground: () => LabGround; fill: string }> = [
  { blend: "darken", ground: () => streets, fill: "#fdae61" },
  { blend: "color-burn", ground: () => streets, fill: "#fdae61" },
  { blend: "lighten", ground: () => darkStreets, fill: "#2166ac" },
  { blend: "color-dodge", ground: () => darkStreets, fill: "#2166ac" },
  { blend: "soft-light", ground: () => streets, fill: "#2166ac" },
  { blend: "hard-light", ground: () => streets, fill: "#2166ac" },
  { blend: "difference", ground: () => streets, fill: BASEMAP_LAND.light },
  { blend: "exclusion", ground: () => streets, fill: BASEMAP_LAND.light },
  { blend: "hue", ground: () => coloredStreets, fill: "#2166ac" },
  { blend: "saturation", ground: () => coloredStreets, fill: "#d7301f" },
];

describe("darken to saturation over the basemap (spec 4.7)", () => {
  /** A purple whose channels lie on both sides of half, for the blends that switch there. */
  const LINE = "#7b3294";
  /** Where the area is read, clear of the line down its middle at x 320. */
  const AREA_X = 260;

  for (const { blend, ground, fill } of MODES)
    it(`${blend}: an area and a line each mix by the formula, the line over the mixed area`, async () => {
      const id = `blend-${blend}`;
      const s = await scene(
        vector(id, { blend, symbol: { fill: { color: fill }, outline: false } }),
        ground()
      );
      expect(blendsOf(s)).toEqual({ [`${id}-fill`]: blend });
      await draw(s, polygons(s, [AREA]));
      await addLayer(s, `${id}-line`, { blend, symbol: { line: { color: LINE, width: 6 } } }, "line", [
        lineBetween(s, [320, 40], [320, 440]),
      ]);
      expect(s.map.getPaintProperty(`${id}-line-line`, "line-layer-blend")).toBe(blend);
      const [area, line] = [fill, LINE].map(rgbOf);
      for (const y of [PLAIN_ROW, ...STREET_ROWS]) {
        const below = groundAt(s, y);
        const mixed = blendOf(blend, area, below);
        expectNear(pixel(s, [AREA_X, y]), mixed, `the area at row ${y}`);
        expectNear(pixel(s, [320, y]), blendOf(blend, line, mixed), `the line over the area at row ${y}`);
      }
      expectNear(pixel(s, [320, 100]), blendOf(blend, line, groundAt(s, 100)), "the line alone");
      // The blend shows: somewhere on the area the drawn color is not the fill's own.
      expect([PLAIN_ROW, ...STREET_ROWS].some((y) => distance(pixel(s, [AREA_X, y]), area) > TOLERANCE)).toBe(
        true
      );
      if (blend === "difference")
        // Where the area's color is the ground's, nothing differs: black.
        expectNear(pixel(s, [AREA_X, PLAIN_ROW]), [0, 0, 0], "the plain ground in difference");
      await matchesScreenshot(s, id);
    });
});

describe("a raster image blended over a polygon (spec 4.7)", () => {
  // The raster service's picture of the paletted fixture (make_tiles.py): eight blocks of 32 px in its top row, white,
  // white, grey, grey, green, blue, black and orange, transparent no data around them. The lab answers every tile
  // address with it, drawn 256 px wide, so the tile whose top left corner is at the map's center and the one left of
  // it hold the same blocks.
  const BLOCK = 32;
  const TILE = 256;
  const image = (id: string, blend?: string): LabCase => ({
    id,
    style: { version: "1.0.0", kind: "raster", resampling: "nearest", ...(blend ? { blend } : {}) },
    geometry: "polygon",
    zoom: 12,
    fields: {},
    source: {
      type: "raster",
      id: "raster",
      tiles: `${location.origin}/lab-raster/paletted-image/{z}/{x}/{y}.webp`,
      coverage: `${location.origin}/lab-raster/none`,
    } satisfies CompileInput["source"],
    tileSize: TILE,
  });

  it("each pixel is the product of the polygon's color and the image's; white and no data leave the polygon's color", async () => {
    const s = await scene(image("blend-raster", "multiply"));
    expect(blendsOf(s)).toEqual({ "blend-raster-raster": "multiply" });
    const { x, y } = s.map.project([0, 0]);
    // A polygon below the image over the tile at the map's center, clear of the tile left of it.
    const polygon = compileLayer({
      id: "below",
      style: {
        version: "1.0.0",
        kind: "vector",
        symbol: { fill: { color: FILL }, outline: false },
      } as LayerStyle,
      geometry: "polygon",
      source: {
        type: "points",
        id: "below",
        data: {
          type: "FeatureCollection",
          features: polygons(s, [{ at: [x + TILE / 2, y + 2 * BLOCK], side: TILE - 8 }]),
        },
      },
    });
    const idle = s.map.once("idle");
    applyCompiled(s.map, null, polygon, { beforeId: "blend-raster-raster" });
    await idle;
    expect(s.errors).toEqual([]);
    const fill = rgbOf(FILL);
    // Each block's middle over the polygon, and the same block of the tile left of it over the white ground, where
    // multiply draws the image as it is.
    for (let k = 0; k < 8; k++) {
      const row = y + BLOCK / 2;
      const over = pixel(s, [x + (k + 0.5) * BLOCK, row]);
      const alone = pixel(s, [x - TILE + (k + 0.5) * BLOCK, row]);
      expectNear(over, multiply(fill, alone), `block ${k}`);
    }
    // The white blocks and the transparent no data below the blocks show the polygon's color.
    for (const at of [
      [x + BLOCK / 2, y + BLOCK / 2],
      [x + 1.5 * BLOCK, y + BLOCK / 2],
      [x + TILE / 2, y + 2.5 * BLOCK],
    ] as Array<[number, number]>)
      expectNear(pixel(s, at), fill, `the polygon's color at ${at}`);
    await matchesScreenshot(s, "blend-raster-over-polygon");
  });

  it("in luminosity the image gives the light and shade and the polygon keeps its hue", async () => {
    const s = await scene(image("blend-luminosity", "luminosity"));
    expect(blendsOf(s)).toEqual({ "blend-luminosity-raster": "luminosity" });
    const { x, y } = s.map.project([0, 0]);
    await addLayer(
      s,
      "below",
      { symbol: { fill: { color: FILL }, outline: false } },
      "polygon",
      polygons(s, [{ at: [x + TILE / 2, y + 2 * BLOCK], side: TILE - 8 }]),
      "blend-luminosity-raster"
    );
    const fill = rgbOf(FILL);
    const row = y + BLOCK / 2;
    // Each block over the polygon against the same block of the tile left of it, over the white ground: there the
    // image draws as a grey of its own luminosity, which is all luminosity takes from it.
    const over = [...Array(8).keys()].map((k) => pixel(s, [x + (k + 0.5) * BLOCK, row]));
    for (let k = 0; k < 8; k++) {
      const alone = pixel(s, [x - TILE + (k + 0.5) * BLOCK, row]);
      expect(hue(alone), `block ${k} alone is a grey`).toBeNull();
      expectNear(over[k], luminosity(alone, fill), `block ${k}`);
    }
    // The grey blocks (2 and 3) shade the polygon: darker than its color, in its hue.
    for (const k of [2, 3]) {
      expect(lum(over[k]), `block ${k}`).toBeLessThan(lum(fill) - 20);
      expect(Math.abs(hue(over[k])! - hue(fill)!), `block ${k}: ${over[k]}`).toBeLessThanOrEqual(3);
    }
    // White turns it white, black black; the transparent no data below the blocks leaves the polygon's color.
    expectNear(over[0], WHITE, "white block");
    expectNear(over[6], [0, 0, 0], "black block");
    expectNear(pixel(s, [x + TILE / 2, y + 2.5 * BLOCK]), fill, "no data");
    await matchesScreenshot(s, "blend-luminosity-over-polygon");
  });

  /** The eight blocks' colors as the image draws them without a blend, read once from a scene of its own. */
  let plainBlocks: Promise<Rgb[]> | undefined;
  const blocks = (): Promise<Rgb[]> =>
    (plainBlocks ??= scene(image("blend-raster-plain")).then((s) => {
      const { x, y } = s.map.project([0, 0]);
      return [...Array(8).keys()].map((k) => pixel(s, [x + (k + 0.5) * BLOCK, y + BLOCK / 2]));
    }));

  for (const { blend } of MODES)
    it(`${blend}: each block mixes with the polygon below by the formula, and with the white ground beside it`, async () => {
      const raw = await blocks();
      const id = `blend-raster-${blend}`;
      const s = await scene(image(id, blend));
      expect(blendsOf(s)).toEqual({ [`${id}-raster`]: blend });
      const { x, y } = s.map.project([0, 0]);
      await addLayer(
        s,
        "below",
        { symbol: { fill: { color: FILL }, outline: false } },
        "polygon",
        polygons(s, [{ at: [x + TILE / 2, y + 2 * BLOCK], side: TILE - 8 }]),
        `${id}-raster`
      );
      const fill = rgbOf(FILL);
      const row = y + BLOCK / 2;
      for (let k = 0; k < 8; k++) {
        expectNear(
          pixel(s, [x + (k + 0.5) * BLOCK, row]),
          blendOf(blend, raw[k], fill),
          `block ${k} over the polygon`
        );
        expectNear(
          pixel(s, [x - TILE + (k + 0.5) * BLOCK, row]),
          blendOf(blend, raw[k], WHITE),
          `block ${k} alone`
        );
      }
      // The transparent no data below the blocks leaves the polygon's color.
      expectNear(pixel(s, [x + TILE / 2, y + 2.5 * BLOCK]), fill, "no data");
      await matchesScreenshot(s, `${id}-over-polygon`);
    });
});
