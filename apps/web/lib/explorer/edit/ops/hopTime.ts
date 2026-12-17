/**
 * 5.3 Running time between two stops (01-editing-operations § 5): the
 * minutes a line takes from one stop to the next, set for the trips the
 * scope takes (decided 8 Dec 2026). The scope is a line edit's (variant,
 * direction, line; at the whole line the other direction's run between the
 * same two stops too), all day or for the trips leaving the first stop in
 * one period (a frequency-based trip: any of its windows in it).
 *
 * - Every trip taken runs the stretch in the minutes asked, from its
 *   departure at the first stop to its arrival at the next; the stops after
 *   move by as much, so the rest of its running times stay.
 * - Set, not changed by: trips that took different times (the peak's and
 *   the evening's) all take the same.
 * - A trip with no time at either stop is let be, and counted: no time is
 *   made up where the feed gives none.
 */
import type { SqlRunner } from "@/lib/explorer/db/types";
import { gtfsTime } from "@/lib/explorer/edit/ops/deleteLine";
import { type LineScope, type ScopeLevel, samePlace, tripsBetween } from "@/lib/explorer/edit/ops/lineStops";
import type { Built } from "@/lib/explorer/edit/ops/types";
import { sqlNumber } from "@/lib/explorer/edit/sql";
import type { GtfsRowOp, Touch } from "@/lib/explorer/edit/types";

/** The bounds of a running time between two stops, in minutes. */
export const HOP_MIN = 0;
export const HOP_MAX = 240;

export interface HopTimeFacts {
  route_idx: number;
  /** The line as riders know it: its number, else its name. */
  line: string;
  level: ScopeLevel;
  from_name: string;
  to_name: string;
  /** The minutes the trips taken run it in now, fewest and most. */
  now: [number, number] | null;
  /** Trips whose times change. */
  trips: number;
  trip_idxs: number[];
  /** Trips taken with no time at either stop, let be. */
  untimed: number;
  /** From the service dialog: per group edited, a day it runs on, for the
   * Apply bar's trips and vehicles before and after. */
  days: string[];
}

const list = (xs: number[]) => (xs.length ? xs.map(sqlNumber).join(", ") : "NULL");

/** One stretch's running time: from `a` to `b`, the next stop; null: not
 * asked yet (the panel says what it is). */
export interface Hop {
  a: number;
  b: number;
  minutes: number | null;
}

export async function setHopTime(
  db: SqlRunner,
  a: number,
  b: number,
  minutes: number | null,
  scope: LineScope,
  /** Only the trips leaving `a` in it; null: all day. */
  period: { start_s: number; end_s: number } | null,
  /** From the service dialog: only the trips of these services. */
  services: number[] | null = null
): Promise<Built<HopTimeFacts>> {
  return setHopTimes(db, [{ a, b, minutes }], scope, period, services);
}

/** Several stretches at once (the service dialog's stops list), each as
 * `setHopTime` sets one, along each trip in order: a stretch further on
 * starts from where the one before it left the trip. The facts' names and
 * `now` are the first stretch's. */
export async function setHopTimes(
  db: SqlRunner,
  hops: Hop[],
  scope: LineScope,
  period: { start_s: number; end_s: number } | null,
  services: number[] | null = null
): Promise<Built<HopTimeFacts>> {
  const [{ a, b }] = hops;
  const names = await db.all<{ stop_idx: number; place: string }>(`
    SELECT s.stop_idx, COALESCE(p.name, s.name, s.stop_id) AS place
    FROM stops s LEFT JOIN stops p ON p.stop_idx = s.parent_idx WHERE s.stop_idx IN (${list([a, b])})`);
  const [route] = await db.all<{ line: string }>(`
    SELECT COALESCE(NULLIF(short_name, ''), long_name, route_id) AS line FROM routes
    WHERE route_idx = ${sqlNumber(scope.route_idx)}`);
  const facts: HopTimeFacts = {
    route_idx: scope.route_idx,
    line: route?.line ?? "",
    level: scope.level,
    from_name: names.find((n) => n.stop_idx === a)?.place ?? "",
    to_name: names.find((n) => n.stop_idx === b)?.place ?? "",
    now: null,
    trips: 0,
    trip_idxs: [],
    untimed: 0,
    days: [],
  };
  const refuse = (code: string, params?: Record<string, number>, field?: string): Built<HopTimeFacts> => ({
    ok: false,
    refused: { code, severity: "error", ...(params ? { params } : {}), ...(field ? { field } : {}) },
    facts,
    checks: [],
  });
  const bad = hops.find(
    (h) =>
      h.minutes !== null && !(Number.isInteger(h.minutes) && h.minutes >= HOP_MIN && h.minutes <= HOP_MAX)
  );
  // Said under the minutes field.
  if (bad) return refuse("goat_hop_out_of_range", { min: HOP_MIN, max: HOP_MAX }, "minutes");

  const found = [
    ...new Set((await Promise.all(hops.map((h) => tripsBetween(db, scope, scope.level, h.a, h.b)))).flat()),
  ].sort((x, y) => x - y);
  const between =
    services && found.length
      ? (
          await db.all<{ trip_idx: number }>(`
            SELECT trip_idx FROM trips
            WHERE trip_idx IN (${list(found)}) AND service_idx IN (${list(services)})`)
        ).map((r) => r.trip_idx)
      : found;
  if (!between.length) return refuse("goat_scope_empty");
  const trips = await db.all<{ trip_idx: number; trip_id: string; freq: boolean }>(`
    SELECT trip_idx, trip_id, trip_idx IN (SELECT trip_idx FROM frequencies) AS freq
    FROM trips WHERE trip_idx IN (${list(between)}) ORDER BY trip_idx`);
  const calls = await db.all<{
    trip_idx: number;
    stop_sequence: number;
    stop_idx: number;
    arrival_s: number | null;
    departure_s: number | null;
  }>(`
    SELECT trip_idx, stop_sequence, stop_idx, arrival_s, departure_s FROM stop_times
    WHERE trip_idx IN (${list(between)}) ORDER BY trip_idx, stop_sequence`);
  const callsOf = new Map<number, typeof calls>();
  for (const c of calls) callsOf.set(c.trip_idx, [...(callsOf.get(c.trip_idx) ?? []), c]);
  const windows = period
    ? new Set(
        (
          await db.all<{ trip_idx: number }>(`
            SELECT DISTINCT trip_idx FROM frequencies
            WHERE trip_idx IN (${list(between)})
              AND start_s < ${sqlNumber(period.end_s)} AND end_s > ${sqlNumber(period.start_s)}`)
        ).map((r) => r.trip_idx)
      )
    : null;
  // At the whole line, the other direction runs it from `b` to `a`.
  const eitherWay = scope.level === "line";
  // Each stretch at any stop of the places either end (samePlace).
  const asked = new Map<string, Hop>();
  for (const h of hops) {
    const [as, bs] = await Promise.all([samePlace(db, h.a), samePlace(db, h.b)]);
    for (const x of as) for (const y of bs) asked.set(`${x}-${y}`, h);
    if (eitherWay)
      for (const x of bs) for (const y of as) if (!asked.has(`${x}-${y}`)) asked.set(`${x}-${y}`, h);
  }

  const updates: { trip_id: string; trip_idx: number; seq: number; a: number | null; d: number | null }[] =
    [];
  const lasts = new Map<number, number>(); // trip_idx → new last arrival
  const runs: number[] = [];
  // Trips running any stretch asked, in the period.
  let running = 0;
  for (const t of trips) {
    const given = callsOf.get(t.trip_idx) ?? [];
    const cs = given.map((c) => ({ ...c }));
    let moved = false;
    let untimed = false;
    let ran = false;
    for (let i = 0; i + 1 < cs.length; i++) {
      const x = cs[i];
      const y = cs[i + 1];
      const hop = asked.get(`${x.stop_idx}-${y.stop_idx}`);
      if (!hop) continue;
      const minutes = hop.minutes;
      const leave = x.departure_s ?? x.arrival_s;
      const reach = y.arrival_s ?? y.departure_s;
      if (leave === null || reach === null) {
        untimed = true;
        continue;
      }
      // A period: the trips leaving the first stop in it, by the times the
      // trip has, not as a stretch before already moved them (the trip at
      // 08:50 in the peak to 09:00 keeps all its stretches asked).
      const left = given[i].departure_s ?? given[i].arrival_s ?? leave;
      if (period && (t.freq ? !windows?.has(t.trip_idx) : left < period.start_s || left >= period.end_s))
        continue;
      if (hop === hops[0]) runs.push(Math.round((reach - leave) / 60));
      ran = true;
      if (minutes === null) continue;
      const by = leave + minutes * 60 - reach;
      if (by === 0) continue;
      // The stop reached, and every one after it, by as much.
      for (let j = i + 1; j < cs.length; j++) {
        if (cs[j].arrival_s !== null) cs[j].arrival_s = (cs[j].arrival_s as number) + by;
        if (cs[j].departure_s !== null) cs[j].departure_s = (cs[j].departure_s as number) + by;
      }
      moved = true;
    }
    if (untimed) facts.untimed++;
    if (ran) running++;
    if (!moved) continue;
    const before = given;
    let last: number | null = null;
    cs.forEach((c, j) => {
      last = c.arrival_s ?? c.departure_s ?? last;
      if (c.arrival_s !== before[j].arrival_s || c.departure_s !== before[j].departure_s)
        updates.push({
          trip_id: t.trip_id,
          trip_idx: t.trip_idx,
          seq: c.stop_sequence,
          a: c.arrival_s,
          d: c.departure_s,
        });
    });
    if (last !== null) lasts.set(t.trip_idx, last);
  }
  facts.now = runs.length ? [Math.min(...runs), Math.max(...runs)] : null;
  if (!running) return refuse(facts.untimed ? "goat_hop_untimed" : "goat_hop_no_trips");
  facts.trips = lasts.size;
  facts.trip_idxs = [...lasts.keys()];
  // Nothing asked yet, or every trip already runs it so: nothing to apply.
  if (!lasts.size)
    return { ok: true, facts, checks: [], rows: { kind: "hop_time", touches: [], sql: [], gtfs: [] } };

  const value = (s: number | null) => (s === null ? "CAST(NULL AS INTEGER)" : sqlNumber(s));
  const sql = [
    `UPDATE stop_times SET arrival_s = v.a, departure_s = v.d
     FROM (VALUES ${updates.map((u) => `(${u.trip_idx}, ${u.seq}, ${value(u.a)}, ${value(u.d)})`).join(",\n")})
       v(trip_idx, stop_sequence, a, d)
     WHERE stop_times.trip_idx = v.trip_idx AND stop_times.stop_sequence = v.stop_sequence`,
    `UPDATE trips SET last_arr_s = v.last
     FROM (VALUES ${[...lasts].map(([idx, last]) => `(${idx}, ${last})`).join(", ")}) v(trip_idx, last)
     WHERE trips.trip_idx = v.trip_idx`,
  ];
  const gtfs: GtfsRowOp[] = updates.map((u) => ({
    role: "stop_times",
    op: "update",
    key: { trip_id: u.trip_id, stop_sequence: u.seq },
    values: {
      ...(u.a !== null ? { arrival_time: gtfsTime(u.a) } : {}),
      ...(u.d !== null ? { departure_time: gtfsTime(u.d) } : {}),
    },
  }));
  const all = list(facts.trip_idxs);
  const touches: Touch[] = [
    { table: "trips", where: `trip_idx IN (${all})` },
    { table: "stop_times", where: `trip_idx IN (${all})` },
  ];
  return { ok: true, facts, checks: [], rows: { kind: "hop_time", touches, sql, gtfs } };
}
