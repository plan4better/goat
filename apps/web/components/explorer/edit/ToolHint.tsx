/**
 * Under the edit bar while a tool other than Select is on (board 18), or a
 * line mode ("Edit stops", "Edit path"): what the pointer does. Not which:
 * the bar's button says that, chosen. The mode's line is read for the map
 * first: until it is, it says so.
 */
import { Box, Typography } from "@mui/material";
import { useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";

import { modeStore } from "@/lib/explorer/edit/modeStore";

import { useAppSelector } from "@/hooks/store/ContextHooks";

export function ToolHint() {
  const { t } = useTranslation("common");
  const tool = useAppSelector((s) => s.explorer.edit.tool);
  const mode = useAppSelector((s) => s.explorer.edit.mode?.kind ?? null);
  const ready = useSyncExternalStore(modeStore.subscribe, modeStore.getSnapshot, () => null) !== null;
  const hint =
    tool === "stop" || tool === "route"
      ? t(`explorer_tool_${tool}_hint`)
      : mode
        ? ready
          ? t(`explorer_line_mode_${mode}_hint`)
          : t("explorer_calculating")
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
        // As the bar's count once something changed: dark, on the map.
        bgcolor: "text.primary",
        color: "background.paper",
        boxShadow: "rgba(0, 0, 0, 0.2) 0px 0px 10px",
        pointerEvents: "none",
      }}>
      <Typography color="inherit" sx={{ fontSize: 12 }}>
        {hint}
      </Typography>
    </Box>
  );
}
