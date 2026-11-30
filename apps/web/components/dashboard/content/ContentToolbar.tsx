"use client";

import { Box } from "@mui/material";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import type { ContentType } from "@/lib/validations/content";

import type {
  ContentLayout,
  ContentOrder,
  ContentOrderBy,
} from "@/hooks/dashboard/content/useContentPageState";

import { FilterChips, type FilterGroup, FilterMenu } from "@/components/common/ListToolbar";
import SearchField from "@/components/common/SearchField";
import LayoutToggle from "@/components/dashboard/common/LayoutToggle";
import SortMenu from "@/components/dashboard/common/SortMenu";
import ToolPill from "@/components/dashboard/common/ToolPill";

const FILTER_TYPES: { type: ContentType; labelKey: string }[] = [
  { type: "project", labelKey: "projects" },
  { type: "template", labelKey: "templates" },
  { type: "layer", labelKey: "datasets" },
  { type: "bundle", labelKey: "bundles" },
  { type: "connection", labelKey: "connections" },
  { type: "folder", labelKey: "folders" },
];

interface ContentToolbarProps {
  search: string;
  onSearch: (search: string) => void;
  layout: ContentLayout;
  onLayout: (layout: ContentLayout) => void;
  types: ContentType[];
  onTypes: (types: ContentType[]) => void;
  orderBy: ContentOrderBy;
  order: ContentOrder;
  onSort: (by: ContentOrderBy, dir: ContentOrder) => void;
  detailsOpen: boolean;
  onToggleDetails: () => void;
  addMenu: ReactNode;
  canAdd: boolean;
  /** The scope being searched (the active space or view), named in the search
   * field's placeholder; a bare "Search…" placeholder when unset. */
  scopeName?: string;
  /** The "you are here" trail, rendered left of the tool pills — the same row
   * the action bar takes over once something is selected. */
  breadcrumb?: ReactNode;
  /** Rendered in place of every control right of the breadcrumb — the
   * page passes the selection action bar here once something is selected,
   * so "N selected" and its actions take over exactly where layout/filter/
   * details/add normally sit. */
  actionBar?: ReactNode;
  /** Below `md`: the breadcrumb takes a row of its own above the controls,
   * and every pill drops its label (desktop keeps labels and one row). */
  mobile?: boolean;
}

export const SORT_ITEMS: {
  id: string;
  labelKey: string;
  icon: ICON_NAME;
  by: ContentOrderBy;
  dir: ContentOrder;
}[] = [
  { id: "updated", labelKey: "last_updated", icon: ICON_NAME.REFRESH, by: "updated_at", dir: "descendent" },
  {
    id: "created",
    labelKey: "last_created",
    icon: ICON_NAME.CALENDAR,
    by: "created_at",
    dir: "descendent",
  },
  { id: "name", labelKey: "name", icon: ICON_NAME.SORT_ALPHA_ASC, by: "name", dir: "ascendent" },
];

/** The feed's search pill, the active type filter under it, and the tool row
 * under that (breadcrumb, layout segments, Filter, Sort, Details, Add new).
 * Search debounces 300ms before it reaches the (server-side) `onSearch` so
 * every keystroke doesn't fire a request; everything else — filter, sort,
 * layout, details — takes effect immediately since each is a discrete click
 * rather than free text. */
const ContentToolbar = ({
  search,
  onSearch,
  layout,
  onLayout,
  types,
  onTypes,
  orderBy,
  order,
  onSort,
  detailsOpen,
  onToggleDetails,
  addMenu,
  canAdd,
  scopeName,
  breadcrumb,
  actionBar,
  mobile,
}: ContentToolbarProps) => {
  const { t } = useTranslation("common");

  const selectedSort =
    SORT_ITEMS.find((option) => option.by === orderBy && option.dir === order) ?? SORT_ITEMS[0];

  // Every type ticked is no filter at all; none ticked asks the feed for nothing.
  const filters: FilterGroup[] = [
    {
      id: "type",
      label: t("type"),
      multiple: true,
      allMeansNone: true,
      summaryChip: true,
      options: FILTER_TYPES.map(({ type, labelKey }) => ({ value: type, label: t(labelKey) })),
      value: types,
      onChange: (next) => onTypes(next as ContentType[]),
    },
  ];

  const controls = actionBar ?? (
    <Box sx={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
      <LayoutToggle value={layout} onChange={onLayout} compact={mobile} />

      <FilterMenu groups={filters} iconOnly={mobile} />

      <SortMenu
        value={selectedSort.id}
        options={SORT_ITEMS.map((option) => ({
          value: option.id,
          label: t(option.labelKey),
          icon: option.icon,
        }))}
        onChange={(id) => {
          const picked = SORT_ITEMS.find((option) => option.id === id);
          if (picked) onSort(picked.by, picked.dir);
        }}
        compact={mobile}
        label={t("sort")}
      />

      <ToolPill
        icon={ICON_NAME.INFO}
        label={t("details")}
        active={detailsOpen}
        iconOnly={mobile}
        onClick={onToggleDetails}
      />

      {canAdd && addMenu}
    </Box>
  );

  return (
    <Box>
      <Box
        sx={{
          padding: mobile ? "10px 14px 0" : "18px 40px 0",
          display: "flex",
          flexDirection: "column",
          gap: 2.5,
        }}>
        <Box sx={{ display: "flex" }}>
          <SearchField
            value={search}
            onChange={onSearch}
            debounce={300}
            placeholder={scopeName ? t("search_in", { name: scopeName }) : t("search_items")}
            fullWidth
          />
        </Box>
        <FilterChips groups={filters} />
      </Box>
      <Box
        sx={{
          padding: mobile ? "12px 14px 10px" : "20px 40px 16px",
          display: "flex",
          alignItems: "center",
          gap: mobile ? "8px" : "16px",
          flexWrap: "wrap",
        }}>
        <Box
          sx={{
            display: "flex",
            alignItems: "center",
            gap: "8px",
            flex: mobile ? "1 0 100%" : 1,
            minWidth: mobile ? 0 : 220,
          }}>
          {breadcrumb}
        </Box>
        {controls}
      </Box>
    </Box>
  );
};

export default ContentToolbar;
