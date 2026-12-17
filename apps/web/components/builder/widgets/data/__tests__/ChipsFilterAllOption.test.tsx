import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import ChipsFilter from "@/components/builder/widgets/data/ChipsFilter";

vi.mock("@/components/builder/widgets/data/useFilterValues", () => ({
  MAX_FILTER_VALUES: 100,
  useFilterValues: () => ({ allValues: ["nein"], isLoading: false, totalValuesCount: 1, hasMoreThanLimit: false }),
}));

const props = {
  layerId: "layer-uuid",
  fieldName: "EFH_ZFH_Gebiet",
  labelMap: [["nein", "Nur Mehrfamilienhausgebiete"]] as [string, string][],
};

describe("chips filter: the chip that clears the filter", () => {
  it("a single-select filter without a label shows only its values", () => {
    render(<ChipsFilter {...props} selectedValues={[]} onSelectedValuesChange={vi.fn()} />);
    expect(screen.queryByText("all")).toBeNull();
    expect(screen.getByText("Nur Mehrfamilienhausgebiete")).toBeTruthy();
  });

  it("with a label, a single-select filter offers it as the way back to all data", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <ChipsFilter {...props} allOptionLabel="Gesamte Kommune" selectedValues={[]} onSelectedValuesChange={onChange} />
    );
    fireEvent.click(screen.getByText("Nur Mehrfamilienhausgebiete"));
    expect(onChange).toHaveBeenLastCalledWith(["nein"]);

    rerender(
      <ChipsFilter {...props} allOptionLabel="Gesamte Kommune" selectedValues={["nein"]} onSelectedValuesChange={onChange} />
    );
    fireEvent.click(screen.getByText("Gesamte Kommune"));
    expect(onChange).toHaveBeenLastCalledWith([]);
  });
});
