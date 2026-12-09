/**
 * A trip's edits, each in its dialog, opened from the trip's actions (its
 * bar, its menu):
 *
 * - Service (decided 9 Dec 2026): the line's service dialog for the one
 *   trip, in its tabs that apply to a trip: its running time (each stretch
 *   in the minutes typed, the stops after it moved by as much, their dwell
 *   kept: 5.1), its departure from the first stop (the whole trip moved:
 *   4.4) and its speed (5.2, from its first departure). Delete trip, in red
 *   at the left of the footer, goes to the Apply bar's delete card. A stop
 *   with no time stays untimed.
 * - Duplicate (4.3): a copy of the trip leaving at the time typed, its
 *   running times as the trip's.
 *
 * Preview hands the edit to the Apply bar, where every edit ends.
 */
import { Box, Button, Stack, TextField, Typography } from "@mui/material";
import { Fragment, type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import { HOP_MAX, HOP_MIN } from "@/lib/explorer/edit/ops/hopTime";
import { SPEED_MAX, SPEED_MIN, scaleTime } from "@/lib/explorer/edit/ops/speed";
import type { StopTimeInput } from "@/lib/explorer/edit/ops/trips";
import { clock, timeOf } from "@/lib/explorer/format";
import { modeOf, routeColor } from "@/lib/explorer/modes";
import { setEditDialog, setEditDraft } from "@/lib/store/explorer/slice";

import { type TripCall, useTripCalls, useTripRoute } from "@/hooks/explorer/useExplorerData";
import { useAppDispatch, useAppSelector } from "@/hooks/store/ContextHooks";

import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";
import { useExplorer } from "@/components/explorer/ExplorerContext";
import { Rail } from "@/components/explorer/LineDiagram";
import { HopLine } from "@/components/explorer/RouteStops";
import { SegmentedSwitch } from "@/components/explorer/SegmentedSwitch";
import { StopLine } from "@/components/explorer/edit/LineRows";
import { HOP_NEW_W, HOP_NOW_W, SpanFields, percentOf } from "@/components/explorer/edit/ServiceDialog";

/** A time as the fields show it: with its seconds only where it has some. */
function timeText(s: number | null): string {
  if (s === null) return "";
  return s % 60 ? `${clock(s)}:${String(s % 60).padStart(2, "0")}` : clock(s);
}

/** A field of minutes or a time: narrow, its figures right-aligned. */
export const TIME_FIELD = {
  width: 96,
  "& .MuiInputBase-input": { textAlign: "right", fontVariantNumeric: "tabular-nums" },
};

export function TripDialogs() {
  const dialog = useAppSelector((s) => s.explorer.edit.dialog);
  if (dialog?.kind === "trip-service") return <TripServiceDialog trip_idx={dialog.trip_idx} />;
  if (dialog?.kind === "trip-duplicate")
    return <DuplicateDialog trip_idx={dialog.trip_idx} dep_s={dialog.dep_s} />;
  return null;
}

/** A trip dialog's frame: Cancel, and Preview once something is set. */
function TripDialog({
  title,
  icon,
  ready,
  onPreview,
  extra,
  wide = false,
  children,
}: {
  title: string;
  icon: ICON_NAME;
  ready: boolean;
  onPreview: () => void;
  extra?: ReactNode;
  wide?: boolean;
  children: ReactNode;
}) {
  const { t } = useTranslation("common");
  const dispatch = useAppDispatch();
  const close = () => dispatch(setEditDialog(null));
  return (
    <AppDialog
      open
      onClose={close}
      icon={icon}
      title={title}
      maxWidth={wide ? 560 : 440}
      footer={
        <AppDialogFooter
          extra={extra}
          cancelLabel={t("cancel")}
          onCancel={close}
          primaryLabel={t("explorer_preview")}
          primaryDisabled={!ready}
          onPrimary={() => {
            onPreview();
            close();
          }}
        />
      }>
      {children}
    </AppDialog>
  );
}

function DuplicateDialog({ trip_idx, dep_s }: { trip_idx: number; dep_s: number }) {
  const { t } = useTranslation("common");
  const dispatch = useAppDispatch();
  const draft = useAppSelector((s) => s.explorer.edit.draft);
  const before = draft?.kind === "trip-duplicate" && draft.trip_idx === trip_idx ? draft : null;
  const [text, setText] = useState(before ? timeText(before.dep_s) : "");
  const at = timeOf(text);
  const bad = !!text.trim() && at === null;
  return (
    <TripDialog
      title={t("explorer_trip_duplicate_title")}
      icon={ICON_NAME.COPY}
      ready={at !== null && at !== dep_s}
      onPreview={() =>
        at !== null && dispatch(setEditDraft({ kind: "trip-duplicate", trip_idx, dep_s: at }))
      }>
      <Stack direction="row" alignItems="center" spacing={2}>
        <Typography variant="body2" fontWeight={600} sx={{ flex: 1 }}>
          {t("explorer_trip_duplicate_at")}
        </Typography>
        <TextField
          size="small"
          autoFocus
          value={text}
          placeholder={clock(dep_s)}
          error={bad}
          onChange={(e) => setText(e.target.value)}
          inputProps={{ "aria-label": t("explorer_trip_duplicate_at") }}
          sx={TIME_FIELD}
        />
      </Stack>
      {/* A time that is none, said under it. */}
      {bad && (
        <Typography variant="caption" color="error" display="block" sx={{ mt: 1.5 }}>
          {t("explorer_service_time_hint")}
        </Typography>
      )}
    </TripDialog>
  );
}

type TripWhat = "runtime" | "span" | "speed";

/** The line's service dialog for one trip (`TripWhat`'s tabs), drawn as it
 * is: the same switch, the stops and their minutes as its running times,
 * the departure as its span, the percentage as its speed. */
function TripServiceDialog({ trip_idx }: { trip_idx: number }) {
  const { t } = useTranslation("common");
  const dispatch = useAppDispatch();
  const { db } = useExplorer();
  const calls = useTripCalls(db, trip_idx).data;
  const route = useTripRoute(db, trip_idx).data;
  const color = route ? routeColor(route.color, modeOf(route.route_type)) : "";
  const [what, setWhat] = useState<TripWhat>("runtime");
  const close = () => dispatch(setEditDialog(null));

  // Running time: minutes typed per stretch, by its stops' sequence ("a-b").
  const [hopText, setHopText] = useState<Record<string, string>>({});
  const hopBad = (key: string) => {
    const v = (hopText[key] ?? "").trim();
    return !!v && !(/^\d+$/.test(v) && Number(v) >= HOP_MIN && Number(v) <= HOP_MAX);
  };
  // Departure: from the first stop.
  const [depText, setDepText] = useState("");
  // Speed: the percentage.
  const [percentText, setPercentText] = useState("");

  const at = (c: TripCall, end: "leave" | "reach") =>
    end === "leave" ? (c.departure_s ?? c.arrival_s) : (c.arrival_s ?? c.departure_s);
  const all = calls ?? [];
  const first = all[0] ? at(all[0], "leave") : null;
  const hopKey = (a: TripCall, b: TripCall) => `${a.stop_sequence}-${b.stop_sequence}`;
  // Each stretch's minutes now, where both its ends have a time.
  const nowOf = (i: number) => {
    const [a, b] = [all[i], all[i + 1]];
    const leave = a && at(a, "leave");
    const reach = b && at(b, "reach");
    return leave == null || reach == null ? null : Math.round((reach - leave) / 60);
  };

  // The trip's times once changed: what is typed, the rest as it is.
  const changed = (): StopTimeInput[] => {
    if (what === "runtime") {
      // A stretch typed moves the stops after it by as much; each keeps
      // its dwell. One end untimed: the stretch is not typed in.
      let by = 0;
      const out: StopTimeInput[] = [];
      all.forEach((c, i) => {
        const prev = all[i - 1];
        const v = prev ? (hopText[hopKey(prev, c)] ?? "").trim() : "";
        const now = i > 0 ? nowOf(i - 1) : null;
        if (prev && v && now !== null && /^\d+$/.test(v)) {
          const leave = at(prev, "leave") as number;
          const reach = at(c, "reach") as number;
          // Its end reached the minutes typed after its start left.
          by += leave + Number(v) * 60 - reach;
        }
        if (!by) return;
        out.push({
          stop_sequence: c.stop_sequence,
          arrival_s: c.arrival_s === null ? null : c.arrival_s + by,
          departure_s: c.departure_s === null ? null : c.departure_s + by,
        });
      });
      return out;
    }
    if (what === "speed") {
      const p = percentOf(percentText);
      if (p === null || first === null) return [];
      const factor = 100 / (100 + p);
      return all
        .map((c) => ({
          stop_sequence: c.stop_sequence,
          arrival_s: c.arrival_s === null ? null : scaleTime(c.arrival_s, first, factor),
          departure_s: c.departure_s === null ? null : scaleTime(c.departure_s, first, factor),
        }))
        .filter((x, i) => x.arrival_s !== all[i].arrival_s || x.departure_s !== all[i].departure_s);
    }
    return [];
  };

  const dep = timeOf(depText);
  const depBad = !!depText.trim() && dep === null;
  const percent = percentOf(percentText);
  const percentBad = !!percentText.trim() && percent === null;
  const hopsBad = all.some((c, i) => i > 0 && hopBad(hopKey(all[i - 1], c)));
  const ready =
    what === "span"
      ? dep !== null && first !== null && dep !== first
      : what === "speed"
        ? percent !== null
        : !hopsBad && changed().length > 0;

  const preview = () => {
    if (what === "span" && dep !== null && first !== null)
      dispatch(setEditDraft({ kind: "trip-shift", trip_idxs: [trip_idx], by_s: dep - first }));
    else dispatch(setEditDraft({ kind: "trip-times", trip_idx, times: changed() }));
    close();
  };

  return (
    <AppDialog
      open
      onClose={close}
      icon={ICON_NAME.CLOCK}
      title={t("explorer_service_title")}
      maxWidth={560}
      // One size whatever the tab shows, as the line's: its body scrolls.
      paperSx={{ height: "min(640px, 85vh)" }}
      footer={
        <AppDialogFooter
          extra={
            <Button
              color="error"
              onClick={() => {
                dispatch(setEditDraft({ kind: "trip-delete", trip_idxs: [trip_idx] }));
                close();
              }}>
              <Typography variant="body2" fontWeight="bold" color="inherit">
                {t("explorer_delete_trip", { count: 1 })}
              </Typography>
            </Button>
          }
          cancelLabel={t("cancel")}
          onCancel={close}
          primaryLabel={t("explorer_preview")}
          primaryDisabled={!ready}
          onPrimary={preview}
        />
      }>
      <Stack spacing={1.5}>
        <Box sx={{ py: 1 }}>
          <SegmentedSwitch<TripWhat>
            fullWidth
            label={t("explorer_service_what")}
            value={what}
            onChange={setWhat}
            options={[
              { value: "runtime", label: t("explorer_service_tab_runtime"), icon: ICON_NAME.ROUTE },
              { value: "span", label: t("explorer_service_tab_span"), icon: ICON_NAME.CALENDAR },
              { value: "speed", label: t("explorer_service_tab_speed"), icon: ICON_NAME.BUS },
            ]}
          />
        </Box>
        {!calls ? (
          <Typography variant="body2" color="text.secondary">
            {t("explorer_calculating")}
          </Typography>
        ) : what === "span" ? (
          <SpanFields
            rows={[
              {
                key: "departure",
                label: t("explorer_trip_duplicate_at"),
                now: first,
                text: depText,
                set: setDepText,
                bad: depBad,
              },
            ]}
            problem={depBad ? t("explorer_service_time_hint") : null}
          />
        ) : what === "speed" ? (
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
            {percentBad && (
              <Typography variant="caption" color="error">
                {t("explorer_check_goat_speed_out_of_range", { min: SPEED_MIN, max: SPEED_MAX })}
              </Typography>
            )}
          </Stack>
        ) : (
          <Stack spacing={1.5}>
            {/* The trip's stops as the line's running times draw them: each
                stretch's minutes now and new, right aligned. */}
            <Box>
              <Stack direction="row" spacing={2} alignItems="center">
                {[t("explorer_new_line_stops"), t("explorer_service_now"), t("explorer_service_new")].map(
                  (h, i) => (
                    <Typography
                      key={h}
                      variant="caption"
                      color="text.secondary"
                      sx={{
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
              {all.map((c, i) => {
                const last = i === all.length - 1;
                const next = all[i + 1];
                const now = last ? null : nowOf(i);
                const key = next ? hopKey(c, next) : "";
                return (
                  <Fragment key={c.stop_sequence}>
                    <StopLine
                      color={color}
                      name={c.name}
                      end={i === 0 || last}
                      rail={<Rail color={color} top={i > 0} bottom={!last} />}
                    />
                    {next && (
                      <HopLine color={color}>
                        <Stack direction="row" alignItems="center" spacing={2} sx={{ py: 0.5 }}>
                          <Box sx={{ flex: 1 }} />
                          <Typography
                            variant="body2"
                            color={now === null ? "text.secondary" : "text.primary"}
                            sx={{
                              width: HOP_NOW_W,
                              flexShrink: 0,
                              textAlign: "right",
                              fontVariantNumeric: "tabular-nums",
                            }}>
                            {now === null ? "–" : `${now}′`}
                          </Typography>
                          {/* A stretch with an end untimed has no minutes
                              to set: none made up. */}
                          {now === null ? (
                            <Box sx={{ width: HOP_NEW_W, flexShrink: 0 }} />
                          ) : (
                            <TextField
                              size="small"
                              value={hopText[key] ?? ""}
                              placeholder="–"
                              error={hopBad(key)}
                              onChange={(e) => setHopText((h) => ({ ...h, [key]: e.target.value }))}
                              inputProps={{
                                "aria-label": t("explorer_hop_time_minutes", {
                                  from: c.name,
                                  to: next.name,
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
                          )}
                        </Stack>
                      </HopLine>
                    )}
                  </Fragment>
                );
              })}
            </Box>
            {hopsBad && (
              <Typography variant="caption" color="error">
                {t("explorer_check_goat_hop_out_of_range", { min: HOP_MIN, max: HOP_MAX })}
              </Typography>
            )}
          </Stack>
        )}
      </Stack>
    </AppDialog>
  );
}
