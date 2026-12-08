/**
 * Under the edit bar while a tool other than Select is on (board 18), or a
 * line mode ("Edit stops", "Edit path"): what the pointer does. Not which:
 * the bar's button says that, chosen. The mode's line is read for the map
 * first: until it is, it says so (not again when read again after a change),
 * and that it has no path where none can be read. With Select, what the pointer does to
 * what is selected (a stop: drag it), as the bar's row lists its actions.
 * While an edit picks a stop (one added to a line, a line extended), that
 * it can be picked on the map as in the panel: before anything else.
 */
import { Box, type Theme, Typography } from "@mui/material";
import { useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";

import { modeStore } from "@/lib/explorer/edit/modeStore";

import { useSelectionActions } from "@/hooks/explorer/useSelectionActions";
import { useAppSelector } from "@/hooks/store/ContextHooks";

/** GOAT's dark grey, as its icons are drawn (the header's help, MUI's
 * `action.active`), filled: laid over the paper, so it is as opaque over the
 * map as on a panel. Light text on it. For the edit bar's count and this hint. */
export const GOAT_GREY_FILL = {
  bgcolor: "background.paper",
  backgroundImage: (theme: Theme) =>
    `linear-gradient(${theme.palette.action.active}, ${theme.palette.action.active})`,
  color: "background.paper",
};

export function ToolHint() {
  const { t } = useTranslation("common");
  const tool = useAppSelector((s) => s.explorer.edit.tool);
  const mode = useAppSelector((s) => s.explorer.edit.mode?.kind ?? null);
  const draftKind = useAppSelector((s) => s.explorer.edit.draft?.kind ?? null);
  const drafting = draftKind !== null;
  const reading = useSyncExternalStore(modeStore.subscribe, modeStore.getState, () => "reading" as const);
  const selection = useSelectionActions();
  const hint =
    draftKind === "line-stop-add" || draftKind === "line-extend"
      ? t("explorer_insert_or_map")
      : tool === "stop" || tool === "route"
        ? t(`explorer_tool_${tool}_hint`)
        : mode
          ? reading === "reading"
            ? t("explorer_calculating")
            : reading === "none"
              ? t("explorer_line_mode_none")
              : t(`explorer_line_mode_${mode}_hint`)
          : // While the bar's row shows the selection (EditBarRow).
            tool === "select" && !drafting
            ? (selection?.hint ?? null)
            : null;
  if (!hint) return null;
  return (
    <Box
      role="status"
      sx={{
        mt: "8px",
        width: "fit-content",
        display: "flex",
        alignItems: "center",
        height: 28,
        px: "12px",
        borderRadius: "14px",
        // As the bar's count once something changed: GOAT's dark grey, on the map.
        ...GOAT_GREY_FILL,
        boxShadow: "rgba(0, 0, 0, 0.2) 0px 0px 10px",
        pointerEvents: "none",
      }}>
      <Typography color="inherit" sx={{ fontSize: 12 }}>
        {hint}
      </Typography>
    </Box>
  );
}
