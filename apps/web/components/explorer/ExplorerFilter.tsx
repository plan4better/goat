/**
 * The Explorer tab's filter (board 4) as the shared toolbar's groups: type, route type and agency, each with its
 * count. Choices apply as they are ticked; the active ones are removable chips under the search.
 */
import { useTranslation } from "react-i18next";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import { agencyCounts, modeCounts } from "@/lib/explorer/filters";
import { count } from "@/lib/explorer/format";
import type { ModeKey } from "@/lib/explorer/modes";
import { type ExplorerFilters, NO_FILTERS, setExplorerFilters } from "@/lib/store/explorer/slice";

import type { AgencyRow, RouteRow } from "@/hooks/explorer/useExplorerData";
import { useAppDispatch, useAppSelector } from "@/hooks/store/ContextHooks";

import type { FilterGroup } from "@/components/common/ListToolbar";
import { StopMarker } from "@/components/explorer/StopMarker";
import { modeIcon } from "@/components/explorer/modeIcon";

interface Facets {
  routes: RouteRow[];
  agencies: AgencyRow[];
  stopCount: number | undefined;
}

/** The Explorer's filter groups and their one Clear: the three groups share one state object, so clearing is a
 * single change. */
export function useExplorerFilters({ routes, agencies, stopCount }: Facets): {
  groups: FilterGroup[];
  clear: () => void;
} {
  const { t, i18n } = useTranslation("common");
  const dispatch = useAppDispatch();
  const filters = useAppSelector((s) => s.explorer.filters);
  const lang = i18n.language;
  const set = (next: ExplorerFilters) => dispatch(setExplorerFilters(next));
  const modes = modeCounts(routes);
  const perAgency = agencyCounts(routes);
  // An agency with no routes in the list has nothing to filter to, unless it is picked already.
  const withRoutes = agencies.filter((a) => perAgency.has(a.agency_idx)).length;
  const listedAgencies = agencies.filter(
    (a) => perAgency.has(a.agency_idx) || filters.agencies.includes(a.agency_idx)
  );
  // A picked route type the routes no longer have stays listed, so it can be unpicked.
  const listedModes: [ModeKey, number][] = [
    ...modes,
    ...filters.modes
      .filter((mode) => !modes.some(([m]) => m === mode))
      .map((mode): [ModeKey, number] => [mode, 0]),
  ];

  const groups: FilterGroup[] = [
    {
      id: "type",
      label: t("explorer_filter_type"),
      multiple: true,
      options: [
        {
          value: "routes",
          label: t("explorer_routes"),
          icon: ICON_NAME.ROUTE,
          count: count(routes.length, lang),
        },
        {
          value: "stops",
          label: t("explorer_stops_stations"),
          icon: <StopMarker size={10} />,
          count: stopCount !== undefined ? count(stopCount, lang) : "…",
        },
      ],
      value: filters.types,
      onChange: (types) => set({ ...filters, types: types as ExplorerFilters["types"] }),
    },
    // A choice of one is no choice: a group shows with two or more, or while it narrows the list.
    ...(modes.length > 1 || filters.modes.length
      ? [
          {
            id: "mode",
            label: t("explorer_filter_route_type"),
            multiple: true as const,
            options: listedModes.map(([mode, n]) => ({
              value: mode,
              label: t(`explorer_mode_${mode}`),
              icon: modeIcon(mode),
              count: count(n, lang),
            })),
            note: t("explorer_filter_route_type_note"),
            value: filters.modes,
            onChange: (next: string[]) => set({ ...filters, modes: next as ModeKey[] }),
          },
        ]
      : []),
    ...(withRoutes > 1 || filters.agencies.length
      ? [
          {
            id: "agency",
            label: t("explorer_filter_agency"),
            multiple: true as const,
            options: listedAgencies.map((a) => ({
              value: String(a.agency_idx),
              label: a.name ?? "",
              icon: ICON_NAME.ORGANIZATION,
              count: count(perAgency.get(a.agency_idx) ?? 0, lang),
            })),
            value: filters.agencies.map(String),
            onChange: (next: string[]) => set({ ...filters, agencies: next.map(Number) }),
          },
        ]
      : []),
  ];

  return { groups, clear: () => set(NO_FILTERS) };
}
