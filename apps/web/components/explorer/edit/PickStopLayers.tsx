/**
 * Picking stops on the map (a new line's in order, a line extended, a stop
 * added between two): the stop a click would take, the nearest within reach
 * of the pointer that it takes (snapStop), ringed in the theme's green as a
 * line mode rings its stops, and dashed stretches to it from the stops it
 * would be run between.
 */
import { useTheme } from "@mui/material/styles";
import type { FeatureCollection } from "geojson";
import type { MapLayerMouseEvent } from "maplibre-gl";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Layer, Source, useMap } from "react-map-gl/maplibre";

import { networkStore } from "@/lib/explorer/network";

import { useAppSelector } from "@/hooks/store/ContextHooks";

import { notPickable, pickingPlatforms, snapStop } from "@/components/explorer/edit/stopSnap";

type LonLat = [number, number];
const EMPTY: FeatureCollection = { type: "FeatureCollection", features: [] };

export function PickStopLayers() {
  const theme = useTheme();
  const { current: map } = useMap();
  const active = useAppSelector((s) => s.explorer.active);
  const tool = useAppSelector((s) => s.explorer.edit.tool);
  const draft = useAppSelector((s) => s.explorer.edit.draft);
  const picking =
    active &&
    (tool === "route" ||
      draft?.kind === "line-extend" ||
      draft?.kind === "line-stop-add" ||
      pickingPlatforms(draft));
  // The latest, for the pointer's handler.
  const draftNow = useRef(draft);
  draftNow.current = draft;
  // The map's own stops (drawn outside the Explorer's panels, as the other
  // edit layers: no Explorer context here).
  const network = useSyncExternalStore(
    networkStore.subscribe,
    networkStore.getSnapshot,
    networkStore.getSnapshot
  );
  const [snapped, setSnapped] = useState<{ stop_idx: number; at: LonLat } | null>(null);

  useEffect(() => {
    const raw = map?.getMap();
    if (!raw || !picking) {
      setSnapped(null);
      return;
    }
    const onMove = (e: MapLayerMouseEvent) => {
      // Not while the map is dragged.
      if (e.originalEvent.buttons & 1) return;
      const now = draftNow.current;
      const next = snapStop(raw, e.point, notPickable(now), undefined, pickingPlatforms(now));
      setSnapped((was) => (was?.stop_idx === next?.stop_idx ? was : next));
    };
    const onLeave = () => setSnapped(null);
    raw.on("mousemove", onMove);
    raw.on("mouseout", onLeave);
    return () => {
      raw.off("mousemove", onMove);
      raw.off("mouseout", onLeave);
    };
  }, [map, picking]);

  // The stops the one pointed at would be run between: a new line's last
  // so far, an extension's (its terminus before any), the two a stop is
  // added between.
  const endIdxs =
    draft?.kind === "line-new"
      ? draft.stops.slice(-1)
      : draft?.kind === "line-extend"
        ? [draft.adds[draft.adds.length - 1] ?? draft.stop_idx]
        : draft?.kind === "line-stop-add"
          ? [draft.a, draft.b]
          : [];
  const endsKey = endIdxs.join(",");
  const ends = useMemo(
    () =>
      endsKey
        .split(",")
        .filter(Boolean)
        .map(
          (k) =>
            network.stops.features.find((f) => f.properties.stop_idx === Number(k))?.geometry.coordinates as
              | LonLat
              | undefined
        )
        .filter((c): c is LonLat => !!c),
    [network.stops, endsKey]
  );

  const data = useMemo<FeatureCollection>(() => {
    if (!picking || !snapped) return EMPTY;
    const features: FeatureCollection["features"] = ends.map((end) => ({
      type: "Feature",
      geometry: { type: "LineString", coordinates: [end, snapped.at] },
      properties: {},
    }));
    features.push({ type: "Feature", geometry: { type: "Point", coordinates: snapped.at }, properties: {} });
    return { type: "FeatureCollection", features };
  }, [picking, snapped, ends]);

  return (
    <Source key="explorer-pick-stop" id="explorer-pick-stop" type="geojson" data={data}>
      {/* The stretch a click adds: dashed, not run yet. */}
      <Layer
        id="explorer-pick-stop-band"
        type="line"
        filter={["==", ["geometry-type"], "LineString"]}
        paint={{ "line-color": theme.palette.primary.main, "line-width": 2, "line-dasharray": [2, 2] }}
      />
      {/* The stop a click takes, ringed as a line mode rings its stops. */}
      <Layer
        id="explorer-pick-stop-ring"
        type="circle"
        filter={["==", ["geometry-type"], "Point"]}
        paint={{
          "circle-radius": 10,
          "circle-color": "transparent",
          "circle-stroke-color": theme.palette.primary.main,
          "circle-stroke-width": 2,
        }}
      />
    </Source>
  );
}
