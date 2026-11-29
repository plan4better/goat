import { describe, expect, it } from "vitest";

import {
  compareMetricValues,
  groupedRowsFromAnswers,
  sumMetricValues,
} from "@/components/builder/widgets/data/groupedTableRows";

describe("groupedRowsFromAnswers", () => {
  it("keeps a metric without a value as null, a count of 0 as 0", () => {
    const rows = groupedRowsFromAnswers(
      [
        [
          { grouped_value: "full", operation_value: 2 },
          { grouped_value: "empty", operation_value: 0 },
        ],
        [
          { grouped_value: "full", operation_value: 3.5 },
          { grouped_value: "empty", operation_value: null },
        ],
      ],
      false
    );

    expect(rows).toEqual([
      { grouped_value: "full", metrics: [2, 3.5] },
      { grouped_value: "empty", metrics: [0, null] },
    ]);
  });

  it("leaves a metric without an answer for a group null", () => {
    const rows = groupedRowsFromAnswers(
      [
        [
          { grouped_value: "a", operation_value: 1 },
          { grouped_value: "b", operation_value: 2 },
        ],
        [{ grouped_value: "a", operation_value: 5 }],
      ],
      false
    );

    expect(rows).toEqual([
      { grouped_value: "a", metrics: [1, 5] },
      { grouped_value: "b", metrics: [2, null] },
    ]);
  });

  it("builds one row per pair of groups with a secondary column", () => {
    const rows = groupedRowsFromAnswers(
      [
        [
          { grouped_value: "a", grouped_secondary_value: "x", operation_value: null },
          { grouped_value: "a", grouped_secondary_value: null, operation_value: 1 },
        ],
      ],
      true
    );

    expect(rows).toEqual([
      { grouped_value: "a", grouped_secondary_value: "x", metrics: [null] },
      { grouped_value: "a", grouped_secondary_value: "-", metrics: [1] },
    ]);
  });
});

describe("compareMetricValues", () => {
  it.each([1, -1] as const)("puts a missing value last in direction %i", (direction) => {
    const sorted = [null, 1, 3, null, 2].sort((a, b) => compareMetricValues(a, b, direction));

    expect(sorted).toEqual([...(direction === 1 ? [1, 2, 3] : [3, 2, 1]), null, null]);
  });
});

describe("sumMetricValues", () => {
  it("adds the values there are", () => {
    expect(sumMetricValues([1, null, 2, undefined])).toBe(3);
    expect(sumMetricValues([0, null])).toBe(0);
  });

  it("is null when no value is there", () => {
    expect(sumMetricValues([null, undefined])).toBeNull();
    expect(sumMetricValues([])).toBeNull();
  });
});
