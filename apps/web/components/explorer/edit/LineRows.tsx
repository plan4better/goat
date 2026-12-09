/**
 * A few of a line's stops, as an edit panel draws them (adding a stop,
 * extending a line): rows as the Stops tab's, in the room of a panel. The
 * line's own stops in its colour; what the edit adds in the primary colour,
 * its rail dashed (a stretch not run yet), for focus.
 */
import { Box, Divider, Stack, Typography } from "@mui/material";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { distance } from "@/lib/explorer/format";

import { RAIL, Rail, StopDot } from "@/components/explorer/LineDiagram";
import { StopMinutes } from "@/components/explorer/RouteStops";
import { StopMarker } from "@/components/explorer/StopMarker";
import { fieldSx } from "@/components/explorer/edit/StopDetails";
import { SELECTOR_HEIGHT } from "@/components/map/panels/common/Selector";

/** Where a dialog's tip points (ExplorerTips): the top of its content,
 * held there as the content scrolls, so the tip stays put. */
export function DialogTipAnchor({ tip }: { tip: string }) {
  return <Box aria-hidden data-tip={tip} sx={{ position: "sticky", top: 0, height: "1px", mb: "-1px" }} />;
}

/** How stops are picked, till the first is (a new line, a line extended):
 * a cursor clicking a stop, drawn above the words, centred; then "or",
 * the search under it the other way. */
export function MapPickNote() {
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
        {t("explorer_new_line_stops_note")}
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

/** A stop's row. */
export const STOP_ROW = 44;
/** The rail running on past the stops shown: the line goes on there. */
export const RAIL_END = 24;

/** The rail running on past the stops shown. */
export function RailEnd({ color }: { color: string }) {
  return (
    <Box sx={{ position: "relative", width: RAIL, height: RAIL_END }}>
      <Rail color={color} top bottom />
    </Box>
  );
}

/** A stop of the line, as the Stops tab's row: the rail through its dot, its
 * name (bold at an end), its minutes from the start where given, and an
 * action at the right. `rail`: the rail through it where it is not the
 * line's own both ways (a stretch an edit adds on one side). */
export function StopLine({
  color,
  name,
  minutes,
  end = false,
  nameColor,
  rail,
  action,
}: {
  color: string;
  name: string;
  minutes?: number | null;
  end?: boolean;
  nameColor?: string;
  rail?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <Stack direction="row" alignItems="center" spacing={1.5} sx={{ minHeight: STOP_ROW }}>
      <Box sx={{ position: "relative", width: RAIL, alignSelf: "stretch", flexShrink: 0 }}>
        {rail ?? <Rail color={color} top bottom />}
        <StopDot color={color} end={end} />
      </Box>
      <Typography
        variant="body2"
        fontWeight={end ? 700 : 500}
        color={nameColor}
        noWrap
        title={name}
        sx={{ flex: 1, minWidth: 0 }}>
        {name}
      </Typography>
      {minutes !== undefined && <StopMinutes minutes={minutes} />}
      {action}
    </Stack>
  );
}

/** A gap's distance, as the Stops tab writes it, its minutes following. */
export function HopDistance({ metres }: { metres: number | null }) {
  const { i18n } = useTranslation("common");
  return (
    <Typography variant="caption" color="text.disabled" noWrap sx={{ flexShrink: 0 }}>
      {metres === null ? "" : `${distance(metres, i18n.language)} ·`}
    </Typography>
  );
}

/** The stop an edit is choosing, in the primary colour (outline, name, its
 * arrow), as its dot and stretches are: what the edit is about. */
export const FOCUS_NAME = {
  // As tall as the direction picker (GOAT's dropdown).
  ...fieldSx(SELECTOR_HEIGHT),
  // Doubled (&&): the theme's own outline and the indicator's colour, set on
  // the inner input and button, come later and would win at one class.
  "&& .MuiOutlinedInput-notchedOutline": { borderColor: "primary.main" },
  "&& .MuiOutlinedInput-root:hover .MuiOutlinedInput-notchedOutline": { borderColor: "primary.dark" },
  "&& .MuiInputBase-input": { color: "primary.main" },
  // Before a stop is picked too: the empty field's prompt.
  "&& .MuiInputBase-input::placeholder": { color: "primary.main", opacity: 0.7 },
  "&& .MuiAutocomplete-popupIndicator, && .MuiAutocomplete-clearIndicator": { color: "primary.main" },
  "&& .picker-search": { color: "primary.main" },
};
