/**
 * The Explorer's way to pick between a few options in place: a quiet pill
 * holding them, the chosen one raised on paper in GOAT's green, as the
 * playback speed's.
 * The stop's Timetable | Next, and the trip strip's Chart | List. Every
 * option has its icon before its words. `fullWidth`: as wide as where it
 * sits, its options sharing it alike (the service dialog's many).
 */
import { Box, ButtonBase, Stack } from "@mui/material";
import type { ReactNode } from "react";

import type { ICON_NAME } from "@p4b/ui/components/Icon";
import { Icon } from "@p4b/ui/components/Icon";

import { ICON_GAP } from "@/components/explorer/SectionHeader";

export function SegmentedSwitch<V extends string>({
  options,
  value,
  onChange,
  label,
  fullWidth = false,
}: {
  options: { value: V; label: ReactNode; icon: ICON_NAME }[];
  value: V;
  onChange: (value: V) => void;
  /** The group's accessible name. */
  label?: string;
  fullWidth?: boolean;
}) {
  return (
    <Stack
      direction="row"
      role="radiogroup"
      aria-label={label}
      sx={{
        p: 0.25,
        borderRadius: "16px",
        bgcolor: "action.hover",
        flexShrink: 0,
        ...(fullWidth && { width: "100%" }),
      }}>
      {options.map((o) => {
        const chosen = o.value === value;
        return (
          <ButtonBase
            key={o.value}
            role="radio"
            aria-checked={chosen}
            onClick={() => onChange(o.value)}
            sx={{
              height: 28,
              minWidth: 72,
              ...(fullWidth && { flex: 1 }),
              px: "12px",
              gap: ICON_GAP,
              borderRadius: "14px",
              fontSize: 12,
              fontWeight: 700,
              // GOAT's grey for every option; the chosen one raised on its
              // chip, its icon and words in GOAT's green.
              color: chosen ? "primary.main" : "text.secondary",
              bgcolor: chosen ? "background.paper" : "transparent",
              boxShadow: chosen ? "0 1px 2px rgba(0, 0, 0, 0.12)" : "none",
            }}>
            {/* The icon centred on the words, not on their baseline. */}
            <Box component="span" sx={{ display: "flex", alignItems: "center" }}>
              <Icon iconName={o.icon} style={{ fontSize: 11 }} htmlColor="inherit" />
            </Box>
            <Box component="span" sx={{ lineHeight: 1 }}>
              {o.label}
            </Box>
          </ButtonBase>
        );
      })}
    </Stack>
  );
}
