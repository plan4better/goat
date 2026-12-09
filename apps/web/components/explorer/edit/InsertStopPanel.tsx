/**
 * Add stop to line (3.1): the line and direction, and where the stop goes,
 * as the Stops tab draws the line: the stop before, the new one, the stop
 * after, the rail running on either side. The stop is chosen in its place
 * on the line — nearest where the line was clicked first, as a stop's
 * station is chosen — or on the map, the cursor a crosshair until one is
 * (the map fits the stretch: ExplorerMapLayers). With the Stops tab's
 * figures: each stop's minutes from the line's start, and between stops how
 * far and how long. The minutes from the stop before to the new one are
 * worked out per trip from its times either side and how far along the line
 * the stop lies, and shown (decided 8 Dec 2026: changed afterwards as any
 * running time is, 5.3). The Apply bar at the panel's foot says how far the
 * edit reaches and what it costs.
 */
import { Box, Stack, Typography } from "@mui/material";
import { useTheme } from "@mui/material/styles";
import { useCallback, useEffect, useMemo } from "react";
import { useTranslation } from "react-i18next";

import type { EditDraft } from "@/lib/explorer/edit/drafts";
import { metres } from "@/lib/explorer/edit/ops/geo";
import { modeOf, routeColor } from "@/lib/explorer/modes";
import { setEditDraft } from "@/lib/store/explorer/slice";
import { setMapCursor } from "@/lib/store/map/slice";

import { useDraftEditShown } from "@/hooks/explorer/useDraftEdit";
import {
  type LocationRow,
  useLocationsOfType,
  useRouteSummary,
  useRoutes,
  useStopsLine,
} from "@/hooks/explorer/useExplorerData";
import { useAppDispatch, useAppSelector } from "@/hooks/store/ContextHooks";

import { useExplorer } from "@/components/explorer/ExplorerContext";
import { RAIL, Rail, StopDot } from "@/components/explorer/LineDiagram";
import { RouteBadge } from "@/components/explorer/RouteBadge";
import { HopLine, StopMinutes } from "@/components/explorer/RouteStops";
import { PX } from "@/components/explorer/SectionHeader";
import { StopMarker } from "@/components/explorer/StopMarker";
import { directionLabel } from "@/components/explorer/directionWords";
import { FOCUS_NAME, HopDistance, RailEnd, STOP_ROW, StopLine } from "@/components/explorer/edit/LineRows";
import { NearestPicker } from "@/components/explorer/edit/StopDetails";

type Adding = Extract<EditDraft, { kind: "line-stop-add" }>;

type LonLat = [number, number];

const at = (s: LocationRow | undefined): LonLat | null =>
  s && s.lon !== null && s.lat !== null ? [s.lon, s.lat] : null;

export function InsertStopPanel({ draft }: { draft: Adding }) {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const dispatch = useAppDispatch();
  const { db, complete, window, dataPeriod, settings } = useExplorer();
  const date = useAppSelector((s) => s.explorer.date);
  const edit = useDraftEditShown();
  const route = useRoutes(db).data?.find((r) => r.route_idx === draft.scope.route_idx);
  const color = route ? routeColor(route.color, modeOf(route.route_type)) : theme.palette.text.disabled;
  // The stop being added and its stretches either side: what the edit is about.
  const focus = theme.palette.primary.main;
  // The direction of the variant shown, as the line's drawing names it.
  const drawing = useAppSelector((s) => s.explorer.drawing);
  const direction = drawing?.directions.find((d) => d.patterns.includes(draft.scope.pattern_idx));

  // Every stop or platform; the two it goes between, and the rest to pick.
  const stops = useLocationsOfType(db, 0);
  const byIdx = useMemo(() => new Map((stops.data ?? []).map((s) => [s.stop_idx, s])), [stops.data]);
  const [a, b] = [byIdx.get(draft.a), byIdx.get(draft.b)];
  const options = useMemo(
    () => (stops.data ?? []).filter((s) => s.stop_idx !== draft.a && s.stop_idx !== draft.b),
    [stops.data, draft.a, draft.b]
  );
  // Nearest where the line was clicked first, and how far from it.
  const away = useCallback(
    (o: LocationRow) => {
      const p = at(o);
      return p ? metres(p, draft.at) : null;
    },
    [draft.at]
  );

  // A crosshair while a stop is to be picked.
  const picking = draft.stop_idx === null;
  useEffect(() => {
    if (!picking) return;
    dispatch(setMapCursor("crosshair"));
    return () => {
      dispatch(setMapCursor(undefined));
    };
  }, [picking, dispatch]);

  // The line as the Stops tab has it (the same queries, kept): the stop
  // before's minutes from the start and its hop to the stop after.
  const summary = useRouteSummary(complete ? db : undefined, route, date, dataPeriod ?? window, settings);
  const fullDirection = summary.data?.directions
    .map((d) => d.direction)
    .find((d) => d.patterns.some((p) => p.pattern_idx === draft.scope.pattern_idx));
  const line = useStopsLine(
    complete ? db : undefined,
    route,
    fullDirection,
    draft.scope.pattern_idx,
    date,
    settings.periods
  );
  const lineStops = line.data?.stops ?? [];
  const k = lineStops.findIndex((s, i) => s.stop_idx === draft.a && lineStops[i + 1]?.stop_idx === draft.b);
  const [before, beyond] = k < 0 ? [undefined, undefined] : [lineStops[k], lineStops[k + 1]];

  // Its minutes after the stop before, as the edit works them out; changed
  // afterwards, if need be, as any running time is (5.3).
  const facts =
    edit?.built?.ok && edit.built.facts && "split_m" in edit.built.facts ? edit.built.facts : null;
  const split = facts?.split_m[draft.scope.pattern_idx] ?? null;
  const hopMin = before?.next_min ?? null;
  // As the edit itself times the variant shown: what applying gives.
  const afterMin = facts?.after_by_pattern[draft.scope.pattern_idx] ?? null;

  return (
    <Stack sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
      <Box sx={{ px: PX, pt: 0.5, pb: 1.5 }}>
        <Typography
          variant="caption"
          color="text.secondary"
          fontWeight={700}
          display="block"
          sx={{ mb: 0.25 }}>
          {t("explorer_add_stop_to_line")}
        </Typography>
        {/* The line and the direction it is added to, as a trip's header
            has them: the badge, then "→ place". */}
        {route && (
          <Stack direction="row" spacing={1.25} alignItems="center">
            <RouteBadge route={route} />
            {direction && (
              <Typography variant="h6" fontWeight="bold" noWrap sx={{ fontSize: 17, minWidth: 0 }}>
                {directionLabel(direction.name, t)}
              </Typography>
            )}
          </Stack>
        )}
      </Box>
      <Box sx={{ px: PX, pb: 2 }}>
        {/* Where it goes: the line clipped round it, as the Stops tab draws
            it; the rail running on above and below. The new stop and the
            stretches either side of it in the primary colour, for focus,
            the rail dashed there: a stretch not run yet. Their figures as
            the Stops tab's. */}
        <RailEnd color={color} />
        <StopLine color={color} name={a?.name ?? "…"} minutes={before?.minutes ?? null} />
        {/* From the stop before: how far, and its minutes, worked out. */}
        <HopLine color={focus} dashed>
          {draft.stop_idx !== null && (
            <Stack direction="row" alignItems="center" spacing={1}>
              <HopDistance metres={split?.[0] ?? null} />
              <Typography variant="caption" color="text.disabled" noWrap>
                {afterMin !== null ? t("explorer_n_min", { count: afterMin }) : "–"}
              </Typography>
            </Stack>
          )}
        </HopLine>
        <Stack direction="row" alignItems="center" spacing={1.5} sx={{ minHeight: STOP_ROW }}>
          <Box sx={{ position: "relative", width: RAIL, alignSelf: "stretch", flexShrink: 0 }}>
            <Rail color={focus} top bottom dashed />
            <StopDot color={focus} end={false} />
          </Box>
          {/* The stop, chosen in its place on the line, or on the map. */}
          <Box sx={{ flex: 1, minWidth: 0, py: 0.5 }}>
            <NearestPicker
              options={options}
              loading={stops.loading}
              away={away}
              value={draft.stop_idx}
              onChange={(stop_idx) => dispatch(setEditDraft({ ...draft, stop_idx }))}
              mark={<StopMarker size={10} fill={focus} />}
              label={t("explorer_add_stop_to_line")}
              placeholder={t("explorer_insert_choose")}
              noOptions={t("explorer_no_stops")}
              sx={FOCUS_NAME}
            />
          </Box>
          {draft.stop_idx !== null && (
            <StopMinutes
              minutes={before?.minutes != null && afterMin !== null ? before.minutes + afterMin : null}
            />
          )}
        </Stack>
        <HopLine color={focus} dashed>
          {draft.stop_idx !== null && (
            <Stack direction="row" alignItems="center" spacing={1}>
              <HopDistance metres={split?.[1] ?? null} />
              <Typography variant="caption" color="text.disabled" noWrap>
                {hopMin !== null && afterMin !== null
                  ? t("explorer_n_min", { count: hopMin - afterMin })
                  : "–"}
              </Typography>
            </Stack>
          )}
        </HopLine>
        <StopLine color={color} name={b?.name ?? "…"} minutes={beyond?.minutes ?? null} />
        <RailEnd color={color} />
      </Box>
    </Stack>
  );
}
