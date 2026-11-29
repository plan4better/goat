import type { TFunction } from "i18next";

import { catalogErrorMessage } from "@/lib/api/catalog";

/** The catalog errors worded here: the `code` a catalog 400 names itself with, sent with `limit` and `count`
 * (filled in as `given`: i18next reads `count` as a plural number). */
const WORDED = new Set(["too_many_regions", "regions_too_detailed"]);

/**
 * A failed catalog request in the UI language: `catalog_error_<code>` filled
 * with the ceiling and the count for an error the catalog names, else the
 * server's own description, else the caller's generic line (`fallbackKey`).
 */
export function catalogErrorText(t: TFunction, error: unknown, locale: string, fallbackKey: string): string {
  const info = (error as { info?: { code?: unknown; limit?: unknown; count?: unknown } } | null)?.info;
  if (
    typeof info?.code === "string" &&
    WORDED.has(info.code) &&
    typeof info.limit === "number" &&
    typeof info.count === "number"
  ) {
    return t(`catalog_error_${info.code}`, {
      limit: info.limit.toLocaleString(locale),
      given: info.count.toLocaleString(locale),
      defaultValue: catalogErrorMessage(error) ?? t(fallbackKey),
    });
  }
  return catalogErrorMessage(error) ?? t(fallbackKey);
}
