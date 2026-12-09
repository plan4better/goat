"use client";

import { useMemo } from "react";
import useSWR from "swr";

import { fetcher } from "@/lib/api/fetcher";
import { COLLECTIONS_API_BASE_URL } from "@/lib/api/layers";
import { type PolygonCoords, pointCount, roundPolygons } from "@/lib/filter/area";
import { FILTER_LIMITS } from "@/lib/filter/generated/operators";
import type { Fields } from "@/lib/filter/model";
import { simplifyToFit } from "@/lib/filter/simplify";
import { type AreaLayerRef, areaLayerRefs, areaOwnPoints, nodeFilterCql } from "@/lib/utils/workflowFilter";

import { fieldsOf } from "@/hooks/style/useStyleData";

/**
 * The features of the layers a dataset step's area takes, drawn for its previews. The step stores those layers as
 * references, which only the run resolves (goatlib's `area_layers`), so a feature count or a table read without them
 * counted the whole dataset (3,057,763 census cells for a city). The previews filter by the layers' polygons instead,
 * simplified to the filter's point limit (`simplified`). `unknown` when they cannot be drawn: more features than a
 * filter may hold, a layer of points or lines, or an outline too detailed to simplify into the limit. `none` when the
 * area takes no layer.
 */
export type AreaLayerPolygons =
  | { state: "none" }
  | { state: "loading" }
  | { state: "unknown" }
  | { state: "ready"; polygons: PolygonCoords[]; simplified: boolean };

type Feature = { geometry?: { type?: string; coordinates?: unknown } | null };
type Items = { features?: Feature[]; numberMatched?: number };
type Queryables = { properties?: Record<string, unknown> };

/** A layer's features as polygons; null when one of them is no polygon. */
function polygonsOf(features: Feature[]): PolygonCoords[] | null {
  const polygons: number[][][][] = [];
  for (const { geometry } of features) {
    if (geometry?.type === "Polygon") polygons.push(geometry.coordinates as number[][][]);
    else if (geometry?.type === "MultiPolygon") polygons.push(...(geometry.coordinates as number[][][][]));
    else return null;
  }
  return roundPolygons(polygons);
}

/** One layer's features under its stored condition, or null when there are more than a filter may hold. */
async function layerPolygons(ref: AreaLayerRef): Promise<PolygonCoords[] | null> {
  let fields: Fields = {};
  if (ref.filter !== undefined) {
    const queryables = (await fetcher(`${COLLECTIONS_API_BASE_URL}/${ref.layerId}/queryables`)) as Queryables;
    const infos = fieldsOf(queryables?.properties as Parameters<typeof fieldsOf>[0]);
    fields = Object.fromEntries(infos.map((f) => [f.name, f.type]));
  }
  const cql = ref.filter !== undefined ? nodeFilterCql(ref.filter, fields) : undefined;
  const items = (await fetcher([
    `${COLLECTIONS_API_BASE_URL}/${ref.layerId}/items`,
    { limit: FILTER_LIMITS.features, offset: 0, ...(cql && { filter: JSON.stringify(cql) }) },
  ])) as Items;
  if ((items.numberMatched ?? 0) > FILTER_LIMITS.features) return null;
  return polygonsOf(items.features ?? []);
}

/** Every layer's polygons together, within the filter's point limit beside the area's own `ownPoints`. */
export async function drawAreaLayers(
  refs: AreaLayerRef[],
  ownPoints: number
): Promise<Exclude<AreaLayerPolygons, { state: "none" | "loading" }>> {
  const all: PolygonCoords[] = [];
  for (const layer of await Promise.all(refs.map(layerPolygons))) {
    if (layer === null) return { state: "unknown" };
    all.push(...layer);
  }
  const fits = (candidate: PolygonCoords[]) => pointCount(candidate) + ownPoints <= FILTER_LIMITS.points;
  if (fits(all)) return { state: "ready", polygons: all, simplified: false };
  const simplified = simplifyToFit(all, fits);
  return simplified
    ? { state: "ready", polygons: simplified.polygons, simplified: true }
    : { state: "unknown" };
}

export function useAreaLayerPolygons(filter: unknown): AreaLayerPolygons {
  const refs = useMemo(() => areaLayerRefs(filter), [filter]);
  const ownPoints = useMemo(() => areaOwnPoints(filter), [filter]);
  const key = refs.length ? ["area-layer-polygons", JSON.stringify(refs), ownPoints] : null;
  const { data, error } = useSWR(key, () => drawAreaLayers(refs, ownPoints), { revalidateOnFocus: false });
  if (!refs.length) return { state: "none" };
  if (error) return { state: "unknown" };
  return data ?? { state: "loading" };
}
