import { fireEvent, render, screen, within } from "@testing-library/react";
import { Provider } from "react-redux";
import { describe, expect, it, vi } from "vitest";

import { makeStore } from "@/lib/store";

import type { AgencyRow, RouteRow } from "@/hooks/explorer/useExplorerData";

import { FilterChips, FilterMenu } from "@/components/common/ListToolbar";
import { useExplorerFilters } from "@/components/explorer/ExplorerFilter";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));

const route = (route_idx: number, route_type: number, agency_idx: number): RouteRow => ({
  route_idx,
  route_id: `r${route_idx}`,
  short_name: null,
  long_name: null,
  route_type,
  color: null,
  text_color: null,
  trip_lo: null,
  trip_hi: null,
  agency_idx,
  agency_id: null,
  agency: null,
});

// Two buses and a tram, run by two agencies.
const ROUTES = [route(1, 3, 10), route(2, 3, 11), route(3, 0, 11)];
const AGENCIES: AgencyRow[] = [
  { agency_idx: 10, name: "City Bus" },
  { agency_idx: 11, name: "Tram Co" },
];

const Host = () => {
  const { groups, clear } = useExplorerFilters({ routes: ROUTES, agencies: AGENCIES, stopCount: 42 });
  return (
    <>
      <FilterMenu groups={groups} onClear={clear} disablePortal={false} />
      <FilterChips groups={groups} />
    </>
  );
};

const show = () => {
  const store = makeStore();
  render(
    <Provider store={store}>
      <Host />
    </Provider>
  );
  fireEvent.click(screen.getByRole("button", { name: "filter" }));
  return store;
};

describe("Explorer filter groups", () => {
  it("offers type, route type and agency, each choice with its count", () => {
    show();

    const type = screen.getByRole("group", { name: "explorer_filter_type" });
    expect(within(type).getByText("42")).toBeInTheDocument();
    const modes = screen.getByRole("group", { name: "explorer_filter_route_type" });
    expect(
      within(modes)
        .getAllByRole("checkbox")
        .map((box) => box.closest("label")?.textContent)
    ).toEqual(["explorer_mode_bus", "explorer_mode_tram"]);
    expect(within(modes).getByText("explorer_filter_route_type_note")).toBeInTheDocument();
    const agency = screen.getByRole("group", { name: "explorer_filter_agency" });
    expect(within(agency).getAllByRole("checkbox")).toHaveLength(2);
  });

  it("stores an agency by its index, and its chip removes that one", () => {
    const store = show();

    fireEvent.click(screen.getByRole("checkbox", { name: "Tram Co" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "City Bus" }));
    expect(store.getState().explorer.filters.agencies).toEqual([11, 10]);

    fireEvent.click(within(screen.getByTestId("filter-chip-agency:11")).getByTitle("clear_filter"));
    expect(store.getState().explorer.filters.agencies).toEqual([10]);
  });

  it("clears every group in one change", () => {
    const store = show();
    fireEvent.click(screen.getByRole("checkbox", { name: "explorer_routes" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "explorer_mode_bus" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "City Bus" }));

    fireEvent.click(screen.getByText("clear_all"));

    expect(store.getState().explorer.filters).toEqual({ types: [], modes: [], agencies: [] });
  });
});
