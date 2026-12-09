/** How the Explorer writes its figures: times as on a timetable, money and
 * counts in the reader's language, estimates rounded. */

// Each formatter made once per language and options: making one is costly,
// and a list of patterns (a circle per weekday, a span per row) asks for
// thousands.
const dateFormats = new Map<string, Intl.DateTimeFormat>();
const numberFormats = new Map<string, Intl.NumberFormat>();
function dateFormat(locale: string, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = `${locale}|${JSON.stringify(options)}`;
  let f = dateFormats.get(key);
  if (!f) dateFormats.set(key, (f = new Intl.DateTimeFormat(locale, options)));
  return f;
}
function numberFormat(locale: string, options: Intl.NumberFormatOptions): Intl.NumberFormat {
  const key = `${locale}|${JSON.stringify(options)}`;
  let f = numberFormats.get(key);
  if (!f) numberFormats.set(key, (f = new Intl.NumberFormat(locale, options)));
  return f;
}

/** Seconds since the start of the service day as `HH:MM`; past midnight keeps
 * counting (`24:48`), as a timetable does. */
export function clock(seconds: number | null | undefined): string {
  if (seconds == null) return "–";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

/** A time of the service day as typed in the edit dialogs, `H:MM` or `H:MM:SS` (past midnight
 * up to 47:59:59), else null. */
export function timeOf(text: string): number | null {
  const m = /^(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?$/.exec(text.trim());
  if (!m) return null;
  const [h, min, sec] = [Number(m[1]), Number(m[2]), Number(m[3] ?? 0)];
  return h < 48 && min < 60 && sec < 60 ? h * 3600 + min * 60 + sec : null;
}

export function count(value: number, locale: string, digits = 0): string {
  return numberFormat(locale, { maximumFractionDigits: digits }).format(value);
}

/** A large figure in a few digits, `54.7M`: totals a year are estimates. */
export function compact(value: number, locale: string): string {
  return numberFormat(locale, { notation: "compact", maximumSignificantDigits: 3 }).format(value);
}

/** An estimate in a currency, rounded to what it can claim: `€1.58M`, `€40k`. */
export function money(value: number, locale: string, currency = "EUR"): string {
  return numberFormat(locale, {
    style: "currency",
    currency,
    notation: "compact",
    maximumSignificantDigits: 3,
  }).format(value);
}

/** A currency as it is written before or after an amount: €, $, CHF. */
export function currencySymbol(currency: string, locale: string): string {
  try {
    const parts = numberFormat(locale, {
      style: "currency",
      currency,
      currencyDisplay: "narrowSymbol",
    }).formatToParts(0);
    return parts.find((p) => p.type === "currency")?.value ?? currency;
  } catch {
    return currency;
  }
}

export function rate(value: number, locale: string, currency = "EUR"): string {
  return numberFormat(locale, {
    style: "currency",
    currency,
    minimumFractionDigits: 2,
  }).format(value);
}

/** The locale dates are written in: English as written in Europe, the day
 * before the month ("Wed 21 Oct", not "Wed, Oct 21"), as GOAT's date
 * pickers write it (en-gb); other languages as they are. */
export function dateLocale(locale: string): string {
  return locale === "en" || locale.startsWith("en-") ? "en-GB" : locale;
}

/** `[from, to]` (`YYYY-MM-DD`) as the locale writes a span of days:
 * "21 Oct 2026 to 20 Oct 2027", "6 Oct to 12 Dec 2026", `toWord` between
 * the ends. */
export function dateSpan(from: string, to: string, locale: string, toWord: string): string {
  const parts = dateFormat(dateLocale(locale), {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).formatRangeToParts(new Date(`${from}T00:00:00Z`), new Date(`${to}T00:00:00Z`));
  // The dash between the two ends said as a word ("to", "bis"): no dashes
  // in GOAT's copy.
  const end = parts.findIndex((p) => p.source === "endRange");
  return parts
    .map((p, i) =>
      // Only the dash: German's "6.–20. Okt." keeps its dot.
      i === end - 1 && p.type === "literal" && p.source === "shared"
        ? p.value.replace(/\s*[–—-]\s*/, ` ${toWord} `)
        : p.value
    )
    .join("");
}

/** `Oct 2026` (`Okt. 2026` in German). */
export function monthYear(date: string, locale: string): string {
  return dateFormat(dateLocale(locale), {
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${date}T00:00:00Z`));
}

/** `Tue 6 Oct`. */
export function shortDate(date: string, locale: string): string {
  return dateFormat(dateLocale(locale), {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  }).format(new Date(`${date}T00:00:00Z`));
}

/** `Sat, 6 Oct 2026`: shortDate with its year. */
export function shortDateYear(date: string, locale: string): string {
  return dateFormat(dateLocale(locale), {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${date}T00:00:00Z`));
}

/** `26 Nov`. */
export function dayMonth(date: string, locale: string): string {
  return dateFormat(dateLocale(locale), {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  }).format(new Date(`${date}T00:00:00Z`));
}

/** A weekday's short name, ISO numbered (1 = Monday). */
export function weekdayName(isoDay: number, locale: string, width: "short" | "narrow" = "short"): string {
  // 2024-01-01 was a Monday.
  return dateFormat(dateLocale(locale), { weekday: width, timeZone: "UTC" }).format(
    new Date(Date.UTC(2024, 0, isoDay))
  );
}

/** Weekdays as a reader says them: a run as a range ("Mon to Fri"), others
 * listed ("Mon, Wed"); null for all seven, which the caller words itself. */
export function weekdayList(days: number[], locale: string, toWord: string): string | null {
  if (days.length === 7) return null;
  const run = days.length >= 3 && days.every((d, i) => i === 0 || d === days[i - 1] + 1);
  if (run) return `${weekdayName(days[0], locale)} ${toWord} ${weekdayName(days[days.length - 1], locale)}`;
  return days.map((d) => weekdayName(d, locale)).join(", ");
}

/** A distance as a reader says it: metres to the nearest 10 under a
 * kilometre, kilometres to one decimal above. */
export function distance(m: number | null, locale: string): string | null {
  if (m === null) return null;
  return m < 1000
    ? `${count(Math.round(m / 10) * 10, locale)} m`
    : `${numberFormat(locale, { maximumFractionDigits: 1 }).format(m / 1000)} km`;
}

/** Today, as the Explorer's dates are kept (as `defaultDate` reads it). */
export function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}
