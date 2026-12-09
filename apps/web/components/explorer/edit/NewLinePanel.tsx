/**
 * Draw a new line (1.1), the Route tool's panel, laid out as the other edit
 * panels (Extend line): a heading with the line as it will look (its badge
 * and name), its fields titled above them; its stops as the Stops tab draws
 * a line, picked on the map in order (or here, nearest the last first), each
 * can be taken off again; then its schedule, set in the Scheduler and listed
 * as the Scheduler lists service patterns, with the times and trips the line
 * gets on each. Its running time is worked out (the network's average speed
 * for its mode) and said with its trips, changed afterwards as any running
 * time is. The Apply bar at the panel's foot creates it.
 */
import {
  Box,
  ButtonBase,
  Divider,
  IconButton,
  MenuItem,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import { useTheme } from "@mui/material/styles";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import type { EditDraft, NewLineValues } from "@/lib/explorer/edit/drafts";
import { metres } from "@/lib/explorer/edit/ops/geo";
import { type NewLineField, newLineProblems, withDefaults } from "@/lib/explorer/edit/ops/newLine";
import { modeOf, routeColor } from "@/lib/explorer/modes";
import { patternColors } from "@/lib/explorer/patternColors";
import { setEditDraft } from "@/lib/store/explorer/slice";
import { setMapCursor } from "@/lib/store/map/slice";

import { useDraftEditShown } from "@/hooks/explorer/useDraftEdit";
import {
  type LocationRow,
  type RouteRow,
  useAgencies,
  useLocationsOfType,
  useServiceDayTypes,
} from "@/hooks/explorer/useExplorerData";
import { useAppDispatch } from "@/hooks/store/ContextHooks";

import FormLabelHelper from "@/components/common/FormLabelHelper";
import { useExplorer } from "@/components/explorer/ExplorerContext";
import { Rail } from "@/components/explorer/LineDiagram";
import { RouteBadge, routeName } from "@/components/explorer/RouteBadge";
import { PatternRow } from "@/components/explorer/RouteCalendar";
import { ICON_GAP, PX } from "@/components/explorer/SectionHeader";
import { StopMarker } from "@/components/explorer/StopMarker";
import { FOCUS_NAME, StopLine } from "@/components/explorer/edit/LineRows";
import { ColourField } from "@/components/explorer/edit/RouteDetails";
import { SchedulerDialog } from "@/components/explorer/edit/SchedulerDialog";
import {
  DetailsSection,
  NearestPicker,
  OPTION_SX,
  POPUP_SX,
  fieldSx,
} from "@/components/explorer/edit/StopDetails";
import { modeIcon } from "@/components/explorer/modeIcon";
import { SELECTOR_HEIGHT } from "@/components/map/panels/common/Selector";
import { useMapView } from "@/components/map/panels/filter/area/useMapView";

type Drawing = Extract<EditDraft, { kind: "line-new" }>;

/** The basic route types, in the order riders meet them most. */
const ROUTE_TYPES = [3, 11, 0, 1, 2, 12, 4, 5, 6, 7];

/** Its fields, as tall as the other edit panels' (the direction picker). */
const NEW_FIELD_SX = fieldSx(SELECTOR_HEIGHT);

export function NewLinePanel({ draft }: { draft: Drawing }) {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const dispatch = useAppDispatch();
  const { db, window } = useExplorer();
  const edit = useDraftEditShown();
  const agencies = useAgencies(db).data ?? [];
  // The network's services as the Scheduler lists them, in its colours.
  const types = useServiceDayTypes(db, window).data;
  const patterns = useMemo(() => {
    const all = types ?? [];
    const colors = patternColors(all);
    return new Map(all.map((ty, i) => [Number(ty.key), { type: ty, color: colors[i] }]));
  }, [types]);
  const running = useMemo(() => new Set((types ?? []).flatMap((ty) => ty.days)).size, [types]);
  const stops = useLocationsOfType(db, 0);
  const byIdx = useMemo(() => new Map((stops.data ?? []).map((s) => [s.stop_idx, s])), [stops.data]);
  const [touched, setTouched] = useState<Set<NewLineField>>(() => new Set());
  // The Scheduler, open over the panel.
  const [scheduling, setScheduling] = useState(false);
  const values = draft.values;
  const color =
    values.color && /^[0-9A-Fa-f]{6}$/.test(values.color)
      ? `#${values.color}`
      : routeColor(null, modeOf(values.route_type));
  const facts = edit?.building?.kind === "line-new" && edit.built?.ok ? edit.building.built.facts : null;
  // A refusal about the schedule (no departures, its service gone), said
  // under it: it has a field, so no toast says it.
  const scheduleRefused =
    edit?.building?.kind === "line-new" &&
    edit.built &&
    !edit.built.ok &&
    edit.built.refused.field === "schedule"
      ? edit.built.refused.code
      : null;
  // The stop to pick next: what the edit is about.
  const focus = theme.palette.primary.main;

  // A crosshair: a stop clicked on the map is the next one.
  useEffect(() => {
    dispatch(setMapCursor("crosshair"));
    return () => {
      dispatch(setMapCursor(undefined));
    };
  }, [dispatch]);

  const set = (f: NewLineField, next: Partial<NewLineValues>) => {
    setTouched((s) => (s.has(f) ? s : new Set(s).add(f)));
    dispatch(setEditDraft({ ...draft, values: { ...values, ...next } }));
  };
  const setStops = (next: number[]) => dispatch(setEditDraft({ ...draft, stops: next }));
  const problems = newLineProblems(values);
  const error = (f: NewLineField) =>
    touched.has(f) && problems[f] ? t(`explorer_field_${problems[f]}`) : undefined;
  const leave = (f: NewLineField) => () => setTouched((s) => new Set(s).add(f));

  // Stops nearest first: to the last picked, or, for the first, to the
  // middle of the map (what the user is looking at), as it moves.
  const from = byIdx.get(draft.stops[draft.stops.length - 1]);
  const view = useMapView(!from).bounds;
  const origin: [number, number] | null =
    from?.lon != null && from?.lat != null
      ? [from.lon, from.lat]
      : view
        ? [(view[0] + view[2]) / 2, (view[1] + view[3]) / 2]
        : null;
  const [ox, oy] = origin ?? [null, null];
  const away = useCallback(
    (o: LocationRow) =>
      o.lon !== null && o.lat !== null && ox !== null && oy !== null
        ? metres([o.lon, o.lat], [ox, oy])
        : null,
    [ox, oy]
  );

  // A field titled above it, as the other edit panels' (FormLabelHelper).
  const titled = (label: string, field: ReactNode, flex = 1) => (
    <Box sx={{ flex, minWidth: 0 }}>
      <FormLabelHelper label={label} color="text.secondary" />
      {field}
    </Box>
  );
  const text = (f: "short_name" | "long_name", label: string) =>
    titled(
      label,
      <TextField
        size="small"
        fullWidth
        value={values[f]}
        error={!!error(f)}
        helperText={error(f)}
        onBlur={leave(f)}
        onChange={(e) => set(f, { [f]: e.target.value })}
        inputProps={{ "aria-label": label }}
        sx={NEW_FIELD_SX}
      />,
      f === "long_name" ? 2 : 1
    );
  const select = (
    label: string,
    value: string | number,
    options: { value: string | number; label: string; icon?: ICON_NAME }[],
    onChange: (v: string) => void
  ) =>
    titled(
      label,
      <TextField
        select
        size="small"
        fullWidth
        value={value}
        onChange={(e) => onChange(e.target.value)}
        SelectProps={{
          SelectDisplayProps: { "aria-label": label },
          MenuProps: { PaperProps: { sx: POPUP_SX } },
        }}
        sx={NEW_FIELD_SX}>
        {options.map((o) => (
          <MenuItem key={String(o.value)} value={o.value} sx={OPTION_SX}>
            <Stack direction="row" alignItems="center" spacing={ICON_GAP} sx={{ minWidth: 0 }}>
              {o.icon && <Icon iconName={o.icon} style={{ fontSize: 12 }} htmlColor="inherit" />}
              <Typography noWrap sx={{ fontSize: "0.8125rem" }}>
                {o.label}
              </Typography>
            </Stack>
          </MenuItem>
        ))}
      </TextField>
    );

  // The line as it will look, for the heading's badge.
  const preview: RouteRow = {
    route_idx: -1,
    route_id: "",
    short_name: values.short_name.trim() || null,
    long_name: values.long_name.trim() || null,
    route_type: values.route_type,
    color: color.slice(1),
    text_color: null,
    trip_lo: null,
    trip_hi: null,
    agency_idx: values.agency_idx,
    agency_id: null,
    agency: null,
  };
  const named = !!(preview.short_name || preview.long_name);
  const runMin = facts?.running_min ?? [];
  const runtime = !runMin.length
    ? null
    : Math.min(...runMin) === Math.max(...runMin)
      ? t("explorer_n_min", { count: runMin[0] })
      : `${Math.min(...runMin)} ${t("explorer_date_to")} ${t("explorer_n_min", { count: Math.max(...runMin) })}`;

  return (
    <Stack sx={{ flex: 1, minHeight: 0, overflowY: "auto", pb: 2 }}>
      {/* As the other edit panels' heading: what the edit is, then the line
          as it will look. */}
      <Box sx={{ px: PX, pt: 0.5, pb: 2 }}>
        <Typography
          variant="caption"
          color="text.secondary"
          fontWeight={700}
          display="block"
          sx={{ mb: 0.25 }}>
          {t("explorer_new_line")}
        </Typography>
        <Stack direction="row" spacing={1.25} alignItems="center">
          <RouteBadge route={preview} />
          <Typography
            variant="h6"
            fontWeight="bold"
            noWrap
            color={named ? "text.primary" : "text.disabled"}
            sx={{ fontSize: 17, minWidth: 0 }}>
            {/* As a line's own panel names it beside its badge (routeName):
                its long name, else its mode; "Unnamed" only with no name. */}
            {named ? routeName(preview, t) : t("explorer_new_line_unnamed")}
          </Typography>
        </Stack>
      </Box>
      <Stack spacing="12px" sx={{ px: PX, pb: 2 }}>
        <Stack direction="row" spacing={3}>
          {text("short_name", t("explorer_line_field_short_name"))}
          {text("long_name", t("explorer_line_field_long_name"))}
        </Stack>
        <Stack direction="row" spacing={3}>
          {select(
            t("explorer_line_field_mode"),
            values.route_type,
            ROUTE_TYPES.map((k) => ({
              value: k,
              label: t(`explorer_mode_${modeOf(k)}`),
              icon: modeIcon(modeOf(k)),
            })),
            (v) => set("route_type", { route_type: Number(v) })
          )}
          {titled(
            t("explorer_line_field_color"),
            <ColourField
              value={values.color}
              label={t("explorer_line_field_color")}
              error={error("color")}
              onBlur={leave("color")}
              onChange={(v) => set("color", { color: v })}
              sx={NEW_FIELD_SX}
            />
          )}
        </Stack>
        {agencies.length > 1 &&
          select(
            t("explorer_line_field_agency"),
            values.agency_idx,
            agencies.map((a) => ({ value: a.agency_idx, label: a.name ?? String(a.agency_idx) })),
            (v) => set("agency_idx", { agency_idx: Number(v) })
          )}
      </Stack>

      <Divider />
      <DetailsSection icon={ICON_NAME.ROUTE} label={t("explorer_new_line_stops")}>
        {/* As the edit panels draw a line (LineRows): its stops in its
            colour, the next to pick in the primary colour on a dashed rail. */}
        <Box sx={{ px: PX, pb: 2 }}>
          {/* How stops are picked, till the first is: a map drawn above
              the words, centred. */}
          {!draft.stops.length && (
            <Stack alignItems="center" spacing={2} sx={{ py: 2, mb: 1, textAlign: "center" }}>
              <Icon
                iconName={ICON_NAME.MAP}
                style={{ fontSize: 32 }}
                htmlColor="inherit"
                sx={{ color: "text.disabled" }}
              />
              <Typography variant="caption" color="text.secondary">
                {t("explorer_new_line_stops_note")}
              </Typography>
            </Stack>
          )}
          {draft.stops.map((s, j) => (
            <StopLine
              key={`${s}:${j}`}
              color={color}
              name={byIdx.get(s)?.name ?? "…"}
              end={j === 0 || j === draft.stops.length - 1}
              rail={
                <>
                  <Rail color={color} top={j > 0} bottom={j < draft.stops.length - 1} />
                  {j === draft.stops.length - 1 && <Rail color={focus} top={false} bottom dashed />}
                </>
              }
              action={
                <Tooltip title={t("explorer_extend_remove")} placement="top">
                  <IconButton
                    size="small"
                    aria-label={t("explorer_extend_remove")}
                    onClick={() => setStops(draft.stops.filter((_, x) => x !== j))}
                    sx={{ color: "text.secondary" }}>
                    <Icon iconName={ICON_NAME.XCLOSE} style={{ fontSize: 11 }} htmlColor="inherit" />
                  </IconButton>
                </Tooltip>
              }
            />
          ))}
          {/* The search the whole width, as the fields above. */}
          <Box sx={{ mt: draft.stops.length ? 1 : 0 }}>
            <NearestPicker
              // Empty again for the next stop, once one is added.
              key={draft.stops.length}
              options={stops.data ?? []}
              loading={stops.loading}
              away={away}
              value={null}
              onChange={(s) =>
                s !== null && s !== draft.stops[draft.stops.length - 1] && setStops([...draft.stops, s])
              }
              mark={<StopMarker size={10} fill={focus} />}
              label={t("explorer_extend_add")}
              placeholder={t("explorer_insert_choose")}
              noOptions={t("explorer_no_stops")}
              sx={FOCUS_NAME}
            />
          </Box>
        </Box>
      </DetailsSection>

      <Divider />
      <DetailsSection icon={ICON_NAME.CLOCK} label={t("explorer_schedule_tab")}>
        <Box sx={{ px: PX }}>
          {/* Each service pattern as the Scheduler lists it, with the line's
              times and trips each way on it. */}
          {values.schedule.length > 0 && (
            <Stack divider={<Divider flexItem />} sx={{ mb: 1.5 }}>
              {values.schedule.map((e, k) => {
                const p = "service_idx" in e.service ? patterns.get(e.service.service_idx) : undefined;
                if (!p) return null;
                const run = withDefaults(e);
                return (
                  <PatternRow
                    key={k}
                    type={p.type}
                    color={p.color}
                    of="line"
                    period={{ days: running }}
                    framed
                    notes={[
                      { icon: ICON_NAME.CLOCK, text: `${run.first} ${t("explorer_date_to")} ${run.last}` },
                      ...(facts?.per_pattern[k] !== undefined
                        ? [
                            {
                              icon: ICON_NAME.BUS,
                              text: t("explorer_new_line_per_direction", { count: facts.per_pattern[k] }),
                            },
                          ]
                        : []),
                    ]}
                  />
                );
              })}
            </Stack>
          )}
          {/* What to do next, the whole width: on to the Scheduler. Drawn
              as the stop picker above (FOCUS_NAME): a field in the primary
              colour, its words 10 px in, its arrow where the picker's is. */}
          <ButtonBase
            onClick={() => setScheduling(true)}
            sx={{
              width: "100%",
              height: SELECTOR_HEIGHT,
              justifyContent: "space-between",
              pl: "10px",
              pr: "14px",
              border: 1,
              borderColor: "primary.main",
              borderRadius: 1,
              bgcolor: "background.paper",
              color: "primary.main",
              fontSize: "0.8125rem",
              "&:hover": { borderColor: "primary.dark" },
            }}>
            {t("explorer_scheduler_open")}
            <Icon iconName={ICON_NAME.CHEVRON_RIGHT} style={{ fontSize: 12 }} htmlColor="inherit" />
          </ButtonBase>
          {/* The schedule's problem, said here, once there is one to say:
              its fields', else what building the line found. */}
          {values.schedule.length > 0 && (problems.schedule || scheduleRefused) && (
            <Typography variant="caption" color="error" display="block" sx={{ mt: 0.5 }}>
              {problems.schedule
                ? t(`explorer_field_${problems.schedule}`)
                : t(
                    scheduleRefused === "missing_service"
                      ? "explorer_field_missing_service"
                      : `explorer_check_${scheduleRefused}`
                  )}
            </Typography>
          )}
          {/* What it makes: its trips each way, and its running time,
              worked out (each way's, a range where they differ). */}
          {facts && (
            <Stack direction="row" spacing={4} sx={{ mt: 2 }}>
              {[
                [
                  t("explorer_new_line_trips_label"),
                  t("explorer_new_line_per_direction", { count: facts.per_direction }),
                ],
                [t("explorer_service_tab_runtime"), runtime],
              ].map(([label, value]) => (
                <Box key={label} sx={{ flex: 1, minWidth: 0 }}>
                  <Typography variant="caption" color="text.secondary" display="block">
                    {label}
                  </Typography>
                  <Typography variant="body2" fontWeight={700} noWrap>
                    {value}
                  </Typography>
                </Box>
              ))}
            </Stack>
          )}
        </Box>
      </DetailsSection>
      {scheduling && (
        <SchedulerDialog
          value={values.schedule}
          onSave={(schedule) => dispatch(setEditDraft({ ...draft, values: { ...values, schedule } }))}
          onClose={() => setScheduling(false)}
        />
      )}
    </Stack>
  );
}
