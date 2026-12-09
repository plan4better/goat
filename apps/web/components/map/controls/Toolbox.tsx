import { Fab, Stack, Tooltip, useTheme } from "@mui/material";
import { useTranslation } from "react-i18next";
import { useMap } from "react-map-gl/maplibre";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

type ToolboxProps = {
  open?: boolean;
  onToggle?: (toolboxOpen: boolean) => void;
  /** Why it is off, said on hover; unset, it is on. */
  disabledReason?: string;
};

export function Toolbox(props: ToolboxProps) {
  const theme = useTheme();
  const { t } = useTranslation("common");
  const { map } = useMap();

  return (
    <>
      {map && (
        <>
          <Stack
            direction="column"
            sx={{
              alignItems: "flex-start",
              my: 1,
            }}>
            <Tooltip
              title={props.disabledReason ?? (props.open ? t("close_toolbox") : t("open_toolbox"))}
              arrow
              placement="right">
              {/* A span: a disabled button takes no hover for its tooltip. It
                  takes the pointer itself: the column it sits in lets it
                  through to the map, and the disabled button does too. */}
              <span style={{ pointerEvents: "auto", display: "inline-flex" }}>
                <Fab
                  disabled={!!props.disabledReason}
                  // Named itself: the tooltip names the span round it.
                  aria-label={props.open ? t("close_toolbox") : t("open_toolbox")}
                  onClick={() => props.onToggle && props.onToggle(!props.open)}
                  size="small"
                  sx={{
                    pointerEvents: "all",
                    backgroundColor: theme.palette.background.paper,
                    marginTop: theme.spacing(1),
                    marginBottom: theme.spacing(1),
                    color: props.open ? theme.palette.primary.main : theme.palette.action.active,
                    "&:hover": {
                      backgroundColor: theme.palette.background.default,
                    },
                  }}>
                  <Icon iconName={ICON_NAME.TOOLBOX} htmlColor="inherit" fontSize="small" />
                </Fab>
              </span>
            </Tooltip>
          </Stack>
        </>
      )}
    </>
  );
}
