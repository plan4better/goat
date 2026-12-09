/**
 * The service dialog (4.1; decided 25 Nov 2026, in place of board 22's
 * Service tab): a line's service edited in steps, so the edits that change
 * when it runs need no room in the panels.
 *
 * 1. What changes, on the line and one of its directions: its headways
 *    (4.1; per time period, the headway on the Explorer's date with a field
 *    for the new one, a period left empty staying as it is), its span (4.2;
 *    the first and last departure), its speed (5.2; running times faster
 *    or slower by a percentage, all day or in one period) or its running
 *    times (5.3; the direction's stops as the Stops tab draws them, each
 *    stretch with its distance and a field for its minutes, the minutes it
 *    takes now shown in it; all day or in one period).
 * 2. Service patterns: which of the line's patterns (as the Schedule tab
 *    has them) it changes, picked and let go with a click; the one the
 *    Explorer's date is on to start with. Patterns sharing trips (a service
 *    on both) are picked together, said on each. Headways and span copy
 *    trips, so they need a service common to a group's days; speed and
 *    running time change the trips there are, so they do not.
 *
 * Preview hands the edit to the Apply bar, where every edit ends; its Edit
 * brings the dialog back with what was set.
 */
import { Box, Button, ButtonBase, Checkbox, Divider, Stack, TextField, Typography } from "@mui/material";
import { Fragment, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import type { DayType } from "@/lib/explorer/derive/serviceCalendar";
import { type ServiceDraft, type ServiceTarget, isServiceDraft } from "@/lib/explorer/edit/drafts";
import {
  HEADWAY_MAX,
  HEADWAY_MIN,
  type HeadwayPeriod,
  editableGroup,
  serviceGroups,
} from "@/lib/explorer/edit/ops/headway";
import { HOP_MAX, HOP_MIN } from "@/lib/explorer/edit/ops/hopTime";
import { SPEED_MAX, SPEED_MIN } from "@/lib/explorer/edit/ops/speed";
import { clock, dateSpan, timeOf } from "@/lib/explorer/format";
import { modeOf, routeColor } from "@/lib/explorer/modes";
import { patternColors } from "@/lib/explorer/patternColors";
import { periodName } from "@/lib/explorer/settings";
import { setEditDraft, setServiceDialog } from "@/lib/store/explorer/slice";

import {
  useDirectionServices,
  useRouteSummary,
  useRoutes,
  useServiceDayTypes,
  useStopsLine,
} from "@/hooks/explorer/useExplorerData";
import { useAppDispatch, useAppSelector } from "@/hooks/store/ContextHooks";

import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";
import { directionItems } from "@/components/explorer/DirectionPicker";
import { useExplorer } from "@/components/explorer/ExplorerContext";
import { Rail } from "@/components/explorer/LineDiagram";
import { PatternRow, dayTypeName, pickRowSx } from "@/components/explorer/RouteCalendar";
import { HopLine } from "@/components/explorer/RouteStops";
import { CHECKBOX_SX, SectionHeader } from "@/components/explorer/SectionHeader";
import { SegmentedSwitch } from "@/components/explorer/SegmentedSwitch";
import { directionLabel } from "@/components/explorer/directionWords";
import { DialogTipAnchor, HopDistance, StopLine } from "@/components/explorer/edit/LineRows";
import Selector from "@/components/map/panels/common/Selector";

/** Minutes as typed: a whole number in range, else null. */
function minutesOf(text: string): number | null {
  const t = text.trim();
  if (!/^\d+$/.test(t)) return null;
  const n = Number(t);
  return n >= HEADWAY_MIN && n <= HEADWAY_MAX ? n : null;
}

/** A percentage as typed, signed or not: a whole number in range and not
 * zero, else null. */
export function percentOf(text: string): number | null {
  const t = text.trim().replace(/%$/, "").trim();
  if (!/^[+-]?\d+$/.test(t)) return null;
  const n = Number(t);
  return n !== 0 && n >= SPEED_MIN && n <= SPEED_MAX ? n : null;
}

type What = "headway" | "span" | "speed" | "runtime";

/** The running times' Now and New columns, as the headways' have them. */
export const HOP_NOW_W = 48;
export const HOP_NEW_W = 72;
const WHAT_OF: Record<ServiceDraft["kind"], What> = {
  "line-headway": "headway",
  "line-span": "span",
  "line-speed": "speed",
  "line-runtime": "runtime",
};

export function ServiceDialog() {
  const service = useAppSelector((s) => s.explorer.edit.service);
  // Mounted while open only: each opening starts from what it opens on.
  return service ? (
    <Dialog
      route_idx={service.route_idx}
      direction={service.direction}
      open={service.what}
      hop={service.hop}
    />
  ) : null;
}

function Dialog({
  route_idx,
  direction,
  open,
  hop,
}: {
  route_idx: number;
  direction: number | null;
  /** The tab it opens on; none, Headway. */
  open?: What;
  /** The stretch to start typing in (the line menu's). */
  hop?: { a: number; b: number };
}) {
  const { t, i18n } = useTranslation("common");
  const dispatch = useAppDispatch();
  const { db, complete, window, dataPeriod, settings } = useExplorer();
  const date = useAppSelector((s) => s.explorer.date) as string;
  const draft = useAppSelector((s) => s.explorer.edit.draft);
  const route = useRoutes(db).data?.find((r) => r.route_idx === route_idx);
  // The headways now, as the Overview counts them.
  const summary = useRouteSummary(complete ? db : undefined, route, date, dataPeriod ?? window, settings);
  // The network's service patterns, as the Scheduler lists them: the line's
  // own are picked from (its direction's services).
  const serviceTypes = useServiceDayTypes(db, window).data;
  // Reopened from the Apply bar: what was set.
  const before = isServiceDraft(draft) && draft.route_idx === route_idx ? draft : null;
  const [what, setWhat] = useState<What>(before ? WHAT_OF[before.kind] : (open ?? "headway"));

  const directions = summary.data?.directions ?? [];
  const directionChoices = route
    ? directionItems(
        directions.map((d) => d.direction),
        route,
        t,
        null
      ).filter((it) => String(it.value).endsWith(":"))
    : [];
  const [dirKey, setDirKey] = useState<number | null>(before?.direction.key ?? direction);
  const shown = directions.find((d) => d.direction.key === dirKey) ?? directions[0];
  const patterns = useMemo(() => shown?.direction.patterns.map((p) => p.pattern_idx) ?? [], [shown]);
  const services = useDirectionServices(db, route_idx, patterns).data;
  // The direction's stretches, on its main variant as the Stops tab draws
  // it: each with the minutes its trips take now.
  const line = useStopsLine(
    complete ? db : undefined,
    route,
    shown?.direction,
    patterns[0],
    date,
    settings.periods
  );
  const lineStops = line.data?.stops ?? [];
  const gaps = lineStops.slice(0, -1).map((s, i) => ({
    key: `${s.stop_idx}-${lineStops[i + 1].stop_idx}`,
    a: s.stop_idx,
    b: lineStops[i + 1].stop_idx,
  }));
  const lineColor = route ? routeColor(route.color, modeOf(route.route_type)) : "";

  const [step, setStep] = useState<1 | 2>(1);
  const [typed, setTyped] = useState<Record<string, string>>(
    Object.fromEntries(
      (before?.kind === "line-headway" ? before.periods : []).map((p) => [p.key, String(p.minutes)])
    )
  );
  // Span: the first and last departure as typed; empty stays as it is.
  const spanBefore = before?.kind === "line-span" ? before.span : null;
  const [firstText, setFirstText] = useState(spanBefore?.first_s == null ? "" : clock(spanBefore.first_s));
  const [lastText, setLastText] = useState(spanBefore?.last_s == null ? "" : clock(spanBefore.last_s));
  const first_s = timeOf(firstText);
  const last_s = timeOf(lastText);
  const spanBad = (!!firstText.trim() && first_s === null) || (!!lastText.trim() && last_s === null);
  const spanOrder = first_s !== null && last_s !== null && last_s < first_s;
  // Speed: the percentage, and the period it applies in (all day: "").
  const speedBefore = before?.kind === "line-speed" ? before : null;
  const [percentText, setPercentText] = useState(
    speedBefore ? `${speedBefore.percent > 0 ? "+" : ""}${speedBefore.percent}` : ""
  );
  // Running time: the minutes typed per stretch ("a-b"), and the period,
  // Speed's own.
  const runtimeBefore = before?.kind === "line-runtime" ? before : null;
  const [periodKey, setPeriodKey] = useState((speedBefore ?? runtimeBefore)?.period?.key ?? "");
  const [gapText, setGapText] = useState<Record<string, string>>(
    Object.fromEntries((runtimeBefore?.hops ?? []).map((h) => [`${h.a}-${h.b}`, String(h.minutes)]))
  );
  const gapBad = (key: string) => {
    const v = (gapText[key] ?? "").trim();
    return !!v && !(/^\d+$/.test(v) && Number(v) >= HOP_MIN && Number(v) <= HOP_MAX);
  };
  // The stretches typed, and whether any is out of range.
  const typedHops = gaps.flatMap((g) => {
    const v = (gapText[g.key] ?? "").trim();
    return /^\d+$/.test(v) ? [{ a: g.a, b: g.b, minutes: Number(v) }] : [];
  });
  const minutesBad = gaps.some((g) => gapBad(g.key));
  const periodItems = [
    { value: "", label: t("explorer_speed_all_day") },
    ...settings.periods.map((p) => ({
      value: p.key,
      label: `${periodName(p.key, settings.periods, t)} · ${clock(p.start_s)}–${clock(p.end_s)}`,
    })),
  ];
  const percent = percentOf(percentText);
  const percentBad = !!percentText.trim() && percent === null;
  const changed: HeadwayPeriod[] = settings.periods.flatMap((p) => {
    const m = minutesOf(typed[p.key] ?? "");
    return m === null ? [] : [{ key: p.key, start_s: p.start_s, end_s: p.end_s, minutes: m }];
  });
  const invalid = settings.periods.some((p) => (typed[p.key] ?? "").trim() && !minutesOf(typed[p.key]));

  // The direction's service patterns (decided 9 Dec 2026): each service its
  // trips run on, as a pattern with its days and its trips a day here,
  // picked freely; patterns on the same days are changed together
  // (serviceGroups).
  const types = useMemo(
    () =>
      services && serviceTypes
        ? serviceTypes
            .filter((ty) => services.has(Number(ty.key)))
            .map((ty) => ({ ...ty, lines: undefined, trips: services.get(Number(ty.key)) ?? 0 }))
        : [],
    [services, serviceTypes]
  );
  const colors = useMemo(() => patternColors(types), [types]);
  // Days any of them runs: what a row need not say again.
  const runningDays = useMemo(() => new Set(types.flatMap((ty) => ty.days)).size, [types]);
  const [picked, setPicked] = useState<Set<string> | null>(
    before ? new Set(before.groups.flatMap((g) => g.types)) : null
  );
  // To start with: those running on the Explorer's date.
  // To start with: those running on the date, the busiest first, each
  // kept only where it can be changed with those before it (patterns on
  // the same days need one running on all of them: serviceGroups).
  const onDate = useMemo(() => {
    const keep: DayType[] = [];
    for (const ty of [...types].filter((x) => x.days.includes(date)).sort((a, b) => b.trips - a.trips))
      if (serviceGroups([...keep, ty]).every(editableGroup)) keep.push(ty);
    return new Set(keep.map((ty) => ty.key));
  }, [types, date]);
  const chosen = useMemo(() => picked ?? onDate, [picked, onDate]);
  const toggle = (key: string) => {
    const next = new Set(chosen);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    setPicked(next);
  };
  const chosenGroups = useMemo(
    () => serviceGroups(types.filter((ty) => chosen.has(ty.key))),
    [types, chosen]
  );
  // A pattern by its days, and its dates where another has the same days:
  // two "Mon to Fri" told apart.
  const nameOf = (key: string) => {
    const ty = types.find((x) => x.key === key);
    if (!ty) return key;
    const name = dayTypeName(ty, i18n.language, t);
    const alike = types.filter((x) => dayTypeName(x, i18n.language, t) === name).length > 1;
    return alike && ty.days.length
      ? `${name}, ${dateSpan(ty.days[0], ty.days[ty.days.length - 1], i18n.language, t("explorer_date_to"))}`
      : name;
  };
  // Headways and span need, of patterns on the same days, one running on all
  // of them: said under the list, before Preview, not after.
  const unchangeable = (what === "headway" || what === "span") && chosenGroups.some((g) => !editableGroup(g));

  const close = () => dispatch(setServiceDialog(null));
  const preview = () => {
    if (!shown || !route) return;
    const target: ServiceTarget = {
      route_idx,
      direction: { key: shown.direction.key, name: directionLabel(shown.direction.name, t) },
      patterns,
      groups: chosenGroups,
      group_names: chosenGroups.map((g) => g.types.map(nameOf).join(", ")),
      date,
    };
    const period = settings.periods.find((p) => p.key === periodKey);
    dispatch(
      setEditDraft(
        what === "headway"
          ? { kind: "line-headway", periods: changed, ...target }
          : what === "span"
            ? { kind: "line-span", span: { first_s, last_s }, ...target }
            : what === "runtime"
              ? {
                  kind: "line-runtime",
                  hops: typedHops,
                  period: period ? { key: period.key, start_s: period.start_s, end_s: period.end_s } : null,
                  ...target,
                }
              : {
                  kind: "line-speed",
                  percent: percent ?? 0,
                  period: period ? { key: period.key, start_s: period.start_s, end_s: period.end_s } : null,
                  ...target,
                }
      )
    );
    close();
  };

  const ready =
    what === "headway"
      ? changed.length > 0 && !invalid
      : what === "span"
        ? (first_s !== null || last_s !== null) && !spanBad && !spanOrder
        : what === "runtime"
          ? typedHops.length > 0 && !minutesBad
          : percent !== null;
  const ops = shown?.operations;

  return (
    <AppDialog
      open
      onClose={close}
      icon={ICON_NAME.CLOCK}
      title={t("explorer_service_title")}
      maxWidth={560}
      // One size whatever the tab or step shows: its body scrolls inside.
      paperSx={{ height: "min(640px, 85vh)" }}
      footer={
        <AppDialogFooter
          extra={
            step === 2 ? (
              <Button
                variant="text"
                color="inherit"
                onClick={() => setStep(1)}
                sx={{ color: "text.secondary" }}>
                <Typography variant="body2" fontWeight="bold" color="inherit">
                  {t("back")}
                </Typography>
              </Button>
            ) : undefined
          }
          cancelLabel={t("cancel")}
          onCancel={close}
          primaryLabel={step === 1 ? t("next") : t("explorer_preview")}
          primaryDisabled={step === 1 ? !ready || !shown : !chosenGroups.length || unchangeable}
          onPrimary={step === 1 ? () => setStep(2) : preview}
        />
      }>
      {step === 1 ? (
        <Stack spacing={1.5}>
          {/* As the network assumptions' switch, with room above and below;
              the dialog's width, as it has four options. */}
          <Box sx={{ py: 1 }}>
            <SegmentedSwitch<What>
              fullWidth
              label={t("explorer_service_what")}
              value={what}
              onChange={setWhat}
              options={[
                { value: "headway", label: t("explorer_service_tab_headway"), icon: ICON_NAME.CLOCK },
                { value: "runtime", label: t("explorer_service_tab_runtime"), icon: ICON_NAME.ROUTE },
                { value: "span", label: t("explorer_service_tab_span"), icon: ICON_NAME.CALENDAR },
                { value: "speed", label: t("explorer_service_tab_speed"), icon: ICON_NAME.BUS },
              ]}
            />
          </Box>
          {route && (
            // GOAT's own selector, as the Stops tab's: each direction with the
            // line's badge (its variants are not edited apart).
            <Selector
              label={t("explorer_direction")}
              items={directionChoices}
              selectedItems={directionChoices.find((it) => it.value === `${shown?.direction.key}:`)}
              setSelectedItems={(item) => {
                if (!item || Array.isArray(item)) return;
                setDirKey(Number(String(item.value).split(":")[0]));
                setPicked(null);
              }}
            />
          )}
          {what === "span" && (
            <SpanFields
              rows={[
                {
                  key: "first",
                  label: t("explorer_first_departure"),
                  now: ops?.first_dep_s ?? null,
                  text: firstText,
                  set: setFirstText,
                  bad: !!firstText.trim() && first_s === null,
                },
                {
                  key: "last",
                  label: t("explorer_last_departure"),
                  now: ops?.last_dep_s ?? null,
                  text: lastText,
                  set: setLastText,
                  bad: !!lastText.trim() && last_s === null,
                },
              ]}
              // Said only when a time typed is wrong.
              problem={
                spanBad
                  ? t("explorer_service_time_hint")
                  : spanOrder
                    ? t("explorer_check_goat_span_order")
                    : null
              }
            />
          )}
          {what === "speed" && (
            <Stack spacing={1.5}>
              <Stack direction="row" alignItems="center" spacing={2}>
                <Typography variant="body2" fontWeight={600} sx={{ flex: 1 }}>
                  {t("explorer_speed_change")}
                </Typography>
                <TextField
                  size="small"
                  value={percentText}
                  placeholder="+10"
                  error={percentBad}
                  onChange={(e) => setPercentText(e.target.value)}
                  inputProps={{
                    "aria-label": t("explorer_speed_change"),
                    inputMode: "numeric",
                    style: { textAlign: "right", fontVariantNumeric: "tabular-nums" },
                  }}
                  InputProps={{
                    endAdornment: (
                      <Typography variant="caption" color="text.secondary" sx={{ pl: 0.5 }}>
                        %
                      </Typography>
                    ),
                  }}
                  sx={{ width: 96 }}
                />
              </Stack>
              <Selector
                label={t("explorer_speed_period")}
                items={periodItems}
                // The option as listed, its times too.
                selectedItems={periodItems.find((it) => it.value === periodKey) ?? periodItems[0]}
                setSelectedItems={(item) => {
                  if (!item || Array.isArray(item)) return;
                  setPeriodKey(String(item.value));
                }}
              />
              {/* Said only when the percentage typed is out of range. */}
              {percentBad && (
                <Typography variant="caption" color="error">
                  {t("explorer_check_goat_speed_out_of_range", { min: SPEED_MIN, max: SPEED_MAX })}
                </Typography>
              )}
            </Stack>
          )}
          {what === "runtime" && (
            <Stack spacing={1.5}>
              <Selector
                label={t("explorer_speed_period")}
                items={periodItems}
                selectedItems={periodItems.find((it) => it.value === periodKey) ?? periodItems[0]}
                setSelectedItems={(item) => {
                  if (!item || Array.isArray(item)) return;
                  setPeriodKey(String(item.value));
                }}
              />
              {/* The direction's stops as the Stops tab draws them; each
                  stretch with its distance, and its minutes now and new in
                  the headways' columns, right aligned. */}
              <Box>
                {/* Titled as the headways' columns are: the stops at the
                    left, Now and New over their figures. */}
                <Stack direction="row" spacing={2} alignItems="center">
                  {[t("explorer_new_line_stops"), t("explorer_service_now"), t("explorer_service_new")].map(
                    (h, i) => (
                      <Typography
                        key={h}
                        variant="caption"
                        color="text.secondary"
                        sx={{
                          // None below: the first stop's row is tall, its
                          // name centred in it, room enough.
                          pt: 1,
                          ...(i
                            ? { textAlign: "right", width: i === 2 ? HOP_NEW_W : HOP_NOW_W, flexShrink: 0 }
                            : { flex: 1, minWidth: 0 }),
                        }}>
                        {h}
                      </Typography>
                    )
                  )}
                </Stack>
                {lineStops.map((s, i) => {
                  const last = i === lineStops.length - 1;
                  const key = gaps[i]?.key;
                  return (
                    <Fragment key={`${s.stop_idx}:${i}`}>
                      <StopLine
                        color={lineColor}
                        name={s.name}
                        end={i === 0 || last}
                        rail={<Rail color={lineColor} top={i > 0} bottom={!last} />}
                      />
                      {key && (
                        <HopLine color={lineColor}>
                          <Stack direction="row" alignItems="center" spacing={2} sx={{ py: 0.5 }}>
                            <Box sx={{ flex: 1, minWidth: 0, display: "flex" }}>
                              <HopDistance metres={s.next_m} />
                            </Box>
                            <Typography
                              variant="body2"
                              color={s.next_min === null ? "text.secondary" : "text.primary"}
                              sx={{
                                width: HOP_NOW_W,
                                flexShrink: 0,
                                textAlign: "right",
                                fontVariantNumeric: "tabular-nums",
                              }}>
                              {s.next_min === null ? "–" : `${s.next_min}′`}
                            </Typography>
                            <TextField
                              size="small"
                              value={gapText[key] ?? ""}
                              placeholder="–"
                              // The stretch clicked on the map: typed in first.
                              autoFocus={!!hop && key === `${hop.a}-${hop.b}`}
                              error={gapBad(key)}
                              onChange={(e) => setGapText((g) => ({ ...g, [key]: e.target.value }))}
                              inputProps={{
                                "aria-label": t("explorer_hop_time_minutes", {
                                  from: s.name,
                                  to: lineStops[i + 1].name,
                                  interpolation: { escapeValue: false },
                                }),
                                inputMode: "numeric",
                                style: { textAlign: "right", fontVariantNumeric: "tabular-nums" },
                              }}
                              InputProps={{
                                endAdornment: (
                                  <Typography variant="caption" color="text.secondary" sx={{ pl: 0.5 }}>
                                    {t("explorer_minutes_short")}
                                  </Typography>
                                ),
                              }}
                              sx={{ width: HOP_NEW_W, flexShrink: 0 }}
                            />
                          </Stack>
                        </HopLine>
                      )}
                    </Fragment>
                  );
                })}
              </Box>
              {/* Said only when minutes typed are out of range. */}
              {minutesBad && (
                <Typography variant="caption" color="error">
                  {t("explorer_check_goat_hop_out_of_range", { min: HOP_MIN, max: HOP_MAX })}
                </Typography>
              )}
            </Stack>
          )}
          {what === "headway" && (
            <Box
              sx={{
                display: "grid",
                gridTemplateColumns: "minmax(0, 1fr) auto auto",
                columnGap: 2,
                alignItems: "center",
              }}>
              {[t("explorer_col_time_period"), t("explorer_service_now"), t("explorer_service_new")].map(
                (h, i) => (
                  // Titled as the dialog's fields are (FormLabelHelper).
                  <Typography
                    key={h}
                    variant="caption"
                    color="text.secondary"
                    sx={{ py: 1, textAlign: i ? "right" : "left" }}>
                    {h}
                  </Typography>
                )
              )}
              {settings.periods.map((p) => {
                const h = shown?.headways.get(p.key);
                const now =
                  !h || h.departures === 0
                    ? "–"
                    : h.minutes === null
                      ? t("explorer_one_trip")
                      : `${h.minutes}′`;
                const text = typed[p.key] ?? "";
                const bad = !!text.trim() && minutesOf(text) === null;
                const rule = { borderTop: 1, borderColor: "divider", py: 0.75, alignSelf: "stretch" };
                return (
                  <Box key={p.key} sx={{ display: "contents" }}>
                    <Box sx={rule}>
                      <Typography variant="body2" fontWeight={600} noWrap>
                        {periodName(p.key, settings.periods, t)}
                      </Typography>
                      <Typography variant="caption" color="text.secondary" display="block" noWrap>
                        {`${clock(p.start_s)}–${clock(p.end_s)}`}
                      </Typography>
                    </Box>
                    <Box sx={{ ...rule, display: "flex", alignItems: "center", justifyContent: "flex-end" }}>
                      <Typography
                        variant="body2"
                        color={now === "–" ? "text.secondary" : "text.primary"}
                        sx={{ fontVariantNumeric: "tabular-nums" }}>
                        {now}
                      </Typography>
                    </Box>
                    <Box sx={{ ...rule, display: "flex", alignItems: "center", justifyContent: "flex-end" }}>
                      <TextField
                        size="small"
                        value={text}
                        placeholder="–"
                        error={bad}
                        onChange={(e) => setTyped((s) => ({ ...s, [p.key]: e.target.value }))}
                        inputProps={{
                          "aria-label": periodName(p.key, settings.periods, t),
                          inputMode: "numeric",
                          style: { textAlign: "right", fontVariantNumeric: "tabular-nums" },
                        }}
                        InputProps={{
                          endAdornment: (
                            <Typography variant="caption" color="text.secondary" sx={{ pl: 0.5 }}>
                              {t("explorer_minutes_short")}
                            </Typography>
                          ),
                        }}
                        sx={{ width: 96 }}
                      />
                    </Box>
                  </Box>
                );
              })}
            </Box>
          )}
          {/* Said only when a headway typed is out of range. */}
          {what === "headway" && invalid && (
            <Typography variant="caption" color="error">
              {t("explorer_check_goat_headway_out_of_range", { min: HEADWAY_MIN, max: HEADWAY_MAX })}
            </Typography>
          )}
        </Stack>
      ) : !serviceTypes || !services ? (
        <Typography variant="body2" color="text.secondary">
          {t("explorer_calculating")}
        </Typography>
      ) : (
        // As the Scheduler lists them: a heading, then each pattern as its
        // row (swatch, name, days, dates, its trips a day here), picked and
        // let go with a click.
        <>
          <DialogTipAnchor tip="explorer-service-patterns" />
          {/* The header's own 40 px row, less the room it keeps above its
              title: the dialog's padding is room enough at the top. */}
          <Box sx={{ mt: -1.25 }}>
            <SectionHeader
              px={0}
              icon={ICON_NAME.CLOCK}
              // As the Scheduler titles its patterns.
              label={t("explorer_scheduler_patterns_heading")}
            />
          </Box>
          {!types.length && (
            <Typography variant="body2" color="text.secondary">
              {t("explorer_service_patterns_none")}
            </Typography>
          )}
          <Stack divider={<Divider flexItem />}>
            {types.map((ty, i) => {
              const on = chosen.has(ty.key);
              return (
                <ButtonBase
                  key={ty.key}
                  onClick={() => toggle(ty.key)}
                  role="checkbox"
                  // Not a <button>: its pattern's date list holds a link.
                  component="div"
                  aria-checked={on}
                  sx={{ ...pickRowSx(on), my: 0.5 }}>
                  <Checkbox
                    size="small"
                    checked={on}
                    tabIndex={-1}
                    disableRipple
                    // The row is the checkbox (role, state): this one only
                    // draws it.
                    inputProps={{ "aria-hidden": true }}
                    // Centred on the pattern's name, the row's first line.
                    sx={{ ...CHECKBOX_SX, mt: 1.5 }}
                  />
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    <PatternRow type={ty} color={colors[i]} of="line" period={{ days: runningDays }} framed />
                  </Box>
                </ButtonBase>
              );
            })}
          </Stack>
          {unchangeable && (
            <Typography variant="caption" color="error" display="block" sx={{ mt: 1 }}>
              {t("explorer_service_patterns_overlap")}
            </Typography>
          )}
        </>
      )}
    </AppDialog>
  );
}

/** The span's two rows, as the headways' table has its periods: what it is
 * now, and a field for the new time. */
/** A span's times, as the dialog's tables: each row's now, and a field for
 * the new (the trip's departure too, TripDialogs). */
export function SpanFields({
  rows,
  problem,
}: {
  rows: {
    key: string;
    label: string;
    now: number | null;
    text: string;
    set: (text: string) => void;
    bad: boolean;
  }[];
  problem: string | null;
}) {
  const { t } = useTranslation("common");
  const rule = { borderTop: 1, borderColor: "divider", py: 0.75, alignSelf: "stretch" };
  return (
    <>
      <Box
        sx={{
          display: "grid",
          gridTemplateColumns: "minmax(0, 1fr) auto auto",
          columnGap: 2,
          alignItems: "center",
        }}>
        {["", t("explorer_service_now"), t("explorer_service_new")].map((h, i) => (
          // Titled as the dialog's fields are (FormLabelHelper).
          <Typography
            key={i}
            variant="caption"
            color="text.secondary"
            sx={{ py: 1, textAlign: i ? "right" : "left" }}>
            {h}
          </Typography>
        ))}
        {rows.map((r) => (
          <Box key={r.key} sx={{ display: "contents" }}>
            <Box sx={{ ...rule, display: "flex", alignItems: "center" }}>
              <Typography variant="body2" fontWeight={600} noWrap>
                {r.label}
              </Typography>
            </Box>
            <Box sx={{ ...rule, display: "flex", alignItems: "center", justifyContent: "flex-end" }}>
              <Typography
                variant="body2"
                color={r.now === null ? "text.secondary" : "text.primary"}
                sx={{ fontVariantNumeric: "tabular-nums" }}>
                {r.now === null ? "–" : clock(r.now)}
              </Typography>
            </Box>
            <Box sx={{ ...rule, display: "flex", alignItems: "center", justifyContent: "flex-end" }}>
              <TextField
                size="small"
                value={r.text}
                placeholder="–"
                error={r.bad}
                onChange={(e) => r.set(e.target.value)}
                inputProps={{
                  "aria-label": r.label,
                  style: { textAlign: "right", fontVariantNumeric: "tabular-nums" },
                }}
                sx={{ width: 96 }}
              />
            </Box>
          </Box>
        ))}
      </Box>
      {problem && (
        <Typography variant="caption" color="error">
          {problem}
        </Typography>
      )}
    </>
  );
}
