"use client";

import { Box, CircularProgress, Typography, alpha, useTheme } from "@mui/material";
import "maplibre-gl/dist/maplibre-gl.css";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { MapRef } from "react-map-gl/maplibre";
import { Layer as MapLayer, Map as MapLibre, Source } from "react-map-gl/maplibre";

import type { LngLatBounds } from "@/lib/utils/externalService";
import { MAPLIBRE_MAP_OPTIONS } from "@/lib/utils/map/maplibre";

import type { ConnectionPreview } from "@/hooks/addLayer/useConnectionView";
import { useCatalogBasemapStyle } from "@/hooks/catalog/useCatalogBasemapStyle";

import DetailMapAttribution from "@/components/dashboard/common/DetailMapAttribution";

const GERMANY = { longitude: 10.4, latitude: 51.1, zoom: 4.5 };

/**
 * The picked layer drawn from the service itself, before it is added.
 *
 * Live tiles over the basemap, so what shows here is what the layer will show: a blank
 * preview means a blank layer, which is worth knowing before adding it. The tiles are what
 * the connection view hands over: the template the gateway built (browser delivery) or its
 * signed preview path (server delivery); a COG is read through the cog protocol. A COG the
 * browser cannot draw (its storage does not let the browser read it, or it is not in web
 * mercator) shows `note` in place of the map: GOAT's server reads it once it is added.
 */
const ConnectPreview = ({
  preview,
  sourceKey,
  bounds,
  height,
  checking = false,
  note,
}: {
  /** Nothing picked yet, or nothing to draw. */
  preview?: ConnectionPreview;
  /** What the preview shows, such as the picked layers. While it stays, a new tile address (a signed path asked
   * for again before it expires) is swapped into the source in place, so the tiles shown stay. Without it each
   * address is a source of its own. */
  sourceKey?: string;
  bounds?: LngLatBounds;
  /** Fills its container when omitted. */
  height?: number;
  /** The source is still being read: the loading indicator and no map yet, so it opens on `bounds` once they are
   * known (the map reads its first view once, when it is created), and no prompt to pick a layer. */
  checking?: boolean;
  /** Shown in place of the map, for a source the browser cannot draw. */
  note?: string;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const basemapStyle = useCatalogBasemapStyle();
  const map = useRef<MapRef | null>(null);
  // The size the service's images were asked at (a WMS answer names it); 256 px for the others.
  const tileSize = (preview && "tiles" in preview && preview.tileSize) || 256;

  // Follow the selection: a newly picked layer may cover somewhere else entirely.
  const boundsKey = bounds?.join(",");
  useEffect(() => {
    if (!bounds) return;
    map.current?.fitBounds(bounds, { padding: 24, duration: 400, maxZoom: 16 });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [boundsKey]);

  return (
    <Box
      sx={{
        position: "relative",
        height: height ?? "100%",
        minHeight: theme.spacing(45),
        borderRadius: 2,
        overflow: "hidden",
        border: `1px solid ${theme.palette.divider}`,
        flexShrink: 0,
      }}>
      {!checking && !note && (
        <MapLibre
          {...MAPLIBRE_MAP_OPTIONS}
          ref={map}
          // Named: the dialog opens over the project map, inside the same `MapProvider`, and
          // a second id-less map there throws "Multiple maps with the same id: default".
          id="connect-service-preview"
          initialViewState={bounds ? { bounds, fitBoundsOptions: { padding: 24, maxZoom: 16 } } : GERMANY}
          style={{ width: "100%", height: "100%" }}
          mapStyle={basemapStyle}
          attributionControl={false}>
          {preview && (
            <Source
              // Other picks are a new source; new tiles for the same picks reach the source through `setTiles`. A
              // source keeps the tile size it was made with, so another size is a new source too.
              key={`${sourceKey ?? ("cog" in preview ? preview.cog : preview.tiles.join(" "))}\n${tileSize}`}
              id="connect-service-preview-source"
              type="raster"
              tileSize={tileSize}
              {...("cog" in preview
                ? { url: `cog://${preview.cog}` }
                : { tiles: preview.tiles, ...(preview.scheme ? { scheme: preview.scheme } : {}) })}>
              <MapLayer id="connect-service-preview-layer" type="raster" />
            </Source>
          )}
          <DetailMapAttribution />
        </MapLibre>
      )}

      {/* The badge says the map is live from the service; a note stands in place of the map. */}
      {!checking && !note && (
        <Typography
          variant="caption"
          fontWeight="fontWeightBold"
          sx={{
            position: "absolute",
            left: theme.spacing(2.5),
            top: theme.spacing(2.5),
            px: 2.5,
            py: 0.75,
            borderRadius: 3,
            backgroundColor: theme.palette.background.paper,
            boxShadow: theme.shadows[1],
            pointerEvents: "none",
          }}>
          {t("connect_service_preview_badge")}
        </Typography>
      )}

      {checking && (
        <Box
          sx={{
            position: "absolute",
            inset: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}>
          <CircularProgress size={26} />
        </Box>
      )}

      {(note || (!preview && !checking)) && (
        <Box
          sx={{
            position: "absolute",
            inset: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            backgroundColor:
              theme.palette.mode === "dark"
                ? alpha(theme.palette.common.black, 0.45)
                : alpha(theme.palette.common.white, 0.7),
          }}>
          <Typography
            variant="body2"
            fontWeight="fontWeightMedium"
            color="text.secondary"
            sx={{ px: 6, textAlign: "center", lineHeight: 1.55 }}>
            {note ?? t("connect_service_pick_to_preview")}
          </Typography>
        </Box>
      )}
    </Box>
  );
};

export default ConnectPreview;
