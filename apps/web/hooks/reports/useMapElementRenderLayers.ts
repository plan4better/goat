// A print map element's layers for the renderer: the locked ones with their frozen documents, else the project's drawn
// layers; an atlas page hides its coverage layer or shows only its feature (lib/print/mapElements.ts). Time sliders
// without a stored value start at their latest step, and layers drawn through GOAT load from the gateway's signed
// paths, as on the project's map.
import { useMemo } from "react";

import type { AtlasPage } from "@/lib/print/atlas-utils";
import { mapElementLayers } from "@/lib/print/mapElements";
import type { RenderLayer } from "@/lib/style/render/mapLayers";
import { renderLayersOf } from "@/lib/style/render/viewLayers";

import { allAnswered, gatewayLayerOf, useGatewayAccess, withGateway } from "@/hooks/map/useGatewayAccess";
import type { MapLayer } from "@/hooks/map/useMapLayers";
import { useTimeDefaults } from "@/hooks/map/useTimeSteps";

/** The element's layers for the renderer, and whether every layer drawn through GOAT has its gateway answer (the
 * print waits for it). */
export function useMapElementRenderLayers(
  layers: MapLayer[],
  config: Record<string, unknown>,
  atlasPage?: AtlasPage | null
): { layers: RenderLayer[]; accessAnswered: boolean } {
  const atlasActive =
    !!atlasPage &&
    (config.atlas as { enabled?: boolean } | undefined)?.enabled === true &&
    !!atlasPage.coverageLayerProjectId;
  const drawn = useMemo(
    () =>
      mapElementLayers(layers, config, {
        hide: atlasActive && atlasPage?.hiddenCoverageLayer ? atlasPage.coverageLayerProjectId : undefined,
      }),
    [layers, config, atlasActive, atlasPage]
  );
  const timeDefaults = useTimeDefaults(drawn);
  const access = useGatewayAccess(useMemo(() => drawn.map(gatewayLayerOf), [drawn]));
  const renderLayers = useMemo(() => {
    // The atlas page's feature on the coverage layer: a filter on the drawn layer, so the tiles stay the same
    // (hexagon tiles excepted, which geoapi counts for that feature alone).
    const atlas =
      atlasActive && atlasPage?.filterToCurrentFeature && atlasPage.feature
        ? { key: String(atlasPage.coverageLayerProjectId), feature: Number(atlasPage.feature.id) }
        : undefined;
    return renderLayersOf(withGateway(drawn, access), { atlas, timeDefaults });
  }, [drawn, access, atlasActive, atlasPage, timeDefaults]);
  return { layers: renderLayers, accessAnswered: allAnswered(access) };
}
