import { describe, expect, it } from "vitest";

import { bundleBounds, storedBounds, unionBounds } from "@/lib/utils/map/extentBounds";

describe("unionBounds", () => {
  it("is the box around every box it is given", () => {
    expect(
      unionBounds([
        [9.9, 53.5, 10.1, 53.6],
        [9.7, 53.4, 10.0, 53.7],
      ])
    ).toEqual([9.7, 53.4, 10.1, 53.7]);
  });

  it("leaves out members without an extent, and is nothing for none", () => {
    // A bundle's table members (stop times, calendars) have no extent.
    const stops = storedBounds({ extent: "POLYGON((9 53,10 53,10 54,9 54,9 53))" });
    expect(unionBounds([undefined, stops, storedBounds({ extent: null })])).toEqual([9, 53, 10, 54]);
    expect(unionBounds([undefined])).toBeUndefined();
    expect(unionBounds([])).toBeUndefined();
  });
});

describe("bundleBounds", () => {
  it("frames a bundle by its members, leaving out tables and world-box defaults", () => {
    expect(
      bundleBounds([
        { extent: "POLYGON((9 53,10 53,10 54,9 54,9 53))" }, // stops
        { extent: "POLYGON((9.5 53.2,10.5 53.2,10.5 53.8,9.5 53.8,9.5 53.2))" }, // shape lines
        { extent: null }, // stop times
        { extent: "POLYGON((-180 -90,180 -90,180 90,-180 90,-180 -90))" }, // a schema's default
      ])
    ).toEqual([9, 53, 10.5, 54]);
    expect(bundleBounds([{ extent: null }])).toBeUndefined();
  });
});
