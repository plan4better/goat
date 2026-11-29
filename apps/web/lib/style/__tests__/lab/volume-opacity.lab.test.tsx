// Volumes at each feature's own opacity (3D spec 7.5) on a real map: a tilted view of tall volumes with a lower one in
// front of each, the front ones in a see-through color, at an opacity of their own and at opacity 0. Each check reads
// pixels of the same scene with different features and compares them with each other, as the map's light shades the
// faces.
import type { GeoJSONSource } from "maplibre-gl";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { JsonObject } from "@/lib/style/json";

import { type Rgb, distance, readRect } from "./checks";
import { type LabCase, type Scene, closeScenes, renderScene } from "./scene";

const scenes: Scene[] = [];

beforeEach(() => performance.clearResourceTimings());

afterEach(() => {
  expect(closeScenes(scenes)).toEqual([]);
});

/** How far a drawn channel may be from the one worked out, of 255. */
const TOLERANCE = 4;
const PITCH = 55;
/** The see-through classes' alpha and opacity: `66` of `ff`. */
const ALPHA = 0x66 / 255;

const VOLUMES: LabCase = {
  id: "volume-opacity",
  geometry: "polygon",
  zoom: 15,
  fields: { kind: "string", h: "number" },
  style: {
    version: "1.0.0",
    kind: "vector",
    symbol: { fill: { color: "#999999" }, extrude: { height: { field: "h" } } },
    classify: [
      {
        id: "kind",
        field: "kind",
        method: "categories",
        classes: [
          { values: ["back"], name: "Behind", fill: { color: "#d7301f" } },
          { values: ["glass"], name: "See-through color", fill: { color: "#2166ac66" } },
          { values: ["faint"], name: "Opacity 0.4", fill: { color: "#2166ac", opacity: 0.4 } },
          { values: ["zero"], name: "Opacity 0", fill: { color: "#2166ac", opacity: 0 } },
          { values: ["solid"], name: "Opaque", fill: { color: "#2166ac" } },
        ],
      },
    ],
  } as JsonObject,
};

/** The three columns: a tall volume behind, a lower one in front, in map pixels before the map tilts. */
const COLUMNS = [140, 320, 500];
const BACK = { y: 150, side: 100, height: 400 };
const FRONT = { y: 290, side: 100, height: 150 };

/** A square around a pixel of the untilted map, as map coordinates. */
function square(s: Scene, [x, y]: [number, number], side: number): number[][] {
  const at = (px: number, py: number) => s.map.unproject([px, py]).toArray();
  const h = side / 2;
  const ring = [at(x - h, y - h), at(x - h, y + h), at(x + h, y + h), at(x + h, y - h)];
  return [...ring, ring[0]];
}

type Rings = { back: number[][]; front: number[][] };

/** Each column's squares, worked out on the untilted map. */
const ringsOf = (s: Scene): Rings[] =>
  COLUMNS.map((x) => ({
    back: square(s, [x, BACK.y], BACK.side),
    front: square(s, [x, FRONT.y], FRONT.side),
  }));

/** The volumes: each column's front kind (none where null) and the tall one behind where `backs`. */
function volumes(rings: Rings[], fronts: Array<string | null>, backs: boolean): GeoJSON.Feature[] {
  const out: GeoJSON.Feature[] = [];
  rings.forEach((ring, i) => {
    const add = (kind: string, coordinates: number[][], h: number) =>
      out.push({
        type: "Feature",
        id: out.length + 1,
        properties: { kind, h },
        geometry: { type: "Polygon", coordinates: [coordinates] },
      });
    if (backs) add("back", ring.back, BACK.height);
    const front = fronts[i];
    if (front) add(front, ring.front, FRONT.height);
  });
  return out;
}

/** Draws `features` in place of the scene's own and waits until the map has drawn them. */
async function draw(s: Scene, features: GeoJSON.Feature[]): Promise<void> {
  const source = Object.keys(s.compiled!.sources)[0];
  const idle = s.map.once("idle");
  (s.map.getSource(source) as GeoJSONSource).setData({ type: "FeatureCollection", features });
  await idle;
}

/** The pixels of a column of the map, top to bottom, at `x`. */
const column = (s: Scene, x: number): Rgb[] => readRect(s, { x, y: 0, w: 1, h: 480 }).reverse();

const mix = (a: Rgb, b: Rgb, t: number): Rgb => a.map((c, i) => c * t + b[i] * (1 - t)) as Rgb;

function expectNear(drawn: Rgb, want: Rgb, what: string): void {
  expect(distance(drawn, want) <= TOLERANCE, `${what}: drawn ${drawn}, want ${want.map(Math.round)}`).toBe(
    true
  );
}

const linux = navigator.userAgent.includes("Linux");

describe("volumes at each feature's own opacity", () => {
  it("see-through classes draw over the ground at their opacity and hide the volumes behind them; one at opacity 0 neither draws nor hides", async () => {
    const s = await renderScene(VOLUMES);
    scenes.push(s);
    expect(s.errors).toEqual([]);
    // The squares placed on the untilted map, then the map tilted.
    const rings = ringsOf(s);
    const idle = s.map.once("idle");
    s.map.jumpTo({ pitch: PITCH });
    await idle;

    const read = async (fronts: Array<string | null>, backs: boolean) => {
      await draw(s, volumes(rings, fronts, backs));
      return COLUMNS.map((x) => column(s, x));
    };
    const backs = await read([null, null, null], true);
    const solid = await read(["solid", "solid", "solid"], false);
    const ground = (await read([null, null, null], false))[0];
    const fronts = await read(["glass", "faint", "zero"], false);
    const both = await read(["glass", "faint", "zero"], true);

    COLUMNS.forEach((x, i) => {
      // Rows where the front volume is drawn alone over the ground, and where the one behind is drawn too.
      const front = solid[i].flatMap((p, y) => (distance(p, ground[y]) > 20 ? [y] : []));
      const behind = front.filter((y) => distance(backs[i][y], ground[y]) > 20);
      const alone = front.filter((y) => !behind.includes(y));
      expect(alone.length, `column ${x}: rows of the front volume alone`).toBeGreaterThan(5);
      expect(behind.length, `column ${x}: rows of the front volume over the one behind`).toBeGreaterThan(5);
      const a = alone[Math.floor(alone.length / 2)];
      const b = behind[Math.floor(behind.length / 2)];
      const kind = ["glass", "faint", "zero"][i];
      const t = kind === "zero" ? 0 : ALPHA;
      // Over the ground: the opaque shaded color at the class's opacity, a see-through color as an opacity of its own.
      expectNear(fronts[i][a], mix(solid[i][a], ground[a], t), `${kind} over the ground`);
      if (kind === "zero") {
        // At opacity 0 the front volume is not drawn and the one behind shows whole.
        expectNear(both[i][b], backs[i][b], `${kind} in front of the volume behind`);
      } else {
        // The volume of the same layer behind a see-through one does not show through it: the ground does.
        expectNear(both[i][b], fronts[i][b], `${kind} in front of the volume behind`);
        expectNear(both[i][b], mix(solid[i][b], ground[b], t), `${kind} in front of the volume behind`);
      }
    });
    if (linux) await expect(s.root).toMatchScreenshot("volume-opacity");
  });
});
