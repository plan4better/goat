/**
 * 1.1 Draw a new line (01-editing-operations § 1): a line through stops
 * picked on the map in order, run both ways, on each service pattern of its
 * schedule (a service the feed has) from its first departure to its last,
 * at its headway in each time period (a field left empty, its default:
 * SCHEDULE_DEFAULTS).
 *
 * Times (decided 9 Nov 2026; automatic since 8 Dec 2026): each way runs at
 * the network's own average speed for its mode (its trips' lengths over their
 * running times, from the feed; every mode's where it has none, refused where
 * the feed times no trip), to the minute, as an extended line's new end is
 * timed; changed afterwards as any running time is (5.3). Every stop is
 * timed in proportion to its distance along the path, to the second. The way
 * back is timed alike over its own path, its trips leaving the other end at
 * the same times.
 *
 * The path is drawn as the stops are picked (decided 8 Dec 2026): a draft
 * refused for a field not filled in yet still says its paths, for the map.
 *
 * The path, each way: straight from stop to stop, or with Snap, for a line
 * on the streets (bus, trolleybus, tram), along them (routed each way, so a
 * one-way street is kept to); a route that cannot be had or detours
 * implausibly stays straight, and says so. Its trips are headed for their
 * last stop. Ids are `goat_` and 8 hex digits, none the feed uses; its
 * paths' and trips' ids follow from it.
 */
import type { SqlRunner } from "@/lib/explorer/db/types";
import type { LineSchedule, NewLineValues } from "@/lib/explorer/edit/drafts";
import { gtfsTime } from "@/lib/explorer/edit/ops/deleteLine";
import { placesOn } from "@/lib/explorer/edit/ops/extendLine";
import { metres } from "@/lib/explorer/edit/ops/geo";
import { HEADWAY_MAX, HEADWAY_MIN } from "@/lib/explorer/edit/ops/headway";
import { ROAD_MODES, type Router, plausible } from "@/lib/explorer/edit/ops/moveStop";
import type { MoveStopFacts } from "@/lib/explorer/edit/ops/moveStop";
import { cleanRouteValues, routeFieldProblems } from "@/lib/explorer/edit/ops/routes";
import type { Built, Check } from "@/lib/explorer/edit/ops/types";
import { sqlNumber, sqlText } from "@/lib/explorer/edit/sql";
import type { GtfsRowOp, GtfsValue, Touch } from "@/lib/explorer/edit/types";
import { modeOf, routeColor } from "@/lib/explorer/modes";
import { DEFAULT_SETTINGS, PERIOD_KEYS, type Period } from "@/lib/explorer/settings";

type LonLat = [number, number];

export type NewLineField = keyof NewLineValues;
export { NO_LINE_VALUES, type LineSchedule, type NewLineValues } from "@/lib/explorer/edit/drafts";

/** "HH:MM" (or "H:MM", hours past 23 for after midnight) in seconds. */
export function clockSeconds(text: string): number | null {
  const m = /^(\d{1,2}):([0-5]\d)$/.exec(text.trim());
  return m ? Number(m[1]) * 3600 + Number(m[2]) * 60 : null;
}
const minutes = (text: string): number | null => {
  const t = text.trim().replace(",", ".");
  return /^\d+(\.\d+)?$/.test(t) && Number(t) > 0 ? Number(t) : null;
};

/** A headway typed for a new line, as an explorer_field_* code: none, or
 * not minutes, or out of the service dialog's bounds (a fraction of a
 * minute would time departures seconds apart, or none apart at all). */
export function headwayProblem(text: string): "invalid_minutes" | "headway_out_of_range" | null {
  if (!text.trim()) return null;
  const m = minutes(text);
  if (m === null) return "invalid_minutes";
  return m < HEADWAY_MIN || m > HEADWAY_MAX ? "headway_out_of_range" : null;
}

/** Each field's problem, as an explorer_field_* code. */
export function newLineProblems(v: NewLineValues): Partial<Record<NewLineField, string>> {
  const named = routeFieldProblems({
    ...v,
    description: "",
    text_color: "",
  });
  const problems: Partial<Record<NewLineField, string>> = {};
  if (named.short_name) problems.short_name = named.short_name;
  if (named.long_name) problems.long_name = named.long_name;
  if (named.color) problems.color = named.color;
  // The schedule's: none yet, else its first pattern's that has one.
  const scheduled = v.schedule.length ? v.schedule.map(scheduleProblem).find(Boolean) : "missing_schedule";
  if (scheduled) problems.schedule = scheduled;
  return problems;
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/** What a new line's schedule takes where a field is left empty, as the
 * settings' fields take theirs (each shown as the field's placeholder): its
 * first and last departure, and its headway in each period, every 10
 * minutes at the peaks, 15 between, 20 early and in the evening, 30 at
 * night. */
export const SCHEDULE_DEFAULTS: {
  first: string;
  last: string;
  headways: Record<(typeof PERIOD_KEYS)[number], string>;
} = {
  first: "06:00",
  last: "22:00",
  headways: { early: "20", am_peak: "10", midday: "15", pm_peak: "10", evening: "20", night: "30" },
};

/** A pattern's schedule as it runs: each field left empty, its default. */
export function withDefaults(e: LineSchedule): LineSchedule {
  const or = (typed: string | undefined, fallback: string) => (typed?.trim() ? typed : fallback);
  return {
    ...e,
    first: or(e.first, SCHEDULE_DEFAULTS.first),
    last: or(e.last, SCHEDULE_DEFAULTS.last),
    headways: Object.fromEntries(
      PERIOD_KEYS.map((k) => [k, or(e.headways[k], SCHEDULE_DEFAULTS.headways[k])])
    ),
  };
}

/** A service pattern's problem, as an explorer_field_* code; null, none. */
export function scheduleProblem(given: LineSchedule): string | null {
  const e = withDefaults(given);
  if ("days" in e.service) {
    if (!e.service.days) return "missing_days";
    if (!DATE_RE.test(e.service.start) || !DATE_RE.test(e.service.end) || e.service.end < e.service.start)
      return "invalid_dates";
  }
  const first = clockSeconds(e.first);
  const last = clockSeconds(e.last);
  if (first === null || last === null) return "invalid_time";
  if (last < first) return "last_before_first";
  const typed = Object.values(e.headways).filter((h) => h.trim());
  if (!typed.length) return "missing_headway";
  return typed.map(headwayProblem).find(Boolean) ?? null;
}

/** A service pattern's departures from the first stop: in each period with
 * a headway, every so many minutes from its start (or the first departure)
 * up to its end (or the last), in seconds, in order. */
export function scheduleDepartures(typed: LineSchedule, periods: Period[]): number[] {
  const e = withDefaults(typed);
  const first = clockSeconds(e.first);
  const last = clockSeconds(e.last);
  if (first === null || last === null) return [];
  const out: number[] = [];
  for (const p of periods) {
    const h = minutes(e.headways[p.key] ?? "");
    // Out of bounds, none: scheduleProblem says so.
    if (!h || h < HEADWAY_MIN || h > HEADWAY_MAX) continue;
    for (let t = Math.max(first, p.start_s); t < p.end_s && t <= last; t += Math.round(h * 60)) out.push(t);
  }
  return out.sort((a, b) => a - b);
}

export interface NewLineFacts {
  route_id: string;
  line: string;
  /** Trips each way, and their total. */
  trips: number;
  per_direction: number;
  /** The paths' lengths, the way drawn and back, in metres. */
  lengths: number[];
  /** Their running times as timed, in minutes, the same ways. */
  running_min: number[];
  /** Each service pattern's trips each way, in the schedule's order. */
  per_pattern: number[];
  trip_idxs: number[];
  route_idx: number;
  paths: MoveStopFacts["paths"];
}

async function freshRouteId(db: SqlRunner, random: () => number): Promise<string> {
  for (;;) {
    const id = `goat_${Math.floor(random() * 0x100000000)
      .toString(16)
      .padStart(8, "0")}`;
    const [taken] = await db.all(`SELECT 1 FROM routes WHERE route_id = ${sqlText(id)}`);
    const [shape] = await db.all(`SELECT 1 FROM shapes_meta WHERE starts_with(shape_id, ${sqlText(id)})`);
    if (!taken && !shape) return id;
  }
}

const list = (xs: number[]) => (xs.length ? xs.map(sqlNumber).join(", ") : "NULL");

export async function newLine(
  db: SqlRunner,
  stops: number[],
  values: NewLineValues,
  /** With Snap on: the router the streets are asked of. */
  route?: Router,
  random: () => number = Math.random,
  /** The line's id, once one is drawn for it: kept while the draft changes. */
  routeId?: string,
  /** The time periods its headways are given for. */
  periods: Period[] = DEFAULT_SETTINGS.periods
): Promise<Built<NewLineFacts>> {
  const v = {
    ...values,
    ...cleanRouteValues({
      ...values,
      description: "",
      text_color: "",
    }),
  };
  const route_id = routeId ?? (await freshRouteId(db, random));
  const [{ route_idx }] = await db.all<{ route_idx: number }>(
    "SELECT CAST(COALESCE(max(route_idx) + 1, 0) AS INTEGER) AS route_idx FROM routes"
  );
  const facts: NewLineFacts = {
    route_id,
    line: v.short_name || v.long_name,
    trips: 0,
    per_direction: 0,
    lengths: [],
    trip_idxs: [],
    route_idx,
    paths: [],
    running_min: [],
    per_pattern: [],
  };
  const refuse = (code: string, field?: NewLineField): Built<NewLineFacts> => ({
    ok: false,
    refused: { code, severity: "error", ...(field ? { field } : {}) },
    facts,
    checks: [],
  });
  if (stops.length < 2) return refuse("goat_line_two_stops");
  if (stops.some((s, k) => k > 0 && s === stops[k - 1])) return refuse("goat_add_neighbour");

  const rows = await db.all<{
    stop_idx: number;
    stop_id: string;
    place: string;
    lon: number | null;
    lat: number | null;
    location_type: number;
  }>(`
    SELECT s.stop_idx, s.stop_id, COALESCE(p.name, s.name, s.stop_id) AS place,
           COALESCE(s.lon, p.lon) AS lon, COALESCE(s.lat, p.lat) AS lat,
           COALESCE(s.location_type, 0) AS location_type
    FROM stops s LEFT JOIN stops p ON p.stop_idx = s.parent_idx WHERE s.stop_idx IN (${list(stops)})`);
  const stopOf = new Map(rows.map((r) => [r.stop_idx, r]));
  for (const s of stops) {
    const r = stopOf.get(s);
    if (!r || r.location_type !== 0 || r.lon === null || r.lat === null) return refuse("goat_add_not_a_stop");
  }

  // The path each way, drawn first: the map shows it as the stops are
  // picked, the line's fields not filled in yet (refused, its paths said).
  const ways = [stops, [...stops].reverse()];
  const routed = !!route && ROAD_MODES.has(modeOf(v.route_type));
  const checks: Check[] = [];
  let unrouted = false;
  const color = routeColor(v.color || null, modeOf(v.route_type));
  const lines: LonLat[][] = [];
  for (const way of ways) {
    const wps = way.map((s): LonLat => {
      const x = stopOf.get(s);
      return [x?.lon as number, x?.lat as number];
    });
    let line: LonLat[] = wps;
    if (routed) {
      try {
        const found = await (route as Router)(wps);
        if (found && found.line.length > 1 && plausible(wps, found.line)) line = found.line;
        else unrouted = true;
      } catch {
        unrouted = true;
      }
    }
    lines.push(line);
  }
  facts.paths = lines.map((line, dir) => ({ shape_idx: -1 - dir, color, coordinates: line, drawn: [line] }));
  const problems = newLineProblems(v);
  const field = (Object.keys(problems) as NewLineField[])[0];
  if (field) return refuse(problems[field] as string, field);
  // The paths drawn stay the facts' till the line's own are made: a refusal
  // past here (no departures) keeps them on the map.
  const made: NewLineFacts["paths"] = [];
  const [agency] = await db.all<{ agency_id: string }>(
    `SELECT agency_id FROM agencies WHERE agency_idx = ${sqlNumber(v.agency_idx)}`
  );

  // Each service pattern: a service the feed has, or one made with the line
  // (its own calendar row, days of the week and a date range); and its
  // departures, period by period.
  let [{ next_service }] = await db.all<{ next_service: number }>(
    "SELECT CAST(COALESCE(max(service_idx) + 1, 0) AS INTEGER) AS next_service FROM services"
  );
  const serviceSql: string[] = [];
  const serviceGtfs: GtfsRowOp[] = [];
  const madeServices: number[] = [];
  const runs: { service_idx: number; service_id: string; departures: number[] }[] = [];
  for (const [k, e] of v.schedule.entries()) {
    const departures = scheduleDepartures(e, periods);
    if ("service_idx" in e.service) {
      const [svc] = await db.all<{ service_id: string }>(
        `SELECT service_id FROM services WHERE service_idx = ${sqlNumber(e.service.service_idx)}`
      );
      if (!svc) return refuse("missing_service", "schedule");
      runs.push({ service_idx: e.service.service_idx, service_id: svc.service_id, departures });
      continue;
    }
    const { days, start, end } = e.service;
    const service_idx = next_service++;
    const service_id = `${route_id}_s${k + 1}`;
    madeServices.push(service_idx);
    serviceSql.push(
      `INSERT INTO services (service_idx, service_id, days, start_date, end_date)
       VALUES (${service_idx}, ${sqlText(service_id)}, ${sqlNumber(days)}, DATE ${sqlText(start)}, DATE ${sqlText(end)})`
    );
    const on = (bit: number) => ((days & bit) !== 0 ? 1 : 0);
    serviceGtfs.push({
      role: "calendar",
      op: "insert",
      key: { service_id },
      values: {
        monday: on(1),
        tuesday: on(2),
        wednesday: on(4),
        thursday: on(8),
        friday: on(16),
        saturday: on(32),
        sunday: on(64),
        start_date: start.replaceAll("-", ""),
        end_date: end.replaceAll("-", ""),
      },
    });
    runs.push({ service_idx, service_id, departures });
  }
  facts.per_pattern = runs.map((r) => r.departures.length);
  const departures = runs.flatMap((r) => r.departures);
  if (!departures.length) return refuse("goat_line_no_departures", "schedule");
  // The network's average speed for its mode, in m/s; every mode's where the
  // feed times none of it.
  const speedSql = (where: string) => `
    SELECT sum(t.length_m) / sum(t.last_arr_s - t.first_dep_s) AS v
    FROM trips t JOIN routes r USING (route_idx)
    WHERE ${where} t.length_m > 0 AND t.last_arr_s > t.first_dep_s`;
  // By mode, not by route type: a feed may give its buses an extended type
  // (700, DELFI's), the panel only the basic one (3).
  const types = (
    await db.all<{ route_type: number }>(
      "SELECT DISTINCT route_type FROM routes WHERE route_type IS NOT NULL"
    )
  )
    .map((r) => r.route_type)
    .filter((k) => modeOf(k) === modeOf(v.route_type));
  const [ofMode] = types.length
    ? await db.all<{ v: number | null }>(speedSql(`r.route_type IN (${types.map(sqlNumber).join(", ")}) AND`))
    : [];
  const [ofAll] = ofMode?.v ? [ofMode] : await db.all<{ v: number | null }>(speedSql(""));
  const speed = ofAll?.v ?? null;
  if (!speed || !(speed > 0)) return refuse("goat_line_no_speed");

  let [{ shape_idx, pattern_idx, trip_idx }] = await db.all<{
    shape_idx: number;
    pattern_idx: number;
    trip_idx: number;
  }>(`
    SELECT (SELECT CAST(COALESCE(max(shape_idx) + 1, 0) AS INTEGER) FROM shapes_meta) AS shape_idx,
           (SELECT CAST(COALESCE(max(pattern_idx) + 1, 0) AS INTEGER) FROM patterns) AS pattern_idx,
           (SELECT CAST(COALESCE(max(trip_idx) + 1, 0) AS INTEGER) FROM trips) AS trip_idx`);
  const trip_lo = trip_idx;
  const r = sqlNumber(route_idx);
  // The patterns made with it first: its trips run on them.
  const sql: string[] = [...serviceSql];
  const gtfs: GtfsRowOp[] = [
    ...serviceGtfs,
    {
      role: "routes",
      op: "insert",
      key: { route_id },
      values: {
        ...(agency?.agency_id ? { agency_id: agency.agency_id } : {}),
        route_short_name: v.short_name || null,
        route_long_name: v.long_name || null,
        route_type: v.route_type,
        ...(v.color ? { route_color: v.color } : {}),
      },
    },
  ];
  const shapeIdxs: number[] = [];
  const patternIdxs: number[] = [];
  const stopTimes: string[] = [];
  const tripRows: string[] = [];

  for (const [dir, way] of ways.entries()) {
    const wps = way.map((s): LonLat => {
      const x = stopOf.get(s);
      return [x?.lon as number, x?.lat as number];
    });
    const line = lines[dir];
    const d = [0];
    for (let k = 1; k < line.length; k++) d.push(d[k - 1] + metres(line[k - 1], line[k]));
    const length = d[d.length - 1];
    const places = placesOn(line, wps);
    // The stops in order along it: a route doubling back is no reason for
    // a stop to lie before the one it follows.
    for (let k = 1; k < places.length; k++) places[k] = Math.max(places[k], places[k - 1]);
    places[places.length - 1] = length;
    // Its running time at that speed, to the minute (a minute at least).
    const running = Math.max(60, Math.round(length / speed / 60) * 60);
    facts.running_min.push(running / 60);
    facts.lengths.push(length);
    const shape_id = `${route_id}_${dir}`;
    const s = sqlNumber(shape_idx);
    shapeIdxs.push(shape_idx);
    sql.push(
      `INSERT INTO shapes_meta VALUES (${s}, ${sqlText(shape_id)}, ${sqlNumber(length)})`,
      `INSERT INTO shape_points VALUES ${line
        .map((p, k) => `(${s}, ${k}, ${sqlNumber(p[0])}, ${sqlNumber(p[1])}, ${sqlNumber(d[k])})`)
        .join(", ")}`,
      `INSERT INTO shape_route VALUES (${s}, ${r})`
    );
    gtfs.push(
      ...line.map(
        (p, k): GtfsRowOp => ({
          role: "shapes",
          op: "insert",
          key: { shape_id, shape_pt_sequence: k + 1 },
          values: { shape_pt_lat: p[1], shape_pt_lon: p[0] },
        })
      )
    );
    const pt = sqlNumber(pattern_idx);
    patternIdxs.push(pattern_idx);
    sql.push(
      `INSERT INTO patterns (pattern_idx, route_idx, stops, n_stops, n_trips, length_m)
       VALUES (${pt}, ${r}, [${list(way)}]::INTEGER[], ${way.length}, ${departures.length}, ${sqlNumber(length)})`,
      `INSERT INTO pattern_shape_stops VALUES ${places.map((x, i) => `(${pt}, ${s}, ${i}, ${sqlNumber(x)})`).join(", ")}`
    );
    // Each stop timed in proportion to its distance along the path.
    const offsets = places.map((x) => (length > 0 ? Math.round((running * x) / length) : 0));
    const headsign = stopOf.get(way[way.length - 1])?.place ?? "";
    // Every pattern's departures, numbered on along the way.
    const timed = runs.flatMap((run) => run.departures.map((dep) => ({ run, dep })));
    for (const [n, { run, dep }] of timed.entries()) {
      const trip_id = `${route_id}_${dir}_${String(n + 1).padStart(3, "0")}`;
      const t = sqlNumber(trip_idx);
      facts.trip_idxs.push(trip_idx);
      tripRows.push(
        `(${t}, ${sqlText(trip_id)}, ${r}, ${sqlNumber(run.service_idx)}, ${s}, ${dir}, ${sqlText(headsign)}, ${pt}, ${dep}, ${dep + running}, ${sqlNumber(length)}, 2)`
      );
      gtfs.push({
        role: "trips",
        op: "insert",
        key: { trip_id },
        values: {
          route_id,
          service_id: run.service_id,
          shape_id,
          direction_id: dir,
          trip_headsign: headsign,
        },
      });
      way.forEach((stop, i) => {
        const time = dep + offsets[i];
        stopTimes.push(`(${t}, ${i + 1}, ${sqlNumber(stop)}, ${time}, ${time}, NULL)`);
        const at: GtfsValue = gtfsTime(time);
        gtfs.push({
          role: "stop_times",
          op: "insert",
          key: { trip_id, stop_sequence: i + 1 },
          values: { stop_id: stopOf.get(stop)?.stop_id ?? "", arrival_time: at, departure_time: at },
        });
      });
      trip_idx++;
    }
    made.push({ shape_idx, color, coordinates: line, drawn: [line] });
    shape_idx++;
    pattern_idx++;
  }
  facts.paths = made;
  facts.per_direction = departures.length;
  facts.trips = departures.length * ways.length;
  const trip_hi = trip_idx - 1;
  sql.unshift(
    `INSERT INTO routes (route_idx, route_id, agency_idx, short_name, long_name, route_type, color, trip_lo, trip_hi)
     VALUES (${r}, ${sqlText(route_id)}, ${sqlNumber(v.agency_idx)}, ${sqlText(v.short_name || null)},
             ${sqlText(v.long_name || null)}, ${sqlNumber(v.route_type)}, ${sqlText(v.color || null)},
             ${trip_hi >= trip_lo ? trip_lo : "NULL"}, ${trip_hi >= trip_lo ? trip_hi : "NULL"})`
  );
  if (tripRows.length)
    sql.push(
      `INSERT INTO trips (trip_idx, trip_id, route_idx, service_idx, shape_idx, direction_id, headsign, pattern_idx,
                          first_dep_s, last_arr_s, length_m, length_src)
       VALUES ${tripRows.join(", ")}`,
      `INSERT INTO stop_times (trip_idx, stop_sequence, stop_idx, arrival_s, departure_s, shape_dist) VALUES ${stopTimes.join(", ")}`
    );
  if (unrouted) checks.push({ code: "goat_snap_route_failed", severity: "notice" });

  const touches: Touch[] = [
    ...(madeServices.length ? [{ table: "services", where: `service_idx IN (${list(madeServices)})` }] : []),
    { table: "routes", where: `route_idx = ${r}` },
    { table: "trips", where: `route_idx = ${r}` },
    { table: "stop_times", where: `trip_idx BETWEEN ${trip_lo} AND ${Math.max(trip_lo, trip_hi)}` },
    { table: "patterns", where: `pattern_idx IN (${list(patternIdxs)})` },
    { table: "pattern_shape_stops", where: `pattern_idx IN (${list(patternIdxs)})` },
    { table: "shapes_meta", where: `shape_idx IN (${list(shapeIdxs)})` },
    { table: "shape_points", where: `shape_idx IN (${list(shapeIdxs)})` },
    { table: "shape_route", where: `shape_idx IN (${list(shapeIdxs)})` },
  ];
  return { ok: true, facts, checks, rows: { kind: "line_new", touches, sql, gtfs, shapes: shapeIdxs } };
}
