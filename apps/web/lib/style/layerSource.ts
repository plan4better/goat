// Where a layer's data comes from, for the compiler (spec 16): geoapi's vector tiles with the layer's filter, the
// points themselves for clusters, geoapi's image and value tiles for a raster file, a map service, or features held in
// the browser. The compiler adds the style's parts (label anchors, line decorations) to these URLs.
import { GEOAPI_BASE_URL } from "@/lib/constants";
import type { CompileSource } from "@/lib/style/compile/types";
import { isObject } from "@/lib/style/json";
import { storedBounds } from "@/lib/utils/map/extentBounds";
import type { ConnectionLayerState, ConnectionSummary, OfferedStyle } from "@/lib/validations/connection";

/** The connection kinds the gateway draws as tiles for server delivery. A WFS layer is a copy in GOAT, and a COG is
 * read in the browser or by geoapi's raster route. */
export const GATEWAY_KINDS: ReadonlyArray<ConnectionSummary["kind"]> = ["wms", "wmts", "xyz"];

/** The service style a layer's style document chose (`render.service_style`), when it chose one. */
export function serviceStyleOf(document: unknown): string | undefined {
  const render = isObject(document) && isObject(document.render) ? document.render : undefined;
  return typeof render?.service_style === "string" ? render.service_style : undefined;
}

/** The signed paths of a layer drawn through GOAT (server delivery), as `useGatewayAccess` hands them over: full
 * addresses, valid until they expire. No `tiles` while they are asked for or after the gateway refused them. */
export interface GatewayAccess {
  tiles?: string;
  legends: string[];
  /** The size of the images the tile path answers with, which the map draws each at (WMS); none when the service
   * decides it. */
  tileSize?: number;
  state: "ok" | "loading" | "not_public" | "no_longer_offered" | "source_missing";
}

/** What a layer row (a project layer, a dataset, a published layer) says about its data. */
export interface SourceLayer {
  /** The layer's key on the map: the project layer id, or the dataset id where there is no project layer. */
  id: number | string;
  /** The dataset (project layers); the key is the dataset where it is missing. */
  layer_id?: string | null;
  type?: string | null;
  data_type?: string | null;
  /** The template the browser draws; none for a layer drawn through GOAT. */
  url?: string | null;
  other_properties?: unknown;
  /** The stored extent (WKT): core stores a COG layer's from its file's header. */
  extent?: string | null;
  /** The saved connection the layer is drawn from; absent or null without one. */
  connection?: ConnectionSummary | null;
  /** Whether the layer can be drawn from its connection, as the layer read says. */
  connection_state?: ConnectionLayerState | null;
  /** Browser delivery only: the gateway serves a server delivered layer's legends. */
  connection_legend_urls?: string[] | null;
  /** The styles the service offers for the layer's one service layer, from its saved connection. */
  connection_styles?: OfferedStyle[] | null;
  /** Server delivery: the signed paths a hook asked for (pure code cannot fetch them). */
  gateway?: GatewayAccess;
}

/** Where a raster or service layer's pictures come from (the layer's own configuration, spec 9.8). */
export type StyleSourceInfo =
  /** A raster file, drawn by geoapi from the layer's id. One from the catalog has no address: geoapi reads its copy. */
  | { kind: "cog"; url: string | null }
  | {
      kind: "wms" | "wmts" | "xyz";
      /** None while a layer drawn through GOAT waits for its signed paths, or after they were refused: nothing is
       * drawn then. */
      url?: string;
      /** Drawn through GOAT: the signed path already names the service style. */
      server?: boolean;
      layers?: string[];
      legendUrls?: string[];
      styles?: OfferedStyle[];
      tileSize?: number;
    };

const SERVICES = ["wms", "wmts", "xyz"] as const;

/** The service layers a WMS address draws, from its `LAYERS` parameter (any case); undefined without one. */
export function serviceLayerNames(url: string): string[] | undefined {
  const match = /[?&]layers=([^&#]*)/i.exec(url);
  if (!match) return undefined;
  let value = match[1].replace(/\+/g, " ");
  try {
    value = decodeURIComponent(value);
  } catch {
    // A stray % stays as it is.
  }
  const names = value.split(",").filter(Boolean);
  return names.length ? names : undefined;
}

/** The size in pixels of the images a WMS address asks for, from its `WIDTH` parameter (any case); undefined without
 * one. The map draws each image at this size: drawn at another, the service's labels and lines would show at another
 * scale. A stored template carries the size it was built with, so it is read from the template, never stored apart. */
export function wmsTileSize(url: string): number | undefined {
  const match = /[?&]width=(\d{1,5})(?=[&#]|$)/i.exec(url);
  const size = match ? Number(match[1]) : 0;
  return size > 0 ? size : undefined;
}

/**
 * A raster layer's file or map service; undefined for vector data and for a connection layer that cannot be drawn.
 *
 * A connection layer's legends and offered styles are connection data, never read from `other_properties`. A layer
 * drawn through GOAT loads from the gateway's signed paths (`gateway`), a browser delivered one from its template.
 *
 * The tile size is the size of the images the tiles are asked with, so the two cannot differ: the gateway names it
 * for its paths, a WMS template asks for it in `WIDTH`. Only where neither says (a WMTS or XYZ service, whose tiles
 * are the service's own) does the layer's `tile_size` hint apply.
 */
export function sourceOf(layer: SourceLayer): StyleSourceInfo | undefined {
  if (layer.type !== "raster") return undefined;
  if (layer.connection_state && layer.connection_state !== "ok") return undefined;
  if (layer.data_type === "cog") return { kind: "cog", url: layer.url ?? null };
  const service = SERVICES.find((s) => s === layer.data_type);
  if (!service) return undefined;
  const props = (layer.other_properties ?? {}) as { legend_urls?: string[]; tile_size?: number };
  const hint = typeof props.tile_size === "number" ? props.tile_size : undefined;
  const common = { kind: service, styles: layer.connection_styles ?? undefined };
  if (layer.connection?.delivery === "server")
    return {
      ...common,
      url: layer.gateway?.tiles,
      server: true,
      legendUrls: layer.gateway?.legends,
      tileSize: layer.gateway?.tileSize ?? hint,
    };
  if (!layer.url) return undefined;
  const linked = !!layer.connection || !!layer.connection_state;
  return {
    ...common,
    url: layer.url,
    tileSize: (service === "wms" ? wmsTileSize(layer.url) : undefined) ?? hint,
    layers: serviceLayerNames(layer.url),
    legendUrls: (linked ? layer.connection_legend_urls : props.legend_urls) ?? undefined,
  };
}

/**
 * The legend image a raster layer's legend shows, for the service style its style chose (`serviceStyle`, none for the
 * default). Server delivery: the gateway's first legend, signed for that style. Browser delivery: the chosen style's
 * legend among the offered styles, else the first of the layer's legends (its default style's).
 */
export function serviceLegendUrlOf(layer: SourceLayer, serviceStyle?: string): string | undefined {
  const source = sourceOf(layer);
  if (!source || source.kind === "cog") return undefined;
  const chosen =
    !source.server && serviceStyle
      ? source.styles?.find((style) => style.name === serviceStyle)?.legend_url
      : undefined;
  return chosen ?? source.legendUrls?.[0];
}

type Cql = Record<string, unknown>;

const isCql = (value: unknown): value is Cql =>
  typeof value === "object" && value !== null && Object.keys(value).length > 0;

/** The layer's filter and the temporary ones (filter widgets, click to filter), all of them applying. */
export function layerFilter(cql?: unknown, extra: unknown[] = []): Cql | undefined {
  const temporary = extra.filter(isCql);
  if (!temporary.length) return isCql(cql) ? cql : undefined;
  return { op: "and", args: isCql(cql) ? [...temporary, cql] : temporary };
}

/** The cache key of a data change: browsers keep tiles for an hour, so for an hour after the dataset changed its tile
 * URLs carry the change's time. */
export function versionParam(updatedAt?: string | null, now = Date.now()): string | undefined {
  if (!updatedAt) return undefined;
  const changed = new Date(updatedAt).getTime();
  if (Number.isNaN(changed) || now - changed >= 3600_000) return undefined;
  return String(Math.floor(changed / 1000));
}

/** The URL of a dataset's points as GeoJSON (clusters are computed from them in the browser). */
export function getClusterGeoJsonUrl(geoapiBaseUrl: string, layerId: string, filter?: string): string {
  const params = new URLSearchParams({ limit: "100000", f: "json" });
  if (filter) params.set("filter", filter);
  return `${geoapiBaseUrl}/collections/${layerId}/items?${params.toString()}`;
}

export interface SourceOptions {
  /** What the style draws from (`sourceKind`): tiles, the points (clusters), a raster file or a map service. */
  kind: "tiles" | "points" | "service" | "raster";
  /** The layer's own filter (CQL2-JSON). */
  cql?: unknown;
  /** Temporary filters, applied together with the layer's. */
  extra?: unknown[];
  /** The feature editor edits this dataset: tiles are made from the table, not from stored PMTiles. */
  dynamic?: boolean;
  /** A workflow result: geoapi looks for its tiles in the workflow temp storage straight away. */
  temp?: boolean;
  /** When the dataset's data last changed (ISO). */
  version?: string | null;
  /** Features held in the browser instead of geoapi's (the feature editor's pending changes). */
  data?: GeoJSON.FeatureCollection;
  /** The source id; `src-<key>` by default, which a basemap switch carries into the new style. */
  id?: string;
  geoapiUrl?: string;
}

/** The address of a raster dataset's value tiles (`valuesUrl` adds what they hold). */
export const coverageUrl = (datasetId: string, base = GEOAPI_BASE_URL): string =>
  `${base}/collections/${datasetId}/coverage/tiles/WebMercatorQuad`;

/** The address of a raster dataset's colored tiles without z/x/y, which their description has (`tilesetUrl`). */
export const imageTilesetUrl = (datasetId: string, base = GEOAPI_BASE_URL): string =>
  `${base}/collections/${datasetId}/raster/tiles`;

/** The compiler's source for a layer; null when the layer has nothing to draw from. */
export function compileSourceFor(layer: SourceLayer, opts: SourceOptions): CompileSource | null {
  const id = opts.id ?? `src-${layer.id}`;
  if (opts.data) return { type: "points", id, data: opts.data };
  const raster = sourceOf(layer);
  if (raster?.kind === "cog") {
    // geoapi colors images (the compiler adds the coloring to the tile URL) and sends the cells' values for the
    // browser to color.
    const base = opts.geoapiUrl ?? GEOAPI_BASE_URL;
    if (!base) return null;
    const dataset = String(layer.layer_id ?? layer.id);
    const version = versionParam(opts.version);
    // The file's bounds, which the layer already holds: an image whose colored tiles' description (`tileset`) cannot
    // be had still asks for tiles only where the file is.
    const bounds = storedBounds(layer);
    return {
      type: "raster",
      id,
      tiles: `${base}/collections/${dataset}/raster/tiles/{z}/{x}/{y}.webp`,
      tileset: imageTilesetUrl(dataset, base),
      coverage: coverageUrl(dataset, base),
      ...(version ? { version } : {}),
      ...(bounds ? { bounds } : {}),
    };
  }
  if (raster) {
    if (!raster.url) return null;
    return {
      type: "service",
      id,
      service: raster.kind,
      tiles: raster.url,
      tileSize: raster.tileSize,
      layers: raster.layers?.length,
      ...(raster.server ? { server: true } : {}),
    };
  }
  if (opts.kind === "raster" || opts.kind === "service") return null;
  const base = opts.geoapiUrl ?? GEOAPI_BASE_URL;
  if (!base) return null;
  const dataset = String(layer.layer_id ?? layer.id);
  const filter = layerFilter(opts.cql, opts.extra);
  const version = versionParam(opts.version);
  if (opts.kind === "points") {
    // The data version too: a changed URL makes the map read the points again after a data change.
    const url = new URL(getClusterGeoJsonUrl(base, dataset, filter ? JSON.stringify(filter) : undefined));
    if (version) url.searchParams.set("v", version);
    return { type: "points", id, data: url.toString() };
  }
  const params = new URLSearchParams();
  if (filter) params.set("filter", JSON.stringify(filter));
  if (opts.dynamic) params.set("dynamic", "true");
  if (opts.temp) params.set("temp", "true");
  if (version) params.set("v", version);
  const query = params.toString();
  return {
    type: "tiles",
    id,
    tiles: [`${base}/collections/${dataset}/tiles/WebMercatorQuad/{z}/{x}/{y}${query ? `?${query}` : ""}`],
  };
}
