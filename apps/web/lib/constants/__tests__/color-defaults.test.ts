import { describe, expect, it } from "vitest";

import { DEFAULT_COLOR_RANGE, DEFAULT_MAP_COLOR_RANGE } from "@/lib/constants/color";
import { categoriesChartConfigSchema, pieChartConfigSchema } from "@/lib/validations/widget";

describe("default color ranges", () => {
  it("keeps Global Warming for dashboard widgets that store no color_range", () => {
    expect(DEFAULT_COLOR_RANGE.name).toBe("Global Warming");
    expect(DEFAULT_COLOR_RANGE.colors).toEqual([
      "#5A1846",
      "#900C3F",
      "#C70039",
      "#E3611C",
      "#F1920E",
      "#FFC300",
    ]);
  });

  it("gives a stored widget without a color_range the same range as before", () => {
    for (const schema of [categoriesChartConfigSchema, pieChartConfigSchema]) {
      const options = schema.shape.options.parse({}) as { color_range?: { name: string } };
      expect(options.color_range?.name).toBe("Global Warming");
    }
  });

  it("has a separate calm range for map styles", () => {
    expect(DEFAULT_MAP_COLOR_RANGE.name).toBe("Calm orange");
    expect(DEFAULT_MAP_COLOR_RANGE).not.toBe(DEFAULT_COLOR_RANGE);
  });
});
