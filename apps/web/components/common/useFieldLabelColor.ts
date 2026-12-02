import { useTheme } from "@mui/material";

/**
 * A form field's title colour: the theme's secondary text, the primary colour
 * while the field has focus (for a field that tracks it), greyed while it is
 * disabled. The dropdowns (`Selector`, `LayerFieldSelector`) and the toolbox's
 * other inputs all take it from here, so titles read alike down a form.
 */
export function useFieldLabelColor(disabled?: boolean, focused?: boolean): string {
  const theme = useTheme();
  if (disabled) return theme.palette.secondary.main;
  return focused ? theme.palette.primary.main : theme.palette.text.secondary;
}
