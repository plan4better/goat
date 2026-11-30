"use client";

import {
  Box,
  ButtonBase,
  Checkbox,
  Radio,
  Stack,
  type SxProps,
  type Theme,
  Tooltip,
  Typography,
  alpha,
  useTheme,
} from "@mui/material";
import { memo, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, ICON_SIZE, Icon } from "@p4b/ui/components/Icon";

import { serviceLayers } from "@/lib/utils/externalService";
import type { ServiceDescription, ServiceLayer } from "@/lib/validations/connection";

import SearchField from "@/components/common/SearchField";

type Refusal = NonNullable<ServiceLayer["refusal"]>;

type LayerGroup = { id: string; title: string | null; layers: ServiceLayer[] };

/** What the list draws, one after the other: a group's heading, or a layer. */
type Entry =
  | { kind: "group"; id: string; title: string; count: number; collapsed: boolean }
  | { kind: "layer"; layer: ServiceLayer; indented: boolean };

/** The entries drawn at first, and added each time the end of the drawn ones comes near: a service can offer
 * hundreds of layers, and drawing every row at once held the dialog up for seconds. */
const CHUNK = 30;

/** The layers by the group the service nests them in, groups in the order their first layer comes. */
const groupsOf = (layers: ServiceLayer[]): LayerGroup[] => {
  const groups = new Map<string, LayerGroup>();
  for (const layer of layers) {
    let group = groups.get(layer.group_id);
    if (!group) {
      group = { id: layer.group_id, title: layer.group_title, layers: [] };
      groups.set(layer.group_id, group);
    }
    group.layers.push(layer);
  }
  return [...groups.values()];
};

/** The look of every layer row, set once on the list rather than on each row, so a long list stays quick to
 * draw. */
const ROWS_SX: SxProps<Theme> = {
  "& .goat-layer-row": {
    width: "100%",
    justifyContent: "flex-start",
    textAlign: "left",
    gap: 2,
    py: 1.25,
    pr: 4,
    pl: 3,
    "&[data-indented='true']": { pl: 7 },
    "&[data-focused='true']": { backgroundColor: (theme) => alpha(theme.palette.primary.main, 0.07) },
    "&:hover": { backgroundColor: "action.hover" },
    "&.Mui-disabled": { opacity: 0.6 },
    "& .MuiCheckbox-root, & .MuiRadio-root": { p: 0.5 },
  },
  "& .goat-layer-text": { minWidth: 0, flex: 1 },
  "& .goat-layer-title, & .goat-layer-name": {
    display: "block",
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  },
  "& .goat-layer-title": { typography: "body2", color: "text.primary" },
  "& .goat-layer-name": { typography: "caption", color: "text.secondary" },
  "& .goat-layer-refusal": {
    typography: "caption",
    fontWeight: "fontWeightBold",
    color: "text.secondary",
    whiteSpace: "nowrap",
    flexShrink: 0,
    px: 1.5,
    py: 0.25,
    borderRadius: 1,
    backgroundColor: "action.hover",
  },
};

/** One layer to pick: drawn again only when its own state changes, not when another layer is ticked. A layer
 * GOAT cannot draw is greyed, with the reason beside it and in its tooltip. */
const LayerRow = memo(function LayerRow({
  name,
  title,
  checked,
  focused,
  multiple,
  indented,
  refusal,
  refusalTip,
  onToggle,
}: {
  name: string;
  title: string;
  checked: boolean;
  focused: boolean;
  multiple: boolean;
  indented: boolean;
  /** Why GOAT cannot draw it, in a few words and in full. */
  refusal?: string;
  refusalTip?: string;
  onToggle: (name: string) => void;
}) {
  const off = !!refusal;
  const Control = multiple ? Checkbox : Radio;
  const item = (
    <div role="listitem">
      <ButtonBase
        className="goat-layer-row"
        disabled={off}
        onClick={() => onToggle(name)}
        aria-pressed={checked}
        data-focused={focused && !off}
        data-indented={indented}>
        <Control
          size="small"
          checked={checked && !off}
          disabled={off}
          tabIndex={-1}
          disableRipple
          inputProps={{ "aria-hidden": true }}
        />
        <span className="goat-layer-text">
          <span className="goat-layer-title">{title}</span>
          <span className="goat-layer-name">{name}</span>
        </span>
        {refusal && <span className="goat-layer-refusal">{refusal}</span>}
      </ButtonBase>
    </div>
  );
  return refusalTip ? (
    <Tooltip title={refusalTip} placement="right" disableInteractive>
      {item}
    </Tooltip>
  ) : (
    item
  );
});

/**
 * What a service offers, as a list to pick from: searchable, grouped the way the service
 * nests its layers, one choice or several as the service allows.
 *
 * Layers GOAT cannot draw stay in the list, greyed with the reason, rather than vanishing:
 * a layer someone came for and cannot find reads as a bug, one marked "EPSG:25832 only"
 * reads as an answer.
 *
 * The rows are drawn a chunk at a time as the list scrolls, and the list follows the search
 * when it can rather than on every keystroke: a service can offer hundreds of layers.
 */
const ConnectLayerList = ({
  description,
  selected,
  focusedId,
  onToggle,
}: {
  description: ServiceDescription;
  selected: string[];
  focusedId: string | null;
  onToggle: (name: string) => void;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const [query, setQuery] = useState("");
  // The field shows every keystroke at once; the list follows when it can.
  const searched = useDeferredValue(query);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

  const all = serviceLayers(description);
  const hidden = useMemo(() => all.filter((layer) => layer.refusal?.reason === "projection").length, [all]);
  const groups = useMemo(() => groupsOf(all), [all]);
  const picked = useMemo(() => new Set(selected), [selected]);

  const entries = useMemo(() => {
    const needle = searched.trim().toLowerCase();
    const list: Entry[] = [];
    for (const group of groups) {
      const layers = needle
        ? group.layers.filter((layer) => `${layer.title} ${layer.name}`.toLowerCase().includes(needle))
        : group.layers;
      if (!layers.length) continue;
      const isCollapsed = collapsed.has(group.id) && !searched;
      if (group.title)
        list.push({
          kind: "group",
          id: group.id,
          title: group.title,
          count: layers.length,
          collapsed: isCollapsed,
        });
      if (!isCollapsed)
        for (const layer of layers) list.push({ kind: "layer", layer, indented: !!group.title });
    }
    return list;
  }, [groups, searched, collapsed]);

  // A new search starts again from the first chunk. Without an observer to say when the end comes near (no
  // browser), every row is drawn.
  const [reveal, setReveal] = useState({ searched, count: CHUNK });
  if (reveal.searched !== searched) setReveal({ searched, count: CHUNK });
  const count =
    typeof IntersectionObserver === "undefined"
      ? entries.length
      : reveal.searched === searched
        ? reveal.count
        : CHUNK;
  const more = entries.length > count;
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  // The next chunk is drawn once the end of the drawn rows comes within a page of the list's edge, so a scroll
  // rarely reaches it; the scroller is the observer's root, as the dialog does not scroll.
  useEffect(() => {
    const scroller = scrollerRef.current;
    const sentinel = sentinelRef.current;
    if (!scroller || !sentinel || !more) return;
    const observer = new IntersectionObserver(
      (observed) => {
        if (observed.some((entry) => entry.isIntersecting)) setReveal({ searched, count: count + CHUNK });
      },
      { root: scroller, rootMargin: "400px" }
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [more, count, searched]);

  const toggleGroup = (id: string) =>
    setCollapsed((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const refusalLabel = (refusal: Refusal) => {
    switch (refusal.reason) {
      case "projection":
        return {
          short: t("connect_service_only_crs", { crs: refusal.crs[0] ?? "" }),
          long: t("connect_service_only_crs_tip", { crs: refusal.crs.join(", ") }),
        };
      case "format":
        return { short: t("connect_service_other_format"), long: t("connect_service_other_format_tip") };
      case "grid":
        return { short: t("connect_service_other_grid"), long: t("connect_service_other_grid_tip") };
      case "no_tiles":
        return { short: t("connect_service_no_tiles"), long: t("connect_service_no_tiles_tip") };
      case "other_host":
        return { short: t("connection_other_host_short"), long: t("connection_other_host") };
    }
  };

  return (
    <Stack sx={{ minHeight: 0, height: "100%" }}>
      <Box sx={{ px: 4, py: 3, borderBottom: `1px solid ${theme.palette.divider}` }}>
        <SearchField
          size="field"
          fullWidth
          value={query}
          onChange={setQuery}
          placeholder={t("connect_service_search", { count: all.length })}
        />
      </Box>

      <Box
        ref={scrollerRef}
        sx={{ flex: 1, minHeight: 0, overflowY: "auto", py: 1.5, ...ROWS_SX }}
        role="list">
        {entries.slice(0, count).map((entry) => {
          if (entry.kind === "group")
            return (
              <ButtonBase
                key={`group:${entry.id}`}
                onClick={() => toggleGroup(entry.id)}
                aria-expanded={!entry.collapsed}
                sx={{
                  width: "100%",
                  justifyContent: "flex-start",
                  gap: 1.5,
                  px: 4,
                  py: 2,
                  "&:hover": { backgroundColor: theme.palette.action.hover },
                }}>
                <Icon
                  iconName={entry.collapsed ? ICON_NAME.CHEVRON_RIGHT : ICON_NAME.CHEVRON_DOWN}
                  style={{ fontSize: ICON_SIZE.small }}
                  htmlColor={theme.palette.text.secondary}
                />
                <Typography variant="caption" fontWeight="fontWeightBold" color="text.primary" noWrap>
                  {entry.title}
                </Typography>
                <Typography variant="caption" color="text.disabled">
                  {entry.count}
                </Typography>
              </ButtonBase>
            );
          const { layer } = entry;
          const label = layer.refusal ? refusalLabel(layer.refusal) : undefined;
          return (
            <LayerRow
              key={layer.name}
              name={layer.name}
              title={layer.title}
              checked={picked.has(layer.name)}
              focused={focusedId === layer.name}
              multiple={description.multiple}
              indented={entry.indented}
              refusal={label?.short}
              refusalTip={label?.long}
              onToggle={onToggle}
            />
          );
        })}
        {more && <div ref={sentinelRef} aria-hidden />}
        {!entries.length && (
          <Typography variant="body2" color="text.secondary" sx={{ textAlign: "center", py: 7, px: 4 }}>
            {t("connect_service_no_match", { query: searched })}
          </Typography>
        )}
      </Box>

      {hidden > 0 && (
        <Typography
          variant="caption"
          color="text.secondary"
          component="div"
          sx={{ px: 4, py: 2.5, borderTop: `1px solid ${theme.palette.divider}` }}>
          {t("connect_service_hidden_note", { hidden, total: all.length })}
        </Typography>
      )}
    </Stack>
  );
};

/** Memoised: the connection view draws again whenever any of its requests answers, which leaves the list as it
 * was. */
export default memo(ConnectLayerList);
