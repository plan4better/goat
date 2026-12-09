// The area a layer covers, for zoom to layer and every map that opens on a layer: its stored extent where that
// says something, else what the data, the file or the service's description tells.
import { getExtent } from "@/lib/api/processes";
import { fetchRasterBounds } from "@/lib/api/rasters";
import { isCatalogLayer } from "@/lib/utils/catalog-layer";
import { boundsWithCourier } from "@/lib/utils/courier";
import { type Bounds, asBounds, boundsOfExtent, storedBounds } from "@/lib/utils/map/extentBounds";

/** What the helpers read of a layer: a project layer, a dataset or a layer tree node all have it. */
export interface ExtentLayer {
  type?: string | null;
  data_type?: string | null;
  layer_id?: string | null;
  url?: string | null;
  extent?: string | null;
  other_properties?: Record<string, unknown> | null;
  query?: { cql?: Record<string, unknown> | null } | null;
  /** The saved connection a map service layer is drawn from, which knows the service's area. */
  connection_id?: string | null;
  connection?: unknown;
}

/** A WMS or WMTS layer drawn from a saved connection: the gateway reads its area from the service's description.
 * One the backfill could not link (it named no service layer) has nothing to ask. */
const isServiceWithConnection = (layer: ExtentLayer) =>
  (layer.data_type === "wms" || layer.data_type === "wmts") && !!(layer.connection_id || layer.connection);

/**
 * Whether zoom to layer can ever work for `layer`, decided before anything is fetched: not for a table (no geometry),
 * nor for a raster layer stored without an extent that nothing could tell (an XYZ tile template, a map service
 * layer without a connection).
 */
export function canZoomTo(layer: ExtentLayer): boolean {
  if (layer.type === "table") return false;
  if (storedBounds(layer) || layer.type !== "raster") return true;
  return layer.data_type === "cog" || isServiceWithConnection(layer);
}

/** Lookups already made, by what they asked: a layer's bounds or a file's header is read once. */
const lookups = new Map<string, Promise<Bounds | undefined>>();

/** Forget the lookups (tests). */
export function clearLayerBoundsCache() {
  lookups.clear();
}

const once = (key: string, lookup: () => Promise<Bounds | undefined>): Promise<Bounds | undefined> => {
  const known = lookups.get(key);
  if (known) return known;
  const pending = lookup()
    .catch(() => undefined)
    .then((found) => {
      // A failed read is asked again next time: the service may only have been down.
      if (!found) lookups.delete(key);
      return found;
    });
  lookups.set(key, pending);
  return pending;
};

/**
 * The area `layer` covers, or undefined where nothing tells.
 *
 * - A feature layer: its rows, measured, when a filter hides some of them, when it is a catalog layer (whose stored
 *   extent is the bbox its provider published, often a whole territory) or when it is stored without an extent;
 *   else, and when measuring fails, the stored extent.
 * - A raster layer: its stored extent; else a COG file's bounds (geoapi reads them from its header), or a WMS or
 *   WMTS layer's bounds from its connection's description (the gateway stores them as the layer's extent on the
 *   first answer, so the next load has them). An XYZ layer, and a map service layer without a connection, has none.
 */
export async function resolveLayerBounds(layer: ExtentLayer): Promise<Bounds | undefined> {
  const stored = storedBounds(layer);
  if (layer.type === "raster") {
    if (stored) return stored;
    const id = layer.layer_id;
    if (!id) return undefined;
    if (layer.data_type === "cog")
      return once(`cog:${id}`, async () => asBounds(await fetchRasterBounds(id)));
    if (isServiceWithConnection(layer))
      return once(`bounds:${id}`, async () => asBounds(await boundsWithCourier(id)));
    return undefined;
  }
  if (layer.type === "table") return undefined;

  const cql = layer.query?.cql;
  const filtered = !!cql && Object.keys(cql).length > 0;
  if ((filtered || isCatalogLayer(layer as never) || !stored) && layer.layer_id) {
    try {
      const result = await getExtent(layer.layer_id, filtered ? JSON.stringify(cql) : undefined);
      const measured = asBounds(result?.bbox);
      if (measured) return measured;
    } catch {
      // The stored extent below stands in.
    }
  }
  return stored ?? boundsOfExtent(layer.extent);
}
