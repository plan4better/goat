import type { TFunction } from "i18next";
import { describe, expect, it } from "vitest";

import { catalogErrorText } from "@/lib/catalog/errors";

/** Keys with the values filled in (not the default text), so the test sees what was filled in. */
const t = ((key: string, values?: Record<string, unknown>) => {
  if (!values) return key;
  const { defaultValue: _default, ...filled } = values;
  return `${key} ${JSON.stringify(filled)}`;
}) as unknown as TFunction;

/** The fetcher's error for a response that is not ok, with the catalog's body. */
const failed = (status: number, info?: Record<string, unknown>) =>
  Object.assign(new Error("x"), { status, info });

describe("catalogErrorText", () => {
  it("words the two region ceilings in the UI language, with the numbers in its format", () => {
    const tooMany = failed(400, {
      code: "too_many_regions",
      description: "A search takes at most…",
      limit: 100,
      count: 101,
    });
    expect(catalogErrorText(t, tooMany, "de", "fallback")).toBe(
      'catalog_error_too_many_regions {"limit":"100","given":"101"}'
    );
    const detailed = failed(400, {
      code: "regions_too_detailed",
      description: "The NUTS regions…",
      limit: 100000,
      count: 237872,
    });
    expect(catalogErrorText(t, detailed, "de", "fallback")).toBe(
      'catalog_error_regions_too_detailed {"limit":"100.000","given":"237.872"}'
    );
  });

  it("keeps the server's description for any other error, and the fallback without one", () => {
    expect(
      catalogErrorText(t, failed(503, { code: 503, description: "out of memory" }), "en", "fallback")
    ).toBe("out of memory");
    expect(
      catalogErrorText(t, failed(400, { code: "too_many_regions", description: "no numbers" }), "en", "f")
    ).toBe("no numbers");
    expect(catalogErrorText(t, failed(502), "en", "fallback")).toBe("fallback");
  });
});
