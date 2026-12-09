"use client";

import { Box, ButtonBase, CircularProgress, Stack, Typography, useMediaQuery, useTheme } from "@mui/material";
import { visuallyHidden } from "@mui/utils";
import type { DynamicToolUIPart } from "ai";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { GOATLogoIconOnlyGreen } from "@p4b/ui/assets/svg/GOATLogoIconOnlyGreen";
import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { plainTranslate } from "@/lib/assistant/chips";
import {
  type StepNames,
  type StepRow,
  foldRepeatedWrites,
  recoveredSteps,
  stepFailed,
  stepLabel,
  stepNames,
  stepResult,
  stepRows,
  stepRunning,
} from "@/lib/assistant/stepLabels";

import { useUndoRows } from "@/components/assistant/messages/UndoAnswer";
import { focusRing, mutedText, shimmerSx } from "@/components/assistant/styles";

const JSON_CHARS = 4000;
const MONO = "ui-monospace, SFMono-Regular, Menlo, monospace";

const pretty = (value: unknown): string => {
  const text = JSON.stringify(value, null, 2) ?? "";
  return text.length > JSON_CHARS ? `${text.slice(0, JSON_CHARS)}…` : text;
};

/** The system asks for less motion: a running step shows a spinner instead of the shimmer. */
export const REDUCED_MOTION = "(prefers-reduced-motion: reduce)";

/** A small spinner for something under way, in the 14px slot of a status icon. */
export function StepSpinner({ status }: { status?: StepStatus }) {
  return (
    <Box
      aria-hidden
      data-status={status}
      sx={{ width: 14, height: 14, mt: "2px", flexShrink: 0, display: "flex", justifyContent: "center" }}>
      <CircularProgress size={10} thickness={5} sx={{ mt: "2px", color: mutedText }} />
    </Box>
  );
}

export const rowSx = {
  // A button does not inherit the page font by itself.
  fontFamily: "inherit",
  width: "100%",
  justifyContent: "flex-start",
  alignItems: "flex-start",
  gap: "9px",
  px: "4px",
  py: "4px",
  borderRadius: "6px",
  textAlign: "left",
  "&:hover": { bgcolor: "action.hover" },
} as const;

/**
 * A step's state: done, failed, running (GOAT's mark, or a spinner with
 * reduced motion), stopped (the answer ended before the step returned), or
 * adjusted (a failure the answer recovered from: quiet, not red), or
 * undone (a change the answer's Undo took back).
 */
type StepStatus = "done" | "running" | "spinning" | "failed" | "adjusted" | "stopped" | "undone";

/** A step's state in one 14px slot. */
function StatusIcon({ state }: { state: StepStatus }) {
  const theme = useTheme();
  if (state === "spinning") return <StepSpinner status={state} />;
  if (state === "running") {
    return (
      <Box data-status={state} sx={{ display: "flex", flexShrink: 0, mt: "2px" }}>
        <GOATLogoIconOnlyGreen style={{ width: 14, height: 14 }} />
      </Box>
    );
  }
  const failed = state === "failed";
  return (
    <Box
      data-status={state}
      sx={{
        width: 14,
        height: 14,
        mt: "2px",
        flexShrink: 0,
        borderRadius: "50%",
        border: 1,
        borderColor: failed ? "error.main" : mutedText,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }}>
      <Icon
        iconName={
          failed
            ? ICON_NAME.CLOSE
            : state === "stopped" || state === "adjusted"
              ? ICON_NAME.MINUS
              : state === "undone"
                ? ICON_NAME.UNDO
                : ICON_NAME.CHECK
        }
        style={{ fontSize: 7, color: failed ? theme.palette.error.main : mutedText(theme) }}
      />
    </Box>
  );
}

/**
 * The tools an answer used (spec §4.7, §10): one line per call with what it
 * found, its input and result on click. The list shows every row it is given;
 * `StepGroup` folds a group's rows behind its summary. A row that stands for
 * repeated writes shows their count and, on click, each call, the attempts it
 * corrected included, in the answer's order. While the answer runs
 * (`running`), a step that has not returned says what it is doing, with the
 * shimmer of the Answering line; once the answer ended, such a step is marked
 * as stopped, with the same words: it was under way, not done. In an answer
 * that offers Undo (`useUndoRows`), the rows of its changes read as taken back
 * once undone (the undo mark, struck through), and its last change row ends
 * with the Undo, or Undone, with lines under it; while the Undo asks about
 * changes made since, its question stands in that row's place.
 */
export default function StepList({
  steps,
  rows: only,
  running = false,
  names: known,
  answerSteps,
}: {
  /** The group's steps: they name the layers, also those of rows not shown here. */
  steps: DynamicToolUIPart[];
  /** The rows to show, in their order; all of the group's when absent. */
  rows?: StepRow[];
  running?: boolean;
  /** The names the whole answer's steps returned; the group's own when absent. */
  names?: StepNames;
  /** All of the answer's steps, which tell a failure the answer recovered from; the group's own when absent. */
  answerSteps?: DynamicToolUIPart[];
}) {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const reducedMotion = useMediaQuery(REDUCED_MOTION);
  const [open, setOpen] = useState<string | null>(null);
  const undo = useUndoRows();
  const names = known ?? stepNames(steps);
  const recovered = recoveredSteps(answerSteps ?? steps);
  // The labels carry the call's arguments (search words, layer names): React escapes them as text.
  const translate = plainTranslate(t);
  const rows = only ?? foldRepeatedWrites(stepRows(steps), names, translate);
  // A call's place in the answer; a corrected attempt of an earlier group is not among `steps` and came first.
  const place = new Map(steps.map((step, index) => [step.toolCallId, index]));
  const inOrder = (calls: DynamicToolUIPart[]) =>
    [...calls].sort((a, b) => (place.get(a.toolCallId) ?? -1) - (place.get(b.toolCallId) ?? -1));
  /** A line of one of the changes the answer's Undo takes back; a line of repeats is one when any of its calls is. */
  const isChange = ({ step, repeats = [] }: StepRow) =>
    !!undo && [step, ...repeats].some((call) => undo.steps.has(call.toolCallId));
  // The group of the answer's last change carries the Undo, on the last change line it shows.
  const carrier =
    undo && steps.some((step) => step.toolCallId === undo.last)
      ? rows.findLast(isChange)?.step.toolCallId
      : undefined;

  return (
    <Stack gap="1px">
      {rows.map((row) => {
        const { step, rejected, repeats = [] } = row;
        const expanded = open === step.toolCallId;
        const undone = !!undo?.undone && isChange(row);
        const carries = !!undo && step.toolCallId === carrier;
        const failedCall = stepFailed(step);
        // A failure the answer went on from: shown quietly, its error text in the details.
        const adjusted = failedCall && recovered.has(step.toolCallId);
        const failed = failedCall && !adjusted;
        const unreturned = stepRunning(step);
        const underWay = running && unreturned;
        const stopped = !running && unreturned;
        const result = failed
          ? t("assistant_step_failed")
          : adjusted
            ? t("assistant_step_adjusted")
            : stopped
              ? t("assistant_step_stopped")
              : stepResult(step, translate);
        // A line with a count keeps to it: its details show the corrected attempts.
        const extras = [
          result,
          rejected.length && !repeats.length ? t("assistant_step_retried") : null,
          repeats.length ? t("assistant_step_times", { count: repeats.length + 1 }) : null,
        ].filter(Boolean);
        const status: StepStatus = underWay
          ? reducedMotion
            ? "spinning"
            : "running"
          : stopped
            ? "stopped"
            : failed
              ? "failed"
              : adjusted
                ? "adjusted"
                : undone
                  ? "undone"
                  : "done";
        const line = (
          <ButtonBase
            onClick={() => setOpen(expanded ? null : step.toolCallId)}
            aria-expanded={expanded}
            sx={{
              ...rowSx,
              ...focusRing(theme),
              ...(carries ? { flex: 1, width: "auto", minWidth: 0 } : {}),
            }}>
            <StatusIcon state={status} />
            <Typography
              sx={{ flex: 1, minWidth: 0, fontSize: 12.5, lineHeight: 1.5, overflowWrap: "anywhere" }}>
              <Box
                component="span"
                sx={
                  underWay && !reducedMotion
                    ? shimmerSx
                    : undone
                      ? { color: mutedText, textDecoration: "line-through" }
                      : { color: "text.primary" }
                }>
                {stepLabel(step, names, translate, unreturned)}
              </Box>
              {extras.map((extra) => (
                <Box
                  key={extra}
                  component="span"
                  sx={{ color: failed && extra === result ? "error.main" : mutedText }}>
                  {` · ${extra}`}
                </Box>
              ))}
              {/* The strike-through says it only to the eye. */}
              {undone && <Box component="span" sx={visuallyHidden}>{`, ${t("assistant_step_undone")}`}</Box>}
            </Typography>
          </ButtonBase>
        );
        return (
          <Box key={step.toolCallId}>
            {/* The Undo sits beside the line's own button, never inside it. */}
            {!carries
              ? line
              : (undo?.question ?? (
                  <Stack direction="row" alignItems="center" gap="4px">
                    {line}
                    {undo?.end}
                  </Stack>
                ))}
            {carries && undo?.notes}
            {/* The question has nothing to close the details with: they wait until it is answered. */}
            {expanded && !(carries && undo?.question) && (
              <Box
                component="pre"
                sx={{
                  m: "2px 0 6px 27px",
                  px: "11px",
                  py: "10px",
                  border: 1,
                  borderColor: "divider",
                  borderRadius: "10px",
                  bgcolor: "background.default",
                  color: mutedText,
                  fontFamily: MONO,
                  fontSize: 11,
                  lineHeight: 1.7,
                  whiteSpace: "pre-wrap",
                  overflowWrap: "anywhere",
                  maxHeight: 280,
                  overflowY: "auto",
                }}>
                {[
                  // The tool's own name, for whoever wants to know what ran.
                  step.toolName,
                  // Each call the line stands for, its rejected attempts included, in the answer's order. The
                  // server's error text is English and may quote the service, so only the translated mark is shown.
                  ...inOrder([...rejected, step, ...repeats]).flatMap((call) => {
                    if (rejected.includes(call)) {
                      return [
                        `${t("assistant_step_rejected")}\n${pretty(call.input)}\n${t("assistant_step_failed")}`,
                      ];
                    }
                    const returned = (call as { output?: unknown }).output;
                    const errorText = (call as { errorText?: unknown }).errorText;
                    if (adjusted && call === step && typeof errorText === "string") {
                      return [
                        `${t("assistant_step_input")}\n${pretty(call.input)}`,
                        `${t("assistant_step_adjusted")}\n${errorText.slice(0, JSON_CHARS)}`,
                      ];
                    }
                    return [
                      `${t("assistant_step_input")}\n${pretty(call.input)}`,
                      ...(returned === undefined
                        ? []
                        : [`${t("assistant_step_output")}\n${pretty(returned)}`]),
                    ];
                  }),
                ].join("\n\n")}
              </Box>
            )}
          </Box>
        );
      })}
    </Stack>
  );
}
