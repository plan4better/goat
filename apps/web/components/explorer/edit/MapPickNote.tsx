/**
 * How stops are picked on the map, above a search for them: a cursor
 * clicking a stop, drawn above the words, centred; then "or", the search
 * under it the other way.
 */
import { Box, Divider, Stack, Typography } from "@mui/material";
import { useTranslation } from "react-i18next";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { StopMarker } from "@/components/explorer/StopMarker";

export function MapPickNote({ text }: { text?: string }) {
  const { t } = useTranslation("common");
  return (
    <Stack alignItems="center" spacing={2} sx={{ py: 2, mb: 1, textAlign: "center" }}>
      {/* A cursor clicking a stop, as the map's stops are drawn. */}
      <Box aria-hidden sx={{ position: "relative", width: 42, height: 42, color: "text.disabled" }}>
        <Box sx={{ position: "absolute", left: 6, top: 6, display: "flex" }}>
          <StopMarker size={18} fill="currentColor" />
        </Box>
        <Icon
          iconName={ICON_NAME.ARROW_POINTER}
          htmlColor="inherit"
          sx={{
            position: "absolute",
            left: 17,
            top: 17,
            fontSize: 22,
            color: "text.secondary",
            // Ringed in the page's ground, as a cursor stands out on a map.
            filter: (theme) =>
              `drop-shadow(0 0 1px ${theme.palette.background.paper}) drop-shadow(0 0 1px ${theme.palette.background.paper})`,
          }}
        />
      </Box>
      <Typography variant="caption" color="text.secondary">
        {text ?? t("explorer_new_line_stops_note")}
      </Typography>
      {/* Or the search under it: hairlines either side of the word. */}
      <Stack direction="row" alignItems="center" spacing={1.5} sx={{ width: "100%" }}>
        <Divider sx={{ flex: 1 }} />
        <Typography variant="caption" color="text.disabled">
          {t("or").toLowerCase()}
        </Typography>
        <Divider sx={{ flex: 1 }} />
      </Stack>
    </Stack>
  );
}
