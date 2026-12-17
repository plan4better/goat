// @vitest-environment node
import { describe, expect, it } from "vitest";

import { nearestLines } from "@/lib/explorer/mapPick";

describe("the line a click is on", () => {
  const line = (id: string, y: number) => ({
    id,
    parts: [
      [
        { x: 0, y },
        { x: 100, y },
      ],
    ],
  });

  it("takes the nearer of two lines in the box, not both", () => {
    // A line's two directions 3 px apart, the click on the first.
    expect(nearestLines({ x: 50, y: 0.5 }, [line("out", 0), line("back", 3)])).toEqual(["out"]);
  });

  it("keeps both where they share the track", () => {
    expect(nearestLines({ x: 50, y: 0.2 }, [line("out", 0), line("back", 0.5)])).toEqual(["out", "back"]);
  });

  it("measures to a segment's ends past them, and across a line's parts", () => {
    const bent = {
      id: "bent",
      parts: [
        [
          { x: 0, y: 10 },
          { x: 10, y: 10 },
        ],
        [
          { x: 20, y: 0 },
          { x: 30, y: 0 },
        ],
      ],
    };
    expect(nearestLines({ x: 25, y: 1 }, [bent, line("far", 6)])).toEqual(["bent"]);
  });
});
