import { getContrastRatio } from "@mui/material";
import { describe, expect, it } from "vitest";

import { createAppTheme } from "@p4b/ui/theme/ThemeProvider";

import { readableText } from "@/lib/utils/credits";

import { textInk, warningTextInk } from "@/components/modals/content/ContentDialogChrome";

describe("textInk", () => {
  it.each(["light", "dark"] as const)("is the shade of the colour that reads on paper, %s mode", (mode) => {
    const theme = createAppTheme({ mode, locale: "en" });
    // One helper for text in a palette colour: the usage pages' `readableText`.
    expect(warningTextInk(theme)).toBe(readableText(theme, theme.palette.warning.main));
    for (const color of ["primary", "info", "success", "warning", "error"] as const) {
      expect(getContrastRatio(textInk(theme, color), theme.palette.background.paper)).toBeGreaterThanOrEqual(
        4.5
      );
    }
  });
});
