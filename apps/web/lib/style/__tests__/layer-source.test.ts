import { describe, expect, it } from "vitest";

import { GEOAPI_BASE_URL } from "@/lib/constants";
import { compileLayer } from "@/lib/style/compile";
import type { LayerStyle } from "@/lib/style/generated/types";
import {
  type GatewayAccess,
  type SourceLayer,
  compileSourceFor,
  getClusterGeoJsonUrl,
  serviceLayerNames,
  serviceLegendUrlOf,
  sourceOf,
  versionParam,
  wmsTileSize,
} from "@/lib/style/layerSource";
import type { ConnectionSummary } from "@/lib/validations/connection";

const GEOAPI = "https://geoapi.test";
const feature = { id: 7, layer_id: "d1", type: "feature" };
const cql = { op: "=", args: [{ property: "kind" }, "school"] };
const temporary = { op: ">", args: [{ property: "size" }, 3] };

const params = (url: string) => new URL(url.replace("{z}/{x}/{y}", "0/0/0")).searchParams;

describe("compileSourceFor", () => {
  it("CQL and temporary filters are encoded into filter=", () => {
    const only = compileSourceFor(feature, { kind: "tiles", cql, geoapiUrl: GEOAPI });
    expect(only).toMatchObject({ type: "tiles", id: "src-7" });
    const tiles = (only as { tiles: string[] }).tiles[0];
    expect(tiles.startsWith(`${GEOAPI}/collections/d1/tiles/WebMercatorQuad/{z}/{x}/{y}`)).toBe(true);
    expect(JSON.parse(params(tiles).get("filter") as string)).toEqual(cql);

    const both = compileSourceFor(feature, { kind: "tiles", cql, extra: [temporary], geoapiUrl: GEOAPI });
    expect(JSON.parse(params((both as { tiles: string[] }).tiles[0]).get("filter") as string)).toEqual({
      op: "and",
      args: [temporary, cql],
    });
    const none = compileSourceFor(feature, { kind: "tiles", cql: {}, geoapiUrl: GEOAPI });
    expect(params((none as { tiles: string[] }).tiles[0]).has("filter")).toBe(false);
  });

  it("the points of a cluster are read with the same filter", () => {
    const points = compileSourceFor(feature, { kind: "points", cql, geoapiUrl: GEOAPI });
    expect(points).toMatchObject({ type: "points", id: "src-7" });
    const url = new URL((points as { data: string }).data);
    expect(url.pathname).toBe("/collections/d1/items");
    expect(JSON.parse(url.searchParams.get("filter") as string)).toEqual(cql);
  });

  it("v= appears only within an hour of a data change", () => {
    const now = Date.parse("2026-10-25T12:00:00Z");
    expect(versionParam("2026-10-25T11:30:00Z", now)).toBe(String(Date.parse("2026-10-25T11:30:00Z") / 1000));
    expect(versionParam("2026-10-25T10:30:00Z", now)).toBeUndefined();
    expect(versionParam(undefined, now)).toBeUndefined();
    const recent = new Date(Date.now() - 60_000).toISOString();
    const tiles = compileSourceFor(feature, { kind: "tiles", version: recent, geoapiUrl: GEOAPI });
    expect(params((tiles as { tiles: string[] }).tiles[0]).get("v")).toBe(
      String(Math.floor(Date.parse(recent) / 1000))
    );
  });

  it("dynamic=true only for the edited dataset", () => {
    const edited = compileSourceFor(feature, { kind: "tiles", dynamic: true, geoapiUrl: GEOAPI });
    const other = compileSourceFor(feature, { kind: "tiles", geoapiUrl: GEOAPI });
    expect(params((edited as { tiles: string[] }).tiles[0]).get("dynamic")).toBe("true");
    expect(params((other as { tiles: string[] }).tiles[0]).has("dynamic")).toBe(false);
  });

  it("COG, WMS, WMTS and XYZ sources carry tile size", () => {
    const cog = { id: 3, layer_id: "r1", type: "raster", data_type: "cog", url: "https://files/a.tif" };
    expect(compileSourceFor(cog, { kind: "raster", geoapiUrl: GEOAPI })).toEqual({
      type: "raster",
      id: "src-3",
      tiles: `${GEOAPI}/collections/r1/raster/tiles/{z}/{x}/{y}.webp`,
      // The colored tiles' description: the file's bounds, native zoom and version.
      tileset: `${GEOAPI}/collections/r1/raster/tiles`,
      coverage: `${GEOAPI}/collections/r1/coverage/tiles/WebMercatorQuad`,
    });
    const changed = new Date(Date.now() - 60_000).toISOString();
    expect(compileSourceFor(cog, { kind: "raster", geoapiUrl: GEOAPI, version: changed })).toMatchObject({
      version: String(Math.floor(new Date(changed).getTime() / 1000)),
    });
    for (const service of ["wms", "wmts", "xyz"] as const) {
      const layer = {
        id: 4,
        type: "raster",
        data_type: service,
        url: "https://maps/{z}/{x}/{y}",
        other_properties: { tile_size: 512 },
      };
      expect(compileSourceFor(layer, { kind: "service" })).toEqual({
        type: "service",
        id: "src-4",
        service,
        tiles: "https://maps/{z}/{x}/{y}",
        tileSize: 512,
      });
    }
    expect(sourceOf(feature)).toBeUndefined();
  });

  it("a COG's source carries its stored extent as the bounds MapLibre asks tiles within", () => {
    const cog = { id: 3, layer_id: "r1", type: "raster", data_type: "cog", url: "https://files/a.tif" };
    // core stores a COG layer's extent from its file's header (geoapi's /raster/bounds).
    const extent = "MULTIPOLYGON(((13.08 52.33,13.77 52.33,13.77 52.68,13.08 52.68,13.08 52.33)))";
    expect(compileSourceFor({ ...cog, extent }, { kind: "raster", geoapiUrl: GEOAPI })).toMatchObject({
      type: "raster",
      bounds: [13.08, 52.33, 13.77, 52.68],
    });
    // None, one that does not parse, or the whole world (a schema's default) says nothing: no bounds.
    for (const unknown of [null, "", "not wkt", "POLYGON((-180 -90,180 -90,180 90,-180 90,-180 -90))"])
      expect(
        compileSourceFor({ ...cog, extent: unknown }, { kind: "raster", geoapiUrl: GEOAPI })
      ).not.toHaveProperty("bounds");
  });

  it("a raster from the catalog is drawn by geoapi without an address", () => {
    // The catalog bucket is private: geoapi reads the layer's copy by its id.
    const catalog = { id: 5, layer_id: "r2", type: "raster", data_type: "cog", url: null };
    expect(sourceOf(catalog)?.kind).toBe("cog");
    expect(compileSourceFor(catalog, { kind: "raster", geoapiUrl: GEOAPI })).toMatchObject({
      type: "raster",
      tiles: `${GEOAPI}/collections/r2/raster/tiles/{z}/{x}/{y}.webp`,
    });
    // A map service still needs its address.
    expect(sourceOf({ ...catalog, data_type: "wms" })).toBeUndefined();
  });

  it("an overlay of features is a GeoJSON source of their own", () => {
    const data = { type: "FeatureCollection" as const, features: [] };
    expect(compileSourceFor(feature, { kind: "tiles", data, id: "pending-7" })).toEqual({
      type: "points",
      id: "pending-7",
      data,
    });
  });
});

describe("clustered points after a data change", () => {
  it("the points URL carries the data version, so a saved edit reloads the points", () => {
    const changed = new Date(Date.now() - 60_000).toISOString();
    const points = compileSourceFor(feature, { kind: "points", version: changed, geoapiUrl: GEOAPI });
    const url = new URL((points as { data: string }).data);
    expect(url.searchParams.get("v")).toBe(versionParam(changed));
    const unchanged = compileSourceFor(feature, { kind: "points", geoapiUrl: GEOAPI });
    expect(new URL((unchanged as { data: string }).data).searchParams.has("v")).toBe(false);
  });
});

describe("getClusterGeoJsonUrl", () => {
  it("builds the OGC items URL with limit=100000", () => {
    const url = getClusterGeoJsonUrl("http://geoapi", "layer-1");
    expect(url).toBe("http://geoapi/collections/layer-1/items?limit=100000&f=json");
  });

  it("appends a filter param when given", () => {
    const url = getClusterGeoJsonUrl("http://geoapi", "layer-1", '{"op":"="}');
    expect(url).toContain("filter=");
    expect(url).toContain(encodeURIComponent('{"op":"="}'));
  });
});

const connection = (delivery: "server" | "browser"): ConnectionSummary => ({
  id: "00000000-0000-0000-0000-0000000000c1",
  name: "Aerial",
  kind: "wms",
  status: "ok",
  delivery,
  allow_public: false,
  trashed: false,
});

const gateway: GatewayAccess = {
  state: "ok",
  tiles: `${GEOAPI_BASE_URL}/layers/d9/proxy/tiles/{z}/{x}/{y}?v=1&exp=9&sig=s`,
  legends: [`${GEOAPI_BASE_URL}/layers/d9/proxy/legend/0?v=1&exp=9&sig=s`],
};

/** A raster layer drawn through GOAT: a published snapshot carries no url for it. */
const server = (extra: Partial<SourceLayer> = {}): SourceLayer => ({
  id: 9,
  layer_id: "d9",
  type: "raster",
  data_type: "wms",
  url: null,
  other_properties: { tile_size: 512 },
  connection: connection("server"),
  connection_state: "ok",
  connection_legend_urls: null,
  connection_styles: [{ name: "night", title: "Night", legend_url: null }],
  ...extra,
});

const browser = (extra: Partial<SourceLayer> = {}): SourceLayer => ({
  id: 10,
  layer_id: "d10",
  type: "raster",
  data_type: "wms",
  url: "https://wms.example.org/?SERVICE=WMS&LAYERS=a,b&STYLES=&BBOX={bbox-epsg-3857}",
  // Stored before connections; never read for a connection layer.
  other_properties: { legend_urls: ["https://old.example.org/legend.png"], layers: ["x"] },
  connection: connection("browser"),
  connection_state: "ok",
  connection_legend_urls: ["https://wms.example.org/legend-a.png"],
  connection_styles: [{ name: "grey", title: "Grey", legend_url: "https://wms.example.org/grey.png" }],
  ...extra,
});

describe("connection layers", () => {
  it("sourceOf draws a server layer from the gateway tiles", () => {
    const source = compileSourceFor(server({ gateway }), { kind: "service" });
    expect(source).toMatchObject({ type: "service", service: "wms", server: true, tileSize: 512 });
    expect((source as { tiles: string }).tiles.startsWith(`${GEOAPI_BASE_URL}/layers/`)).toBe(true);
    expect(sourceOf(server({ gateway }))).toMatchObject({ server: true, legendUrls: gateway.legends });
  });

  it("sourceOf draws nothing while access loads or when the state is not ok", () => {
    // Still a map service while access loads, so the style panel keeps its sections; no url, nothing drawn.
    expect(sourceOf(server())?.url).toBeUndefined();
    expect(compileSourceFor(server(), { kind: "service" })).toBeNull();
    const refused: GatewayAccess = { state: "not_public", legends: [] };
    expect(compileSourceFor(server({ gateway: refused }), { kind: "service" })).toBeNull();
    expect(sourceOf(server({ gateway, connection_state: "source_missing" }))).toBeUndefined();
    expect(sourceOf(browser({ connection_state: "no_longer_offered" }))).toBeUndefined();
    expect(compileSourceFor(browser({ connection_state: "needs_sign_in" }), { kind: "service" })).toBeNull();
  });

  it("browser connection legends come from connection_legend_urls, not other_properties", () => {
    const source = sourceOf(browser());
    expect(source?.kind === "wms" ? source.legendUrls : undefined).toEqual([
      "https://wms.example.org/legend-a.png",
    ]);
    const none = sourceOf(browser({ connection_legend_urls: null }));
    expect(none?.kind === "wms" ? none.legendUrls : "unset").toBeUndefined();
    // A raster layer without a connection (the catalog's) keeps its own legend.
    const unlinked = sourceOf(
      browser({ connection: null, connection_state: null, connection_legend_urls: null })
    );
    expect(unlinked?.kind === "wms" ? unlinked.legendUrls : undefined).toEqual([
      "https://old.example.org/legend.png",
    ]);
  });

  it("the service layer count comes from the url's LAYERS", () => {
    expect(compileSourceFor(browser(), { kind: "service" })).toMatchObject({ layers: 2 });
    expect(serviceLayerNames("https://wms.example.org/?layers=a%3Ab,c&STYLES=")).toEqual(["a:b", "c"]);
    expect(serviceLayerNames("https://tiles.example.org/{z}/{x}/{y}.png")).toBeUndefined();
    const xyz = compileSourceFor(
      browser({ data_type: "xyz", url: "https://tiles.example.org/{z}/{x}/{y}.png" }),
      {
        kind: "service",
      }
    );
    expect((xyz as { layers?: number }).layers).toBeUndefined();
  });

  it("offered styles come from connection_styles", () => {
    const source = sourceOf(
      browser({ other_properties: { service_styles: [{ name: "old" }] } as SourceLayer["other_properties"] })
    );
    expect(source?.kind === "wms" ? source.styles?.map((style) => style.name) : []).toEqual(["grey"]);
    const drawn = sourceOf(server());
    expect(drawn?.kind === "wms" ? drawn.styles?.map((style) => style.name) : []).toEqual(["night"]);
  });

  it("serviceLegendUrlOf prefers gateway legends for server delivery", () => {
    expect(serviceLegendUrlOf(server({ gateway }))).toBe(gateway.legends[0]);
    expect(serviceLegendUrlOf(server())).toBeUndefined();
    expect(
      serviceLegendUrlOf(server({ gateway, connection_legend_urls: ["https://x.example.org/l.png"] }))
    ).toBe(gateway.legends[0]);
    expect(serviceLegendUrlOf(browser())).toBe("https://wms.example.org/legend-a.png");
    expect(serviceLegendUrlOf({ id: 1, type: "feature" })).toBeUndefined();
  });

  it("the legend follows the chosen service style", () => {
    // Browser delivery: the chosen style's legend among the offered styles, else the layer's first.
    expect(serviceLegendUrlOf(browser(), "grey")).toBe("https://wms.example.org/grey.png");
    expect(serviceLegendUrlOf(browser(), "gone")).toBe("https://wms.example.org/legend-a.png");
    // Server delivery: the gateway's legend, already signed for the chosen style.
    expect(serviceLegendUrlOf(server({ gateway }), "night")).toBe(gateway.legends[0]);
  });
});

/** The WMS template goatlib builds now, and the one the web stored before (256 px). */
const getMap = (size: number) =>
  "https://wms.example.org/?bbox={bbox-epsg-3857}&service=WMS&REQUEST=GetMap&layers=a&FORMAT=image/png" +
  `&TRANSPARENT=true&WIDTH=${size}&HEIGHT=${size}&SRS=EPSG:3857&CRS=EPSG:3857&VERSION=1.3.0&STYLES=`;

/** The MapLibre source the map draws the layer with, compiled as every map compiles it. */
const drawnSource = (layer: SourceLayer) => {
  const source = compileSourceFor(layer, { kind: "service" });
  if (!source) throw new Error("nothing to draw");
  const style = { version: "1.0.0", kind: "raster", render: { type: "image", service_style: "grey" } };
  const out = compileLayer({ id: "9", style: style as unknown as LayerStyle, source });
  return out.sources[source.id] as { tiles: string[]; tileSize: number };
};

describe("WMS tile size", () => {
  it("wmsTileSize reads WIDTH in any case, and nothing else", () => {
    expect(wmsTileSize(getMap(512))).toBe(512);
    expect(wmsTileSize("https://w.example.org/?layers=a&width=256&height=256")).toBe(256);
    expect(wmsTileSize("https://w.example.org/?MAX_WIDTH=512&LAYERS=a")).toBeUndefined();
    expect(wmsTileSize("https://w.example.org/?WIDTH=&LAYERS=a")).toBeUndefined();
    expect(wmsTileSize("https://w.example.org/?WIDTH=0")).toBeUndefined();
    expect(wmsTileSize("https://w.example.org/?WIDTH=512px")).toBeUndefined();
    expect(wmsTileSize("https://tiles.example.org/{z}/{x}/{y}.png")).toBeUndefined();
  });

  it("a browser template is drawn at the size it asks for, whatever the layer's hint says", () => {
    // Drawn at another size than it was asked at, the service's labels and lines show at another scale.
    for (const size of [512, 256]) {
      for (const hint of [undefined, 256, 512]) {
        const source = drawnSource(
          browser({ url: getMap(size), other_properties: hint ? { tile_size: hint } : {} })
        );
        expect(source.tileSize).toBe(size);
        expect(wmsTileSize(source.tiles[0])).toBe(source.tileSize);
      }
    }
    // A layer stored before connections, with its 256 px template, stays at 256 px.
    const old = browser({ url: getMap(256), connection: null, connection_state: null });
    expect(drawnSource(old).tileSize).toBe(256);
  });

  it("a gateway path is drawn at the size the gateway names for it", () => {
    for (const size of [512, 256]) {
      for (const hint of [undefined, 256, 512]) {
        const layer = server({
          gateway: { ...gateway, tileSize: size },
          other_properties: hint ? { tile_size: hint } : {},
        });
        expect(drawnSource(layer).tileSize).toBe(size);
      }
    }
    // An answer naming no size (a tile service's) draws as before: the hint, else 256 px.
    expect(drawnSource(server({ gateway, other_properties: {} })).tileSize).toBe(256);
  });

  it("WMTS and XYZ keep their own size: the hint, else 256 px", () => {
    const xyz = "https://tiles.example.org/{z}/{x}/{y}.png?width=512";
    for (const data_type of ["xyz", "wmts"]) {
      expect(drawnSource(browser({ data_type, url: xyz, other_properties: {} })).tileSize).toBe(256);
      expect(
        drawnSource(browser({ data_type, url: xyz, other_properties: { tile_size: 512 } })).tileSize
      ).toBe(512);
    }
  });
});
