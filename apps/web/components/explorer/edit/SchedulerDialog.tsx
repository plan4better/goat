/**
 * The Scheduler (decided 8 Dec 2026): when a new line runs, in two steps as
 * the service dialog's.
 *
 * 1. Service patterns: the network's services, most used first, each drawn
 *    as the service dialog draws its patterns (PatternRow: its days, its
 *    week), picked and let go with a click; the first few shown, the rest
 *    folded, as the Schedule tab folds them (those picked always shown). (A
 *    pattern of the line's own, by days of the week and a date range, is for
 *    later: newLine takes one, this dialog does not offer it yet.)
 * 2. For each pattern picked, switched between at the top, drawn as step 1
 *    draws it picked (each said not set until it is): its first and last
 *    departure, and its headway in each time period, the service dialog's
 *    headways table. A field left empty takes its default, shown as its
 *    placeholder, as the settings' fields do. Done once every pattern is
 *    set.
 *
 * Sized and laid out as the service dialog; Done gives the line its
 * schedule, which the new line's panel sums up.
 */
import {
  Box,
  Button,
  ButtonBase,
  Checkbox,
  Divider,
  Link,
  Menu,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import type { LineSchedule } from "@/lib/explorer/edit/drafts";
import { HEADWAY_MAX, HEADWAY_MIN } from "@/lib/explorer/edit/ops/headway";
import { SCHEDULE_DEFAULTS, headwayProblem, scheduleProblem } from "@/lib/explorer/edit/ops/newLine";
import { clock } from "@/lib/explorer/format";
import { patternColors } from "@/lib/explorer/patternColors";
import { periodName } from "@/lib/explorer/settings";

import { useServiceDayTypes } from "@/hooks/explorer/useExplorerData";

import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";
import FormLabelHelper from "@/components/common/FormLabelHelper";
import { useExplorer } from "@/components/explorer/ExplorerContext";
import {
  PATTERNS_SHOWN,
  PatternLine,
  PatternRow,
  dayTypeName,
  pickRowSx,
} from "@/components/explorer/RouteCalendar";
import { CHECKBOX_SX, SectionHeader } from "@/components/explorer/SectionHeader";
import { DialogTipAnchor } from "@/components/explorer/edit/LineRows";

type Existing = LineSchedule & { service: { service_idx: number } };

/** How many more patterns each "show more" brings. */
const PATTERNS_PAGE = 20;

const empty = (service_idx: number): Existing => ({
  service: { service_idx },
  first: "",
  last: "",
  headways: {},
});

export function SchedulerDialog({
  value,
  onSave,
  onClose,
}: {
  value: LineSchedule[];
  onSave: (schedule: LineSchedule[]) => void;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation("common");
  const { db, settings, window } = useExplorer();
  // Most used first: the days most lines run, at the top. Each as a day
  // type, as the service dialog's patterns are drawn.
  const data = useServiceDayTypes(db, window).data;
  const types = useMemo(() => data ?? [], [data]);
  const colors = useMemo(() => patternColors(types), [types]);
  const services = useMemo(() => types.map((ty) => ({ service_idx: Number(ty.key), type: ty })), [types]);
  // The days any of them runs: what a row need not say again.
  const running = useMemo(() => new Set(types.flatMap((ty) => ty.days)).size, [types]);
  // How many are shown: the first few, then a page more at a time. A
  // network has hundreds; drawn all at once, the list stalls the page.
  const [shown, setShown] = useState(PATTERNS_SHOWN);

  // Each pattern picked, with what is set for it: kept when it is let go
  // and picked again.
  const [entries, setEntries] = useState<Map<number, Existing>>(
    () =>
      new Map(
        value.filter((e): e is Existing => "service_idx" in e.service).map((e) => [e.service.service_idx, e])
      )
  );
  const [picked, setPicked] = useState<number[]>(() => [...entries.keys()]);
  const [step, setStep] = useState<1 | 2>(picked.length ? 2 : 1);
  const [at, setAt] = useState<number | null>(picked[0] ?? null);

  // Folded away: past those shown, but for those picked (always shown).
  const hidden = services.filter((x, i) => i >= shown && !picked.includes(x.service_idx)).length;
  const toggle = (service_idx: number) => {
    setPicked((list) =>
      list.includes(service_idx) ? list.filter((x) => x !== service_idx) : [...list, service_idx]
    );
    setEntries((m) => (m.has(service_idx) ? m : new Map(m).set(service_idx, empty(service_idx))));
  };
  // In the order the network uses them, as step 1 lists them.
  const chosen = useMemo(
    () =>
      services
        .filter((s) => picked.includes(s.service_idx))
        .map((s) => entries.get(s.service_idx) ?? empty(s.service_idx)),
    [services, picked, entries]
  );
  const current = chosen.find((e) => e.service.service_idx === at) ?? chosen[0];
  // Its name, for the screen reader as for the eye.
  const currentType = current && services.find((x) => x.service_idx === current.service.service_idx)?.type;
  const currentName = currentType ? dayTypeName(currentType, i18n.language, t) : "";
  const set = (next: Partial<Omit<LineSchedule, "service">>) => {
    if (current) setEntries((m) => new Map(m).set(current.service.service_idx, { ...current, ...next }));
  };

  // A pattern in one line: its swatch, name and week, as step 1 draws them.
  const lineOf = (service_idx: number) => {
    const i = services.findIndex((x) => x.service_idx === service_idx);
    return i < 0 ? null : <PatternLine type={services[i].type} color={colors[i]} />;
  };
  // The patterns picked, switched between from the one shown.
  const [menu, setMenu] = useState<HTMLElement | null>(null);

  // The pattern shown's problem, said under the field it is about.
  const problem = current ? scheduleProblem(current) : null;
  const timeBad = problem === "invalid_time" || problem === "last_before_first";
  const minutesBad = (key: string) => !!headwayProblem(current?.headways[key] ?? "");

  return (
    <AppDialog
      open
      onClose={onClose}
      icon={ICON_NAME.CALENDAR}
      title={t("explorer_scheduler")}
      // As the service dialog: one size, its body scrolling.
      maxWidth={560}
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
          onCancel={onClose}
          primaryLabel={step === 1 ? t("explorer_scheduler_next") : t("done")}
          primaryDisabled={step === 1 ? !chosen.length : chosen.some((e) => scheduleProblem(e))}
          onPrimary={
            step === 1
              ? () => {
                  setAt(chosen[0]?.service.service_idx ?? null);
                  setStep(2);
                }
              : () => {
                  onSave(chosen);
                  onClose();
                }
          }
        />
      }>
      {step === 1 ? (
        <>
          <DialogTipAnchor tip="explorer-scheduler" />
          {/* As the service dialog's patterns: a heading, then each service
              as a row, picked on a pale ground. The heading first in the
              body: the dialog's padding is the room above it. */}
          <Box sx={{ mt: -3 }}>
            <SectionHeader px={0} icon={ICON_NAME.CLOCK} label={t("explorer_scheduler_patterns_heading")} />
          </Box>
          {/* Still read from the snapshot: said, not an empty list. */}
          {!data && (
            <Typography variant="body2" color="text.secondary">
              {t("explorer_calculating")}
            </Typography>
          )}
          <Stack divider={<Divider flexItem />}>
            {services.map((s, i) => {
              const on = picked.includes(s.service_idx);
              // Folded past the first few, as the Schedule tab folds them;
              // one picked stays.
              if (i >= shown && !on) return null;
              return (
                <ButtonBase
                  key={s.service_idx}
                  onClick={() => toggle(s.service_idx)}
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
                    <PatternRow type={s.type} color={colors[i]} of="line" period={{ days: running }} framed />
                  </Box>
                </ButtonBase>
              );
            })}
            {services.length > PATTERNS_SHOWN && (
              <Stack direction="row" spacing={4} sx={{ my: 1 }}>
                {hidden > 0 && (
                  <Link
                    component="button"
                    variant="caption"
                    underline="hover"
                    onClick={() => setShown((n) => n + PATTERNS_PAGE)}>
                    {t("explorer_show_more", { count: hidden })}
                  </Link>
                )}
                {shown > PATTERNS_SHOWN && (
                  <Link
                    component="button"
                    variant="caption"
                    underline="hover"
                    onClick={() => setShown(PATTERNS_SHOWN)}>
                    {t("show_less")}
                  </Link>
                )}
              </Stack>
            )}
          </Stack>
        </>
      ) : (
        current && (
          <Stack spacing={1.5}>
            {/* The pattern set now, as step 1 shows it picked; with more
                than one picked, it opens the others. */}
            <Box>
              <FormLabelHelper label={t("explorer_scheduler_patterns")} color="text.secondary" />
              <ButtonBase
                onClick={(e) => chosen.length > 1 && setMenu(e.currentTarget)}
                aria-haspopup={chosen.length > 1 ? "menu" : undefined}
                // Which pattern is being set, not only what the field is.
                aria-label={`${t("explorer_scheduler_patterns")}: ${currentName}`}
                sx={{
                  ...pickRowSx(true),
                  alignItems: "center",
                  py: 2,
                  width: "100%",
                  cursor: chosen.length > 1 ? "pointer" : "default",
                }}>
                <Box sx={{ flex: 1, minWidth: 0 }}>{lineOf(current.service.service_idx)}</Box>
                {chosen.length > 1 && (
                  <Box sx={{ display: "flex", color: "text.secondary" }}>
                    <Icon iconName={ICON_NAME.CHEVRON_DOWN} style={{ fontSize: 12 }} htmlColor="inherit" />
                  </Box>
                )}
              </ButtonBase>
              <Menu
                anchorEl={menu}
                open={!!menu}
                onClose={() => setMenu(null)}
                slotProps={{ paper: { sx: { width: menu?.offsetWidth } } }}>
                {chosen.map((e) => {
                  const unset = !!scheduleProblem(e);
                  return (
                    <MenuItem
                      key={e.service.service_idx}
                      selected={e.service.service_idx === current.service.service_idx}
                      onClick={() => {
                        setAt(e.service.service_idx);
                        setMenu(null);
                      }}
                      sx={{ alignItems: "center", gap: 4, py: 2, px: 4 }}>
                      <Box sx={{ flex: 1, minWidth: 0 }}>{lineOf(e.service.service_idx)}</Box>
                      {unset && (
                        <Typography variant="caption" color="text.secondary" noWrap sx={{ flexShrink: 0 }}>
                          {t("explorer_scheduler_unset")}
                        </Typography>
                      )}
                    </MenuItem>
                  );
                })}
              </Menu>
            </Box>

            {/* Its span: its first and last departure. */}
            <Stack direction="row" spacing={3}>
              {(["first", "last"] as const).map((k) => (
                <Box key={k} sx={{ flex: 1 }}>
                  <FormLabelHelper label={t(`explorer_line_field_${k}`)} color="text.secondary" />
                  <TextField
                    size="small"
                    fullWidth
                    value={current[k]}
                    placeholder={SCHEDULE_DEFAULTS[k]}
                    error={timeBad && !!current[k].trim()}
                    onChange={(e) => set({ [k]: e.target.value })}
                    inputProps={{ "aria-label": t(`explorer_line_field_${k}`), inputMode: "numeric" }}
                  />
                </Box>
              ))}
            </Stack>
            {/* Said whenever it holds: a field left empty takes its default,
                and the one typed may not fit it. */}
            {timeBad && (
              <Typography variant="caption" color="error">
                {t(`explorer_field_${problem}`)}
              </Typography>
            )}

            {/* Its headways, as the service dialog's table: a period left
                empty takes its default. */}
            <Box
              sx={{
                display: "grid",
                gridTemplateColumns: "minmax(0, 1fr) auto",
                columnGap: 2,
                alignItems: "center",
              }}>
              {[t("explorer_col_time_period"), t("explorer_line_field_headway")].map((h, i) => (
                <Typography
                  key={h}
                  variant="caption"
                  color="text.secondary"
                  sx={{ py: 1, textAlign: i ? "right" : "left" }}>
                  {h}
                </Typography>
              ))}
              {settings.periods.map((p) => {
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
                      <TextField
                        size="small"
                        value={current.headways[p.key] ?? ""}
                        // Its default, taken when left empty.
                        placeholder={
                          SCHEDULE_DEFAULTS.headways[p.key as keyof typeof SCHEDULE_DEFAULTS.headways] ?? "–"
                        }
                        error={minutesBad(p.key)}
                        onChange={(e) => set({ headways: { ...current.headways, [p.key]: e.target.value } })}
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
            {(problem === "invalid_minutes" || problem === "headway_out_of_range") && (
              <Typography variant="caption" color="error">
                {t(`explorer_field_${problem}`, { min: HEADWAY_MIN, max: HEADWAY_MAX })}
              </Typography>
            )}
          </Stack>
        )
      )}
    </AppDialog>
  );
}
