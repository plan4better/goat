import { Fab, Stack, Tooltip, useTheme } from "@mui/material";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

type ResetViewProps = {
  tooltip?: string;
  /** Where the tooltip opens, away from the screen edge. */
  placement?: "left" | "right";
};

/**
 * The address of the published map without the viewer's position (?loc=), so a
 * reload opens it as published.
 */
export const resetUrl = (href: string) => {
  const url = new URL(href);
  url.searchParams.delete("loc");
  return url.toString();
};

/**
 * Puts a public map back into the state it was published in: map view, layers,
 * filters and widget selections. Everything a viewer changes is view state in
 * the page (and the position in ?loc=), so reloading the page without ?loc= is
 * the one reset that cannot miss a piece.
 */
export function ResetView({ tooltip, placement = "left" }: ResetViewProps) {
  const theme = useTheme();
  return (
    <Stack direction="column" sx={{ alignItems: "flex-end", my: 1 }}>
      <Tooltip title={tooltip || "Reset"} arrow placement={placement}>
        <Fab
          aria-label={tooltip || "Reset"}
          onClick={() => window.location.assign(resetUrl(window.location.href))}
          size="small"
          sx={{
            pointerEvents: "all",
            backgroundColor: theme.palette.background.paper,
            marginTop: theme.spacing(1),
            marginBottom: theme.spacing(1),
            color: theme.palette.action.active,
            "&:hover": {
              backgroundColor: theme.palette.background.default,
            },
          }}>
          <Icon iconName={ICON_NAME.UNDO} htmlColor="inherit" fontSize="small" />
        </Fab>
      </Tooltip>
    </Stack>
  );
}
