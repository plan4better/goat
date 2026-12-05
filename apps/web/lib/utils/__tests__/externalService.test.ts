import { describe, expect, it } from "vitest";

import {
  cogPreview,
  defaultLayerName,
  extentWkt,
  pickedLayers,
  selectionBounds,
  serviceLayers,
} from "@/lib/utils/externalService";
import { serviceDescriptionSchema } from "@/lib/validations/connection";

/** A WMS as the inspect route describes it: one layer GOAT cannot draw, two it can, one of them without a box. */
const WMS = serviceDescriptionSchema.parse({
  kind: "wms",
  address: "https://geo.example.org/wms",
  title: "Geoportal Musterstadt",
  multiple: true,
  mode: "live",
  direct: false,
  layers: [
    { name: "dop", title: "Aerial photo", bbox: [5.8, 50.3, 9.5, 52.6] },
    {
      name: "utm",
      title: "UTM only",
      bbox: [0, 0, 1, 1],
      refusal: { reason: "projection", crs: ["EPSG:25832"] },
    },
    { name: "roads", title: "Roads", bbox: [6, 49, 10, 53] },
    { name: "labels", title: "Labels" },
  ],
});

const XYZ = serviceDescriptionSchema.parse({
  kind: "xyz",
  address: "https://tiles.example.org/{z}/{x}/{y}.png",
  title: "tiles.example.org",
  multiple: false,
  mode: "live",
  direct: true,
});

describe("serviceLayers", () => {
  it("lists every layer the service offers, in list order", () => {
    expect(serviceLayers(WMS).map((layer) => layer.name)).toEqual(["dop", "utm", "roads", "labels"]);
  });
});

describe("pickedLayers", () => {
  it("keeps the pick order and skips layers GOAT cannot draw or the service does not offer", () => {
    expect(pickedLayers(WMS, ["roads", "utm", "gone", "dop"]).map((layer) => layer.name)).toEqual([
      "roads",
      "dop",
    ]);
  });
});

describe("defaultLayerName", () => {
  it("joins the titles of the picked layers", () => {
    expect(defaultLayerName(WMS, ["roads", "dop"])).toBe("Roads + Aerial photo");
  });

  it("leaves out a refused layer", () => {
    expect(defaultLayerName(WMS, ["utm", "dop"])).toBe("Aerial photo");
  });

  it("takes the service's title for an address that is itself the layer", () => {
    expect(defaultLayerName(XYZ, [])).toBe("tiles.example.org");
  });
});

describe("selectionBounds", () => {
  it("covers every picked layer's box", () => {
    expect(selectionBounds(WMS, ["dop", "roads"])).toEqual([5.8, 49, 10, 53]);
  });

  it("ignores refused layers and layers without a box", () => {
    expect(selectionBounds(WMS, ["utm", "labels", "dop"])).toEqual([5.8, 50.3, 9.5, 52.6]);
  });

  it("has none when no picked layer says", () => {
    expect(selectionBounds(WMS, ["labels"])).toBeUndefined();
    expect(selectionBounds(XYZ, [])).toBeUndefined();
  });
});

describe("extentWkt", () => {
  it("writes a box as the closed multipolygon core stores", () => {
    expect(extentWkt([5.8, 50.3, 9.5, 52.6])).toBe(
      "MULTIPOLYGON(((5.8 50.3, 5.8 52.6, 9.5 52.6, 9.5 50.3, 5.8 50.3)))"
    );
  });
});

describe("cogPreview", () => {
  /** A file's details as the COG library reads them: its bbox in degrees, from bounds it takes as web mercator
   * metres. */
  const details = (bbox: number[] | undefined, zoom = 12) => ({
    offset: 0,
    scale: 1,
    ...(bbox ? { bbox } : {}),
    images: [{ zoom, isOverview: false, isMask: false }],
  });

  it("draws a web mercator file, fitted to its bounds", () => {
    expect(cogPreview(details([13.0, 52.0, 14.0, 53.0]))).toEqual({
      kind: "draw",
      bounds: [13.0, 52.0, 14.0, 53.0],
    });
    // A small file is no geographic one where it lies away from 0°/0°: a few metres in a city.
    expect(cogPreview(details([11.575, 48.137, 11.5752, 48.1371], 22))).toEqual({
      kind: "draw",
      bounds: [11.575, 48.137, 11.5752, 48.1371],
    });
  });

  it("cannot preview a file in degrees: the library reads its degrees as metres, a few metres off 0°/0°", () => {
    // 13° to 14° east, 52° to 53° north, read as metres.
    expect(cogPreview(details([0.000117, 0.000467, 0.000126, 0.000476], 28.5))).toEqual({
      kind: "unavailable",
    });
    // The whole world, from -180° and from 0° to 360°.
    expect(cogPreview(details([-0.001617, -0.000808, 0.001617, 0.000808], 18))).toEqual({
      kind: "unavailable",
    });
    expect(cogPreview(details([0, -0.000808, 0.003234, 0.000808], 18))).toEqual({ kind: "unavailable" });
    // A global grid of 5° cells whose edges reach half a cell past -180°, 180°, -90° and 90°.
    expect(cogPreview(details([-0.00164, -0.000831, 0.00164, 0.000831], 16))).toEqual({
      kind: "unavailable",
    });
  });

  it("cannot preview a file it could not read: the request was refused or the file is no COG", () => {
    // A file without georeference also arrives here: the reader fails on it ("does not have an affine
    // transformation"), as on a file in another projected CRS.
    expect(cogPreview(null)).toEqual({ kind: "unavailable" });
  });

  it("cannot preview details without usable bounds", () => {
    expect(cogPreview(details(undefined))).toEqual({ kind: "unavailable" });
    expect(cogPreview(details([Number.NaN, 52, 14, 53]))).toEqual({ kind: "unavailable" });
    expect(cogPreview(details([13, 52, 13, 52]))).toEqual({ kind: "unavailable" });
  });
});
