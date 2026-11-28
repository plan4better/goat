/**
 * Rows of the Table widget's grouped mode, built from one aggregation-stats
 * answer per metric. A metric without a value for a group (null: every value
 * of its column is empty), or without an answer for it, stays null: its cell
 * reads "-", it sorts after the values and adds nothing to a total.
 */

export type GroupedAnswerItem = {
  grouped_value: string | null;
  grouped_secondary_value?: string | null;
  operation_value: number | null;
};

export type GroupedRow = {
  grouped_value: string;
  grouped_secondary_value?: string;
  metrics: Array<number | null>;
};

/** One row per group (or per pair of groups with a secondary column), with
 * each metric's value in the order of `answers`. */
export const groupedRowsFromAnswers = (
  answers: GroupedAnswerItem[][],
  withSecondary: boolean
): GroupedRow[] => {
  const rows = new Map<string, GroupedRow>();
  answers.forEach((items, metricIndex) => {
    items.forEach((item) => {
      const primary = String(item.grouped_value ?? "-");
      const secondary = String(item.grouped_secondary_value ?? "-");
      const key = withSecondary ? `${primary}\x00${secondary}` : primary;
      let row = rows.get(key);
      if (!row) {
        row = {
          grouped_value: primary,
          ...(withSecondary && { grouped_secondary_value: secondary }),
          metrics: new Array<number | null>(answers.length).fill(null),
        };
        rows.set(key, row);
      }
      row.metrics[metricIndex] = item.operation_value ?? null;
    });
  });
  return Array.from(rows.values());
};

/** Orders two metric values by `direction` (1 ascending, -1 descending); a
 * missing value comes last in either direction. */
export const compareMetricValues = (left: number | null, right: number | null, direction: 1 | -1): number => {
  if (left === null || right === null) {
    return left === right ? 0 : left === null ? 1 : -1;
  }
  return (left - right) * direction;
};

/** The sum of the values; null when none of them has a value. */
export const sumMetricValues = (values: Array<number | null | undefined>): number | null => {
  const present = values.filter((value): value is number => value !== null && value !== undefined);
  return present.length > 0 ? present.reduce((sum, value) => sum + value, 0) : null;
};
