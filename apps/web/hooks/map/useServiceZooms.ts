// The zooms each shown WMS layer's scale range allows, by layer key: the map draws it only there and the layer tree
// says so. The capabilities are read once per address (lib/utils/map/layerExtent.ts), so the map and its tree share
// one request.
import { useMemo } from "react";
import useSWR from "swr";

import { scaleZooms } from "@/lib/style/compile/services";
import type { ViewLayer } from "@/lib/style/render/viewLayers";
import { type ExtentLayer, resolveServiceScaleRange } from "@/lib/utils/map/layerExtent";

type Zooms = { minzoom?: number; maxzoom?: number };

const NONE: Readonly<Record<string, Zooms>> = {};

/** Empty until the services answered; a layer without a known range is left out. */
export function useServiceZooms(layers: ViewLayer[] | undefined): Readonly<Record<string, Zooms>> {
  const wms = useMemo(
    () => (layers ?? []).filter((layer) => layer.visible && layer.data_type === "wms"),
    [layers]
  );
  const swrKey = wms.length
    ? [
        "service-zooms",
        ...wms.map((layer) => {
          const names = (layer.other_properties as { layers?: unknown } | null | undefined)?.layers;
          return `${layer.id}=${layer.url ?? ""}|${JSON.stringify(names ?? null)}`;
        }),
      ]
    : null;
  const { data } = useSWR(
    swrKey,
    async () => {
      const out: Record<string, Zooms> = {};
      await Promise.all(
        wms.map(async (layer) => {
          const range = await resolveServiceScaleRange(layer as ExtentLayer);
          const zooms = range && scaleZooms(range);
          if (zooms && Object.keys(zooms).length) out[String(layer.id)] = zooms;
        })
      );
      return out;
    },
    // A layer shown or hidden keeps the others' zooms while the new list resolves.
    { keepPreviousData: true, revalidateOnFocus: false, revalidateOnReconnect: false }
  );
  return data ?? NONE;
}
