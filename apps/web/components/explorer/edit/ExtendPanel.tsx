/**
 * Extend a line (1.3): the line and direction, and the line's end as the Stops tab draws it: the terminus, the stops it runs on
 * to (each can be taken off again), and where the next is chosen, nearest
 * the last first, or on the map (a crosshair until the edit is applied).
 * Under them, extended at the end, the trips' destination: the new
 * terminus's name until the planner writes another. The Apply bar at the
 * panel's foot asks how far it reaches and says what it costs.
 */
import {
  Box,
  Divider,
  IconButton,
  InputAdornment,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import { useTheme } from "@mui/material/styles";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import type { EditDraft } from "@/lib/explorer/edit/drafts";
import { metres } from "@/lib/explorer/edit/ops/geo";
import { modeOf, routeColor } from "@/lib/explorer/modes";
import { setEditDraft } from "@/lib/store/explorer/slice";
import { setMapCursor } from "@/lib/store/map/slice";

import { useDraftEditShown } from "@/hooks/explorer/useDraftEdit";
import { type LocationRow, useLocationsOfType, useRoutes } from "@/hooks/explorer/useExplorerData";
import { useAppDispatch, useAppSelector } from "@/hooks/store/ContextHooks";

import FormLabelHelper from "@/components/common/FormLabelHelper";
import { useFieldLabelColor } from "@/components/common/useFieldLabelColor";
import { useExplorer } from "@/components/explorer/ExplorerContext";
import { RAIL, Rail } from "@/components/explorer/LineDiagram";
import { RouteBadge } from "@/components/explorer/RouteBadge";
import { HopLine } from "@/components/explorer/RouteStops";
import { PX } from "@/components/explorer/SectionHeader";
import { StopMarker } from "@/components/explorer/StopMarker";
import { directionLabel } from "@/components/explorer/directionWords";
import { FOCUS_NAME, HopDistance, RailEnd, STOP_ROW, StopLine } from "@/components/explorer/edit/LineRows";
import { MapPickNote } from "@/components/explorer/edit/MapPickNote";
import { NearestPicker, fieldSx } from "@/components/explorer/edit/StopDetails";
import { SELECTOR_HEIGHT } from "@/components/map/panels/common/Selector";

type Extending = Extract<EditDraft, { kind: "line-extend" }>;

/** The destination field as a direction picker (GOAT's dropdown) shows a
 * direction: as tall, "→ Place" in its bold body text, 14 px in. */
const DESTINATION_SX = {
  ...fieldSx(SELECTOR_HEIGHT),
  // Doubled (&&): over fieldSx's own 13 px text and 10 px inset.
  "&& .MuiOutlinedInput-root": { typography: "body2", fontWeight: "bold" },
  "&& .MuiInputBase-input": { pl: "0.3em" },
};

export function ExtendPanel({ draft }: { draft: Extending }) {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const dispatch = useAppDispatch();
  const { db } = useExplorer();
  const edit = useDraftEditShown();
  const route = useRoutes(db).data?.find((r) => r.route_idx === draft.scope.route_idx);
  const color = route ? routeColor(route.color, modeOf(route.route_type)) : theme.palette.text.disabled;
  const drawing = useAppSelector((s) => s.explorer.drawing);
  const direction = drawing?.directions.find((d) => d.patterns.includes(draft.scope.pattern_idx));
  const refused =
    edit?.building?.kind === "line-extend" && edit.built && !edit.built.ok ? edit.built.refused : null;

  const stops = useLocationsOfType(db, 0);
  const byIdx = useMemo(() => new Map((stops.data ?? []).map((s) => [s.stop_idx, s])), [stops.data]);
  const options = useMemo(
    () => (stops.data ?? []).filter((s) => s.stop_idx !== draft.stop_idx && !draft.adds.includes(s.stop_idx)),
    [stops.data, draft.stop_idx, draft.adds]
  );
  // Nearest the stop it would run on from first: the last added, else the terminus.
  const from = byIdx.get(draft.adds[draft.adds.length - 1] ?? draft.stop_idx);
  const away = useCallback(
    (o: LocationRow) =>
      o.lon !== null && o.lat !== null && from?.lon != null && from?.lat != null
        ? metres([o.lon, o.lat], [from.lon, from.lat])
        : null,
    [from]
  );

  // A crosshair: a stop clicked on the map is the next one.
  useEffect(() => {
    dispatch(setMapCursor("crosshair"));
    return () => {
      dispatch(setMapCursor(undefined));
    };
  }, [dispatch]);

  // Back to no stops, a destination typed goes too: the next stops picked
  // name their own.
  const set = (adds: number[]) =>
    dispatch(setEditDraft({ ...draft, adds, ...(adds.length ? {} : { destination: undefined }) }));
  // Its title coloured as the pickers' are, focused or not.
  const [focused, setFocused] = useState(false);
  const labelColor = useFieldLabelColor(false, focused);
  // The new terminus's name, as the edit takes it (its station's, else its
  // own): said by the edit refused too, its destination left empty.
  const lastName = (edit?.building?.kind === "line-extend" ? edit.building.built.facts?.to_name : null) ?? "";
  // As the Insert panel draws the line about a stop (LineRows): the line's
  // own rail running on past the terminus, the new stretch dashed beyond it,
  // the new stops in the primary colour; the outermost is the line's end.
  const focus = theme.palette.primary.main;
  const atEnd = draft.end === "end";
  const terminus = (
    <StopLine
      key="t"
      color={color}
      name={byIdx.get(draft.stop_idx)?.name ?? "…"}
      end={!draft.adds.length}
      rail={
        <>
          <Rail color={color} top={atEnd} bottom={!atEnd} />
          <Rail color={focus} top={!atEnd} bottom={atEnd} dashed />
        </>
      }
    />
  );
  const added = draft.adds.map((a, j) => (
    <StopLine
      key={`a${j}`}
      color={focus}
      nameColor="primary.main"
      name={byIdx.get(a)?.name ?? "…"}
      end={j === draft.adds.length - 1}
      rail={<Rail color={focus} top bottom dashed />}
      action={
        <Tooltip title={t("explorer_extend_remove")} placement="top">
          <IconButton
            size="small"
            aria-label={t("explorer_extend_remove")}
            onClick={() => set(draft.adds.filter((_, x) => x !== j))}
            sx={{ color: "text.secondary" }}>
            <Icon iconName={ICON_NAME.XCLOSE} style={{ fontSize: 11 }} htmlColor="inherit" />
          </IconButton>
        </Tooltip>
      }
    />
  ));
  // Each gap out from the terminus: how far, and how long as the trips are
  // timed (changed afterwards as any running time is, 5.3).
  const hops =
    edit?.building?.kind === "line-extend" && edit.building.built.ok ? edit.building.built.facts.hops : [];
  const gap = (o: number) => (
    <HopLine key={`h${o}`} color={focus} dashed>
      {hops[o] && (
        <Stack direction="row" alignItems="center" spacing={1}>
          <HopDistance metres={hops[o].metres} />
          <Typography variant="caption" color="text.disabled" noWrap>
            {t("explorer_n_min", { count: hops[o].minutes - (hops[o - 1]?.minutes ?? 0) })}
          </Typography>
        </Stack>
      )}
    </HopLine>
  );
  const picker = (
    <Stack key="pick" direction="row" alignItems="center" spacing={1.5} sx={{ minHeight: STOP_ROW }}>
      <Box sx={{ position: "relative", width: RAIL, alignSelf: "stretch", flexShrink: 0 }}>
        <Rail color={focus} top={atEnd} bottom={!atEnd} dashed />
      </Box>
      <Box sx={{ flex: 1, minWidth: 0, py: 0.5 }}>
        {/* How stops are picked, till the first is, as a new line's: over
            the field, the rail running on beside it. */}
        {!draft.adds.length && <MapPickNote />}
        <NearestPicker
          // Empty again for the next stop, once one is added.
          key={draft.adds.length}
          options={options}
          loading={stops.loading}
          away={away}
          value={null}
          onChange={(s) => s !== null && set([...draft.adds, s])}
          mark={<StopMarker size={10} fill={focus} />}
          label={t("explorer_extend_add")}
          placeholder={t("explorer_insert_choose")}
          noOptions={t("explorer_no_stops")}
          sx={FOCUS_NAME}
        />
      </Box>
    </Stack>
  );

  return (
    <Stack sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
      <Box sx={{ px: PX, pt: 0.5, pb: 1.5 }}>
        <Typography
          variant="caption"
          color="text.secondary"
          fontWeight={700}
          display="block"
          sx={{ mb: 0.25 }}>
          {t("explorer_extend_line")}
        </Typography>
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
        {/* In the trips' order: outward from the terminus at the end, in
            towards it at the start. */}
        {atEnd ? (
          <>
            <RailEnd color={color} />
            {terminus}
            {added.flatMap((row, o) => [gap(o), row])}
            {picker}
          </>
        ) : (
          <>
            {picker}
            {/* Outermost first: each stop, then the gap in to the one nearer. */}
            {added.flatMap((row, o) => [gap(o), row]).reverse()}
            {terminus}
            <RailEnd color={color} />
          </>
        )}
      </Box>
      {/* Extended at the end, the trips are headed for it. */}
      {draft.end === "end" && draft.adds.length > 0 && (
        <>
          <Divider />
          {/* Titled as the Apply to picker is (GOAT's field label). */}
          <Box sx={{ px: PX, pt: 1.5, pb: 2 }}>
            <FormLabelHelper label={t("explorer_extend_destination")} color={labelColor} />
            {/* As a direction picker shows a direction: its arrow, then where. */}
            <TextField
              size="small"
              fullWidth
              value={draft.destination ?? lastName}
              error={refused?.field === "destination"}
              helperText={refused?.field === "destination" ? t(`explorer_field_${refused.code}`) : undefined}
              onChange={(e) => dispatch(setEditDraft({ ...draft, destination: e.target.value }))}
              onFocus={() => setFocused(true)}
              onBlur={() => setFocused(false)}
              inputProps={{ "aria-label": t("explorer_extend_destination") }}
              InputProps={{
                startAdornment: (
                  <InputAdornment position="start" sx={{ ml: "14px", mr: 0 }}>
                    <Typography variant="body2" fontWeight="bold" color="text.primary" aria-hidden>
                      →
                    </Typography>
                  </InputAdornment>
                ),
              }}
              sx={DESTINATION_SX}
            />
          </Box>
        </>
      )}
    </Stack>
  );
}
