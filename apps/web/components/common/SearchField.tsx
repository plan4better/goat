"use client";

import { IconButton, InputBase, Paper, alpha, debounce, useTheme } from "@mui/material";
import type { InputBaseProps, SxProps, Theme } from "@mui/material";
import type { FocusEventHandler, KeyboardEvent, ReactNode } from "react";
import { forwardRef, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, ICON_SIZE, Icon } from "@p4b/ui/components/Icon";

import { surfaceShadows } from "@/components/dashboard/common/surfaceShadows";

/** `hero` is the tall field the Home page leads with; `list` searches a page or a table; `field` searches inside
 * a dialog or a side panel, as tall as the text fields there; `compact` is the soft band inside a menu or a
 * popover. */
export type SearchFieldSize = "hero" | "list" | "field" | "compact";

export interface SearchFieldProps {
  /** The query. Without `debounce` the field shows exactly this; with it, the field keeps the typed text and
   * takes this over whenever it changes from outside (back and forward, a pasted link). */
  value: string;
  /** Hears the query: every keystroke, or with `debounce` once typing pauses. An emptied field is heard at once. */
  onChange: (value: string) => void;
  /** Runs when the clear button or Escape empties the field. Falls back to `onChange("")`. */
  onClear?: () => void;
  placeholder: string;
  /** Names the field for assistive tech; the placeholder when unset. */
  ariaLabel?: string;
  /** Milliseconds to wait after the last keystroke before `onChange` hears it (a server-side search). */
  debounce?: number;
  autoFocus?: boolean;
  size?: SearchFieldSize;
  /** The mark left of the input. */
  startIcon?: ICON_NAME;
  /** Rendered right of the clear slot while the field is empty: Home's `ShortcutHint` key badge. */
  endAdornment?: ReactNode;
  inputProps?: InputBaseProps["inputProps"];
  /** Runs before the field's own keys; a key it handles itself (`preventDefault`) is left alone, Escape too. */
  onKeyDown?: (event: KeyboardEvent<HTMLInputElement>) => void;
  onFocus?: FocusEventHandler<HTMLInputElement | HTMLTextAreaElement>;
  onBlur?: FocusEventHandler<HTMLInputElement | HTMLTextAreaElement>;
  /** Takes a row of its own rather than sharing one with the tool pills. */
  fullWidth?: boolean;
  /** Phone layout: the field starts as an icon button and expands over the row once it is tapped, unless it
   * already holds a query. */
  collapsible?: boolean;
  /** No typing and no clearing meanwhile (a save in flight); the field dims as a disabled `ToolPill` does. */
  disabled?: boolean;
}

/** Per-size measures. Everything else (the border, the hover and focus colour, the mark, the clear button) is
 * shared, so no two search fields drift apart. The hero field matches `SurfaceCard`; `field` adds to the input's
 * own height exactly what a small outlined text field adds, so it is as tall as the fields beside it. */
const METRICS: Record<SearchFieldSize, { px: number | string; py: number | string; radius: string }> = {
  hero: { px: 4, py: "13px", radius: "12px" },
  list: { px: 4, py: 2.5, radius: "999px" },
  field: { px: 3, py: 0.75, radius: "999px" },
  compact: { px: 3, py: 1, radius: "999px" },
};

/**
 * The app's one search field: Home's hero, every page and table that searches a list (`list`), the search in a
 * dialog or a side panel (`field`), and the search inside a menu or a popover (`compact`). The mark, the clear
 * button, Escape to clear, the optional debounce and the accessible name are decided once here rather than per
 * screen.
 */
const SearchField = forwardRef<HTMLInputElement, SearchFieldProps>(function SearchField(
  {
    value,
    onChange,
    onClear,
    placeholder,
    ariaLabel,
    debounce: wait,
    autoFocus,
    size = "list",
    startIcon = ICON_NAME.SEARCH,
    endAdornment,
    inputProps,
    onKeyDown,
    onFocus,
    onBlur,
    fullWidth,
    collapsible,
    disabled,
  },
  ref
) {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const [focused, setFocused] = useState(false);
  const [expanded, setExpanded] = useState(!!value);
  // Kept alongside the forwarded ref so the collapsed button can hand the caret over on the same tap that
  // expands the field.
  const input = useRef<HTMLInputElement | null>(null);

  // Debounced: the typed text answers every keystroke while the query it stands for waits. The latest
  // `onChange` is read through a ref, so a caller passing a new function each render keeps its pending call.
  const [typed, setTyped] = useState(value);
  const sent = useRef(value);
  const latest = useRef(onChange);
  useEffect(() => {
    latest.current = onChange;
  }, [onChange]);
  const send = useMemo(
    () =>
      debounce((next: string) => {
        sent.current = next;
        latest.current(next);
      }, wait ?? 0),
    [wait]
  );
  useEffect(() => () => send.clear(), [send]);
  // A query changed from outside (not the one this field sent) replaces the typed text.
  useEffect(() => {
    if (!wait || value === sent.current) return;
    sent.current = value;
    send.clear();
    setTyped(value);
  }, [wait, value, send]);

  const text = wait ? typed : value;
  const metrics = METRICS[size];
  const compact = size === "compact";

  const change = (next: string) => {
    if (!wait) return onChange(next);
    setTyped(next);
    if (next) return send(next);
    // An emptied field takes effect at once: waiting to show the whole list again reads as a stuck page.
    send.clear();
    sent.current = "";
    onChange("");
  };

  const clear = () => {
    if (wait) {
      setTyped("");
      send.clear();
      sent.current = "";
    }
    if (onClear) onClear();
    else onChange("");
    if (collapsible) setExpanded(false);
  };

  const keyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    onKeyDown?.(event);
    // Escape empties a field that holds text, and goes no further; an empty field leaves it to the menu or
    // dialog around it.
    if (event.defaultPrevented || event.key !== "Escape" || !text) return;
    event.preventDefault();
    event.stopPropagation();
    clear();
  };

  if (collapsible && !expanded) {
    return (
      <IconButton
        aria-label={ariaLabel ?? placeholder}
        onClick={() => {
          setExpanded(true);
          // The field is what the tap asked for, so it takes the caret too.
          requestAnimationFrame(() => input.current?.focus());
        }}
        sx={{
          // As tall and wide as the tool pills beside it.
          width: 38,
          height: 38,
          flexShrink: 0,
          border: `1px solid ${theme.palette.divider}`,
          backgroundColor: theme.palette.background.paper,
        }}>
        <Icon
          iconName={startIcon}
          style={{ fontSize: ICON_SIZE.medium }}
          htmlColor={theme.palette.text.secondary}
        />
      </IconButton>
    );
  }

  const borderColor = focused ? theme.palette.primary.main : theme.palette.divider;
  const ring = `0 0 0 3px ${alpha(theme.palette.primary.main, 0.12)}`;
  const surface: SxProps<Theme> = compact
    ? // A soft band on the card it sits in, without a shadow of its own.
      { backgroundColor: theme.palette.action.hover }
    : size === "field"
      ? // Outlined as the text fields beside it, which rest without a shadow.
        { boxShadow: focused ? ring : "none" }
      : { boxShadow: focused ? ring : surfaceShadows(theme).rest };

  return (
    <Paper
      elevation={0}
      sx={[
        {
          display: "flex",
          alignItems: "center",
          gap: compact ? 2 : 2.5,
          flex: fullWidth ? "1 1 100%" : "1 1 220px",
          minWidth: 0,
          px: metrics.px,
          py: metrics.py,
          borderRadius: metrics.radius,
          border: `1px solid ${borderColor}`,
          opacity: disabled ? 0.45 : 1,
          transition: theme.transitions.create(["border-color", "box-shadow"], {
            duration: theme.transitions.duration.shortest,
          }),
          "&:hover": {
            borderColor: focused ? theme.palette.primary.main : alpha(theme.palette.text.primary, 0.24),
          },
        },
        surface,
      ]}>
      <Icon
        iconName={startIcon}
        style={{
          fontSize: ICON_SIZE.medium,
          flexShrink: 0,
          color: text ? theme.palette.primary.main : theme.palette.text.secondary,
        }}
      />
      <InputBase
        inputRef={(node: HTMLInputElement | null) => {
          input.current = node;
          if (typeof ref === "function") ref(node);
          else if (ref) ref.current = node;
        }}
        value={text}
        autoFocus={autoFocus}
        disabled={disabled}
        onChange={(event) => change(event.target.value)}
        onFocus={(event) => {
          setFocused(true);
          onFocus?.(event);
        }}
        onBlur={(event) => {
          setFocused(false);
          onBlur?.(event);
        }}
        onKeyDown={keyDown}
        placeholder={placeholder}
        sx={{
          flex: 1,
          minWidth: 0,
          typography: "body2",
          color: "text.primary",
          // Dimmed once, by the field: the text keeps its ink.
          "&.Mui-disabled": { color: "text.primary" },
          "& .MuiInputBase-input.Mui-disabled": { WebkitTextFillColor: "currentColor" },
        }}
        inputProps={{ "aria-label": ariaLabel ?? placeholder, ...inputProps }}
      />
      {!!text || collapsible ? (
        <IconButton
          size="small"
          aria-label={t("clear")}
          disabled={disabled}
          onClick={clear}
          sx={{ p: compact ? 0.5 : 1 }}>
          <Icon
            iconName={ICON_NAME.XCLOSE}
            style={{ fontSize: ICON_SIZE.small }}
            htmlColor={theme.palette.text.secondary}
          />
        </IconButton>
      ) : (
        endAdornment
      )}
    </Paper>
  );
});

export default SearchField;
