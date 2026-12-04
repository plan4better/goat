// A number as the map's texts show it: labels, popups, the style panel and the legend share this one formatter.
import type { NumberFormatSpec } from "@/lib/style/compile/labels";

/** A number as the label shows it: the twin of the compiler's formatNumber expression. */
export function formatNumberText(n: number, format: NumberFormatSpec, locale: string): string {
  const decimals = format.decimals ?? "auto";
  if (format.percent) {
    // A percent of 1 in the reader's language ("73 %" in German), its decimals after the percent; never abbreviated.
    const percent = new Intl.NumberFormat(locale, {
      style: "percent",
      useGrouping: format.thousands_separator !== false,
      ...(typeof decimals === "number"
        ? { minimumFractionDigits: decimals, maximumFractionDigits: decimals }
        : {}),
    }).format(n);
    return `${format.prefix ?? ""}${format.always_show_sign && n > 0 ? "+" : ""}${percent}${format.suffix ?? ""}`;
  }
  let text: string;
  if (format.thousands_separator === false) {
    text = String(typeof decimals === "number" ? Math.round(n * 10 ** decimals) / 10 ** decimals : n);
  } else {
    const value = decimals === 0 ? Math.round(n) : n;
    text = new Intl.NumberFormat(
      locale,
      typeof decimals === "number" ? { minimumFractionDigits: decimals, maximumFractionDigits: decimals } : {}
    ).format(value);
  }
  if (format.abbreviate && Math.abs(n) >= 1000) {
    const [divisor, unit] = Math.abs(n) >= 1000000 ? [1000000, "M"] : [1000, "k"];
    const short = new Intl.NumberFormat(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    text = `${short.format(n / divisor)} ${unit}`;
  }
  if (format.always_show_sign && n > 0) text = `+${text}`;
  return `${format.prefix ?? ""}${text}${format.suffix ?? ""}`;
}
