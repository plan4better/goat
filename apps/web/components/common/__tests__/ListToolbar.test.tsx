import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import ListToolbar, {
  FilterChips,
  type FilterGroup,
  FilterMenu,
  activeFilterCount,
} from "@/components/common/ListToolbar";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const KINDS = ["wms", "wmts", "wfs"].map((value) => ({ value, label: value.toUpperCase(), count: 2 }));
const OWNERS = [
  { value: "all", label: "All" },
  { value: "mine", label: "Mine" },
  { value: "shared", label: "Shared" },
];

/** A screen holding its filters as state, as every caller does. */
const Screen = ({
  onSearch = vi.fn(),
  onSort = vi.fn(),
  initialKinds = [] as string[],
}: {
  onSearch?: (value: string) => void;
  onSort?: (value: string) => void;
  initialKinds?: string[];
}) => {
  const [search, setSearch] = useState("");
  const [owner, setOwner] = useState("all");
  const [kinds, setKinds] = useState<string[]>(initialKinds);
  const [sort, setSort] = useState("name");
  const groups: FilterGroup[] = [
    { id: "owner", label: "Owner", options: OWNERS, value: owner, neutral: "all", onChange: setOwner },
    { id: "type", label: "Type", multiple: true, options: KINDS, value: kinds, onChange: setKinds },
  ];
  return (
    <>
      <ListToolbar
        search={{
          value: search,
          onChange: (value) => {
            setSearch(value);
            onSearch(value);
          },
          placeholder: "search_connections",
        }}
        filters={groups}
        sort={{
          value: sort,
          options: [
            { value: "name", label: "Name" },
            { value: "type", label: "Type" },
          ],
          onChange: (value) => {
            setSort(value);
            onSort(value);
          },
        }}
      />
      <output data-testid="state">{JSON.stringify({ owner, kinds })}</output>
    </>
  );
};

/** A chip's own text, without the name of its remove icon. */
const chipText = (testId: string) => screen.getByTestId(testId).querySelector(".MuiChip-label")?.textContent;
const state = () => JSON.parse(screen.getByTestId("state").textContent ?? "{}");
const filterPill = () => screen.getByRole("button", { name: "filter" });
const openFilters = () => fireEvent.click(filterPill());

describe("ListToolbar", () => {
  it("searches through the shared field", () => {
    const onSearch = vi.fn();
    render(<Screen onSearch={onSearch} />);

    fireEvent.change(screen.getByRole("textbox", { name: "search_connections" }), {
      target: { value: "wms" },
    });

    expect(onSearch).toHaveBeenCalledWith("wms");
  });

  it("offers a single choice as radios and a multiple one as checkboxes, with counts", () => {
    render(<Screen />);
    openFilters();

    const owner = screen.getByRole("group", { name: "Owner" });
    expect(within(owner).getAllByRole("radio")).toHaveLength(3);
    const type = screen.getByRole("group", { name: "Type" });
    expect(within(type).getAllByRole("checkbox")).toHaveLength(3);
    expect(within(type).getAllByText("2")).toHaveLength(3);
  });

  it("applies a single choice and counts it on the pill unless it is the neutral one", () => {
    render(<Screen />);
    openFilters();
    expect(filterPill().textContent).not.toMatch(/\d/);

    fireEvent.click(screen.getByRole("radio", { name: "Mine" }));
    expect(state().owner).toBe("mine");
    expect(filterPill().textContent).toContain("1");

    fireEvent.click(screen.getByRole("radio", { name: "All" }));
    expect(filterPill().textContent).not.toMatch(/\d/);
  });

  it("ticks and unticks several choices of a multiple group, one count each", () => {
    render(<Screen />);
    openFilters();

    fireEvent.click(screen.getByRole("checkbox", { name: "WMS" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "WFS" }));
    expect(state().kinds).toEqual(["wms", "wfs"]);
    expect(filterPill().textContent).toContain("2");

    fireEvent.click(screen.getByRole("checkbox", { name: "WMS" }));
    expect(state().kinds).toEqual(["wfs"]);
  });

  it("shows each active choice as a chip under the search and removes it from there", () => {
    render(<Screen initialKinds={["wms", "wfs"]} />);
    openFilters();
    fireEvent.click(screen.getByRole("radio", { name: "Shared" }));

    expect(chipText("filter-chip-owner")).toBe("Owner: Shared");
    expect(screen.getByTestId("filter-chip-type:wms")).toBeInTheDocument();

    fireEvent.click(within(screen.getByTestId("filter-chip-type:wms")).getByTitle("clear_filter"));
    expect(state().kinds).toEqual(["wfs"]);
    expect(screen.queryByTestId("filter-chip-type:wms")).not.toBeInTheDocument();

    fireEvent.click(within(screen.getByTestId("filter-chip-owner")).getByTitle("clear_filter"));
    expect(state().owner).toBe("all");
  });

  it("clears every group at once", () => {
    render(<Screen initialKinds={["wms"]} />);
    openFilters();
    fireEvent.click(screen.getByRole("radio", { name: "Mine" }));

    fireEvent.click(screen.getByText("clear_all"));

    expect(state()).toEqual({ owner: "all", kinds: [] });
    expect(screen.queryByText("clear_all")).not.toBeInTheDocument();
  });

  it("closes the popover on Escape before the dialog around it hears the key", async () => {
    const outer = vi.fn();
    render(
      <div onKeyDown={outer}>
        <Screen />
      </div>
    );
    openFilters();
    const radio = screen.getByRole("radio", { name: "Mine" });
    radio.focus();

    fireEvent.keyDown(radio, { key: "Escape" });

    await waitFor(() => expect(screen.queryByRole("group", { name: "Owner" })).not.toBeInTheDocument());
    expect(outer).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(filterPill());

    fireEvent.keyDown(filterPill(), { key: "Escape" });
    expect(outer).toHaveBeenCalledTimes(1);
  });

  it("sorts through the shared menu", () => {
    const onSort = vi.fn();
    render(<Screen onSort={onSort} />);

    fireEvent.click(screen.getByRole("button", { name: "Name" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Type" }));

    expect(onSort).toHaveBeenCalledWith("type");
  });
});

describe("FilterMenu groups", () => {
  const many = Array.from({ length: 12 }, (_, index) => ({ value: `c${index}`, label: `Cat${index}` }));

  const Many = ({ visible, searchFrom }: { visible?: number; searchFrom?: number }) => {
    const [value, setValue] = useState<string[]>([]);
    return (
      <FilterMenu
        groups={[
          {
            id: "cats",
            label: "Categories",
            multiple: true,
            options: many,
            value,
            onChange: setValue,
            visible,
            searchFrom,
          },
        ]}
      />
    );
  };

  it("shows the first choices with the rest behind Show all", () => {
    render(<Many visible={8} />);
    openFilters();

    expect(screen.getAllByRole("checkbox")).toHaveLength(8);
    fireEvent.click(screen.getByText("show_all"));
    expect(screen.getAllByRole("checkbox")).toHaveLength(12);
    fireEvent.click(screen.getByText("show_less"));
    expect(screen.getAllByRole("checkbox")).toHaveLength(8);
  });

  it("searches the choices from the given number on, keeping ticked ones", () => {
    const { unmount } = render(<Many searchFrom={13} />);
    openFilters();
    expect(screen.queryByLabelText("catalog_filter_values")).not.toBeInTheDocument();
    unmount();

    render(<Many searchFrom={12} />);
    openFilters();
    fireEvent.click(screen.getByRole("checkbox", { name: "Cat1" }));
    fireEvent.change(screen.getByLabelText("catalog_filter_values"), { target: { value: "cat11" } });

    expect(screen.getAllByRole("checkbox").map((box) => box.closest("label")?.textContent)).toEqual([
      "Cat1",
      "Cat11",
    ]);
  });

  it("stands in for choices still loading", () => {
    render(
      <FilterMenu
        groups={[
          {
            id: "cats",
            label: "Categories",
            multiple: true,
            options: [],
            value: [],
            onChange: vi.fn(),
            loading: true,
          },
        ]}
      />
    );
    openFilters();

    expect(screen.getByText("Categories")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("uses the screen's own clear when it passes one", () => {
    const onClear = vi.fn();
    render(
      <FilterMenu
        onClear={onClear}
        groups={[
          { id: "owner", label: "Owner", options: OWNERS, value: "mine", neutral: "all", onChange: vi.fn() },
        ]}
      />
    );
    openFilters();

    fireEvent.click(screen.getByText("clear_all"));

    expect(onClear).toHaveBeenCalledTimes(1);
  });
});

describe("activeFilterCount and FilterChips", () => {
  const TYPES = ["project", "layer", "folder"].map((value) => ({ value, label: value }));

  it("counts nothing for a group whose every choice ticked means no filter", () => {
    const group: FilterGroup = {
      id: "type",
      label: "Type",
      multiple: true,
      allMeansNone: true,
      options: TYPES,
      value: ["project", "layer", "folder"],
      onChange: vi.fn(),
    };

    expect(activeFilterCount([group])).toBe(0);
    expect(activeFilterCount([{ ...group, value: ["project", "layer"] }])).toBe(2);
  });

  it("draws one summary chip for a group, naming two choices and counting the rest, and clears it", () => {
    const onChange = vi.fn();
    render(
      <FilterChips
        groups={[
          {
            id: "type",
            label: "Type",
            multiple: true,
            allMeansNone: true,
            summaryChip: true,
            options: [...TYPES, { value: "bundle", label: "bundle" }],
            value: ["project", "layer", "folder"],
            onChange,
          },
        ]}
      />
    );

    const chip = screen.getByTestId("filter-chip-type");
    expect(chipText("filter-chip-type")).toBe("Type:project, layer+1");

    fireEvent.click(within(chip).getByTitle("clear_filter"));
    // Clearing a group where every choice means none ticks them all again.
    expect(onChange).toHaveBeenCalledWith(["project", "layer", "folder", "bundle"]);
  });

  it("draws nothing while no filter is on", () => {
    const { container } = render(
      <FilterChips
        groups={[
          { id: "owner", label: "Owner", options: OWNERS, value: "all", neutral: "all", onChange: vi.fn() },
        ]}
      />
    );

    expect(container).toBeEmptyDOMElement();
  });
});
