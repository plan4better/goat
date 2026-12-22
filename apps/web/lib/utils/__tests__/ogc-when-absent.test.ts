import { describe, expect, it } from "vitest";

import { applyWhenAbsent, getDefaultValues, newStepConfig, resetFormValues } from "@/lib/utils/ogc-utils";

import type { OGCProcessDescription } from "@/types/map/ogc-processes";

/** A tool whose naming setting starts new steps at "original" while a saved
 * step without it runs as "legacy". */
const process = {
  inputs: {
    field_naming: {
      schema: {
        type: "string",
        default: "original",
        "x-ui": { widget_options: { when_absent: "legacy" } },
      },
    },
    carry: {
      schema: { type: "boolean", default: true, "x-ui": { widget_options: { when_absent: false } } },
    },
    distance: { schema: { type: "number", default: 5 } },
    // only a run writes it, so no expected value below holds it
    area_filters: {
      schema: {
        anyOf: [{ type: "object" }, { type: "null" }],
        default: null,
        "x-ui": { section: "output", hidden: true },
      },
    },
  },
} as unknown as OGCProcessDescription;

describe("applyWhenAbsent", () => {
  it("shows a stored empty config as an old step, like the runner reads it", () => {
    const defaults = getDefaultValues(process);
    expect(applyWhenAbsent(process, defaults, {})).toEqual({
      field_naming: "legacy",
      carry: false,
      distance: 5,
    });
    expect(applyWhenAbsent(process, defaults, undefined)).toEqual(defaults);
  });

  it("stores the when_absent settings in a new step's config", () => {
    const config = newStepConfig(process);
    expect(config).toEqual({ field_naming: "original", carry: true });
    // and the editor then shows what is stored
    expect(applyWhenAbsent(process, getDefaultValues(process, config), config)).toMatchObject(config);
  });

  it("keeps an old step on the old behaviour when a form reset field changes", () => {
    const config = { distance: 9 };
    const current = applyWhenAbsent(process, getDefaultValues(process, config), config);
    const reset = resetFormValues(process, "distance", 3, current, config);
    expect(reset).toEqual({ field_naming: "legacy", carry: false, distance: 3 });
    // also after the first edit stored the values in the config
    const stored = { ...current };
    expect(resetFormValues(process, "distance", 3, current, stored).carry).toBe(false);
  });

  it("keeps a saved step without the setting on the old behaviour", () => {
    const config = { distance: 9 };
    const values = applyWhenAbsent(process, getDefaultValues(process, config), config);
    expect(values).toEqual({ field_naming: "legacy", carry: false, distance: 9 });
  });

  it("leaves a setting the saved step has", () => {
    const config = { field_naming: "original", distance: 9 };
    const values = applyWhenAbsent(process, getDefaultValues(process, config), config);
    expect(values.field_naming).toBe("original");
    expect(values.carry).toBe(false);
  });
});
