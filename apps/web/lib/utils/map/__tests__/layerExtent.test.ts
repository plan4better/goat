import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getExtent } from "@/lib/api/processes";
import { fetchRasterBounds } from "@/lib/api/rasters";
import { boundsWithCourier } from "@/lib/utils/courier";
import { boundsOfExtent, storedBounds } from "@/lib/utils/map/extentBounds";
import { canZoomTo, clearLayerBoundsCache, resolveLayerBounds } from "@/lib/utils/map/layerExtent";

vi.mock("@/lib/api/processes", () => ({ getExtent: vi.fn() }));
vi.mock("@/lib/api/rasters", () => ({ fetchRasterBounds: vi.fn() }));
vi.mock("@/lib/utils/courier", () => ({ boundsWithCourier: vi.fn() }));

const BERLIN =
  "MULTIPOLYGON(((13.088345 52.3382448,13.7611609 52.3382448,13.7611609 52.6755087,13.088345 52.6755087,13.088345 52.3382448)))";
const WORLD = "POLYGON((-180 -90, -180 90, 180 90, 180 -90, -180 -90))";
const WMS_GETMAP =
  "https://geo.example.org/wms?bbox={bbox-epsg-3857}&service=WMS&REQUEST=GetMap&layers=dop&FORMAT=image/png&WIDTH=256&HEIGHT=256&CRS=EPSG:3857&VERSION=1.3.0&STYLES=";
const WMTS_TILES =
  "https://geo.example.org/wmts/tile/1.0.0/basemap/default/GLOBAL_WEBMERCATOR/{z}/{y}/{x}.png";
const CONNECTION = {
  id: "00000000-0000-4000-8000-0000000000c1",
  name: "Musterstadt",
  kind: "wms",
  status: "ok",
  delivery: "browser",
  allow_public: false,
  trashed: false,
};

describe("boundsOfExtent", () => {
  it("reads a WKT multipolygon as west, south, east, north", () => {
    expect(boundsOfExtent(BERLIN)).toEqual([13.088345, 52.3382448, 13.7611609, 52.6755087]);
  });

  it("reads a point as a box of no size", () => {
    expect(boundsOfExtent("POINT(13.4 52.5)")).toEqual([13.4, 52.5, 13.4, 52.5]);
  });

  it("reads an EWKT extent", () => {
    expect(boundsOfExtent("SRID=4326;POLYGON((1 2, 3 2, 3 4, 1 4, 1 2))")).toEqual([1, 2, 3, 4]);
  });

  it.each([null, undefined, "", "   ", "not wkt", "POLYGON EMPTY"])("has no bounds for %j", (value) => {
    expect(boundsOfExtent(value)).toBeUndefined();
  });

  it("clamps coordinates outside WGS84 into it", () => {
    expect(boundsOfExtent("POLYGON((-190 -95, 190 -95, 190 95, -190 95, -190 -95))")).toEqual([
      -180, -90, 180, 90,
    ]);
  });
});

describe("storedBounds", () => {
  it("takes no world box for an extent: that is the default of a layer without one", () => {
    expect(storedBounds({ extent: WORLD })).toBeUndefined();
    expect(
      storedBounds({ extent: "POLYGON((-180 -90, 180 -90, 180 90, -180 90, -180 -90))" })
    ).toBeUndefined();
    expect(storedBounds({ extent: BERLIN })).toEqual([13.088345, 52.3382448, 13.7611609, 52.6755087]);
  });
});

describe("canZoomTo", () => {
  it("offers zoom to for a layer with a stored extent", () => {
    expect(canZoomTo({ type: "raster", data_type: "xyz", extent: BERLIN })).toBe(true);
  });

  it("never offers it for an XYZ layer without an extent: a tile template says nothing about its area", () => {
    expect(canZoomTo({ type: "raster", data_type: "xyz", url: "https://t/{z}/{x}/{y}.png" })).toBe(false);
    // The schema's world default is no extent either, and a connection does not change that.
    expect(canZoomTo({ type: "raster", data_type: "xyz", extent: WORLD, connection: CONNECTION })).toBe(
      false
    );
  });

  it("offers it for a WMS or WMTS without an extent only through its connection", () => {
    expect(canZoomTo({ type: "raster", data_type: "wms", url: WMS_GETMAP, connection: CONNECTION })).toBe(
      true
    );
    expect(canZoomTo({ type: "raster", data_type: "wmts", connection: CONNECTION })).toBe(true);
    // The backfill could not link these: nothing tells their area.
    expect(canZoomTo({ type: "raster", data_type: "wms", url: WMS_GETMAP })).toBe(false);
    expect(canZoomTo({ type: "raster", data_type: "wmts", url: WMTS_TILES })).toBe(false);
  });

  it("offers it for a COG without an extent: the file tells", () => {
    expect(canZoomTo({ type: "raster", data_type: "cog", url: "https://x/a.tif" })).toBe(true);
  });

  it("never offers it for a table: it has no geometry", () => {
    expect(canZoomTo({ type: "table" })).toBe(false);
  });
});

describe("resolveLayerBounds", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    clearLayerBoundsCache();
    vi.mocked(getExtent).mockReset();
    vi.mocked(fetchRasterBounds).mockReset();
    vi.mocked(boundsWithCourier).mockReset();
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("uses a feature layer's stored extent without asking", async () => {
    const bounds = await resolveLayerBounds({ type: "feature", layer_id: "l1", extent: BERLIN });
    expect(bounds).toEqual([13.088345, 52.3382448, 13.7611609, 52.6755087]);
    expect(getExtent).not.toHaveBeenCalled();
  });

  it("measures a filtered feature layer's rows", async () => {
    vi.mocked(getExtent).mockResolvedValue({ bbox: [13.3, 52.4, 13.5, 52.6] } as never);
    const cql = { op: "=", args: [{ property: "a" }, 1] };
    const bounds = await resolveLayerBounds({
      type: "feature",
      layer_id: "l1",
      extent: BERLIN,
      query: { cql },
    });
    expect(getExtent).toHaveBeenCalledWith("l1", JSON.stringify(cql));
    expect(bounds).toEqual([13.3, 52.4, 13.5, 52.6]);
  });

  it("measures a feature layer stored without an extent", async () => {
    vi.mocked(getExtent).mockResolvedValue({ bbox: [1, 2, 3, 4] } as never);
    expect(await resolveLayerBounds({ type: "feature", layer_id: "l1", extent: WORLD })).toEqual([
      1, 2, 3, 4,
    ]);
  });

  it("falls back to the stored extent when measuring fails", async () => {
    vi.mocked(getExtent).mockRejectedValue(new Error("down"));
    const bounds = await resolveLayerBounds({
      type: "feature",
      layer_id: "l1",
      extent: BERLIN,
      other_properties: { catalog_item: {} },
    });
    expect(bounds).toEqual([13.088345, 52.3382448, 13.7611609, 52.6755087]);
  });

  it("reads a COG's bounds from geoapi, never from the processes extent", async () => {
    vi.mocked(fetchRasterBounds).mockResolvedValue([13.53, 51.36, 15.17, 52.37]);
    const layer = { type: "raster", data_type: "cog", layer_id: "c1", url: "https://x/tci.tif" };
    expect(await resolveLayerBounds(layer)).toEqual([13.53, 51.36, 15.17, 52.37]);
    expect(getExtent).not.toHaveBeenCalled();
    // Once per layer.
    await resolveLayerBounds(layer);
    expect(fetchRasterBounds).toHaveBeenCalledTimes(1);
  });

  it("an old connection layer without extent zooms to the description's bbox", async () => {
    vi.mocked(boundsWithCourier).mockResolvedValue([5.8, 50.3, 9.5, 52.6]);
    const layer = {
      type: "raster",
      data_type: "wms",
      layer_id: "w1",
      url: WMS_GETMAP,
      extent: WORLD,
      connection: CONNECTION,
    };

    expect(await resolveLayerBounds(layer)).toEqual([5.8, 50.3, 9.5, 52.6]);
    expect(boundsWithCourier).toHaveBeenCalledTimes(1);
    expect(boundsWithCourier).toHaveBeenCalledWith("w1");
    expect(fetchMock).not.toHaveBeenCalled();

    // The answer is kept: a second zoom asks nothing.
    expect(await resolveLayerBounds(layer)).toEqual([5.8, 50.3, 9.5, 52.6]);
    expect(boundsWithCourier).toHaveBeenCalledTimes(1);
  });

  it("a layer with a stored extent never asks the gateway", async () => {
    const bounds = await resolveLayerBounds({
      type: "raster",
      data_type: "wms",
      layer_id: "w2",
      url: WMS_GETMAP,
      extent: BERLIN,
      connection: CONNECTION,
    });
    expect(bounds).toEqual([13.088345, 52.3382448, 13.7611609, 52.6755087]);
    expect(boundsWithCourier).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("asks the gateway again when it had no answer", async () => {
    vi.mocked(boundsWithCourier).mockResolvedValueOnce(undefined).mockResolvedValue([1, 2, 3, 4]);
    const layer = { type: "raster", data_type: "wmts", layer_id: "t1", connection: CONNECTION };
    expect(await resolveLayerBounds(layer)).toBeUndefined();
    expect(await resolveLayerBounds(layer)).toEqual([1, 2, 3, 4]);
    expect(boundsWithCourier).toHaveBeenCalledTimes(2);
  });

  it("has no bounds for a WMS or WMTS without a connection, and reads no service", async () => {
    expect(
      await resolveLayerBounds({ type: "raster", data_type: "wms", layer_id: "w3", url: WMS_GETMAP })
    ).toBeUndefined();
    expect(
      await resolveLayerBounds({ type: "raster", data_type: "wmts", layer_id: "t2", url: WMTS_TILES })
    ).toBeUndefined();
    expect(boundsWithCourier).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("has no bounds for an XYZ layer", async () => {
    expect(
      await resolveLayerBounds({
        type: "raster",
        data_type: "xyz",
        layer_id: "x1",
        url: "https://t/{z}/{x}/{y}.png",
        connection: CONNECTION,
      })
    ).toBeUndefined();
    expect(boundsWithCourier).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
