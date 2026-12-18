/**
 * A stop on a line (01-editing-operations § 3): 3.2 taken off it, for the
 * trips in scope. The scope is one of three levels, the same for every edit
 * on a line (decided 6 Nov 2026): a variant (one pattern), a direction (its
 * patterns), the whole line; not a trip, which an edit on the map never has
 * picked (9 Nov 2026). The selection sets where it
 * starts; the Apply bar's "Apply to" widens or narrows it, each level with
 * the trips it takes, one that takes none named with why.
 *
 * Taken off: the trips in scope no longer call there; the stop stays, as
 * does every other time. Their path between the stops either side of it is
 * drawn anew (decided 8 Dec 2026, replacing "the paths stay" of 6 Nov), as
 * an extension's: straight, or along the streets for a line on them
 * (reroutePath, `direct`); the way to the stop goes with it. The cascade is a stop delete's for those trips
 * (removeStops): patterns without the stop, merged where one runs the same
 * stops, a pattern only some of whose trips are in scope split; refused
 * where a trip would keep fewer than two stops, end untimed, or lose the
 * first stop its frequencies run from.
 */
import type { SqlRunner } from "@/lib/explorer/db/types";
import { STOP_CHAIN_PREFIX } from "@/lib/explorer/edit/ops/chains";
import { gtfsTime } from "@/lib/explorer/edit/ops/deleteLine";
import { type DeleteStopFacts, removeStops, tripFiguresSql } from "@/lib/explorer/edit/ops/deleteStop";
import { metres } from "@/lib/explorer/edit/ops/geo";
import {
  type MoveStopFacts,
  ROAD_MODES,
  type Router,
  moveStop,
} from "@/lib/explorer/edit/ops/moveStop";
import { reroutePath } from "@/lib/explorer/edit/ops/reroute";
import { pathsOf, withTrimmedPaths } from "@/lib/explorer/edit/ops/trimPaths";
import type { Built, ChangeRows } from "@/lib/explorer/edit/ops/types";
import { sqlNumber, sqlText } from "@/lib/explorer/edit/sql";
import type { GtfsRowOp, Touch } from "@/lib/explorer/edit/types";
import { modeOf } from "@/lib/explorer/modes";

/** How much of a line an edit on it changes, narrowest first. */
export const SCOPE_LEVELS = ["variant", "direction", "line"] as const;
export type ScopeLevel = (typeof SCOPE_LEVELS)[number];

/** Where an edit on a line was started, and how far it reaches. */
export interface LineScope {
  route_idx: number;
  level: ScopeLevel;
  /** The variant shown (the Stops tab's line). */
  pattern_idx: number;
  /** Its direction's patterns. */
  direction: number[];
}

/** A level as the Apply bar offers it: the trips it takes; none, and why. */
export interface ScopeOption {
  level: ScopeLevel;
  trips: number;
  /** Why it takes none: none of its trips call there. */
  none?: "not_here";
}

const list = (xs: number[]) => (xs.length ? xs.map(sqlNumber).join(", ") : "NULL");

/** The trips of `scope` at `level` whose pattern calls at `stop_idx`, at
 * any stop of its place (samePlace). */
async function tripsAt(
  db: SqlRunner,
  scope: LineScope,
  level: ScopeLevel,
  stop_idx: number
): Promise<number[]> {
  const patterns =
    level === "variant"
      ? `pattern_idx = ${sqlNumber(scope.pattern_idx)}`
      : level === "direction"
        ? `pattern_idx IN (${list(scope.direction)})`
        : `route_idx = ${sqlNumber(scope.route_idx)}`;
  const where = `t.pattern_idx IN (SELECT pattern_idx FROM patterns WHERE ${patterns})`;
  const place = await samePlace(db, stop_idx);
  return (
    await db.all<{ trip_idx: number }>(`
      SELECT t.trip_idx FROM trips t JOIN patterns p USING (pattern_idx)
      WHERE ${where} AND list_has_any(p.stops, [${list(place)}]) ORDER BY t.trip_idx`)
  ).map((r) => r.trip_idx);
}

/** Every level, with the trips it would take a stop off. */
export async function removeScopeOptions(
  db: SqlRunner,
  scope: LineScope,
  stop_idx: number
): Promise<ScopeOption[]> {
  return Promise.all(
    SCOPE_LEVELS.map(async (level): Promise<ScopeOption> => {
      const trips = (await tripsAt(db, scope, level, stop_idx)).length;
      return trips ? { level, trips } : { level, trips, none: "not_here" };
    })
  );
}

export interface RemoveFromLineFacts extends DeleteStopFacts {
  route_idx: number;
  /** The line as riders know it: its number, else its name. */
  line: string;
  level: ScopeLevel;
  /** The paths drawn anew between its neighbours, for the map to preview. */
  paths: MoveStopFacts["paths"];
}

/** The stops either side of a call at `place` on the trips' patterns: each
 * pair once, whichever way round (reroutePath draws both). */
async function neighbourPairs(db: SqlRunner, place: number[], trips: number[]): Promise<[number, number][]> {
  const here = new Set(place);
  const rows = await db.all<{ stops: ArrayLike<number> }>(`
    SELECT stops FROM patterns
    WHERE pattern_idx IN (SELECT pattern_idx FROM trips WHERE trip_idx IN (${list(trips)}))`);
  const pairs = new Map<string, [number, number]>();
  for (const r of rows) {
    const stops = Array.from(r.stops);
    stops.forEach((x, i) => {
      const a = stops[i - 1];
      const b = stops[i + 1];
      if (!here.has(x) || a === undefined || b === undefined || a === b) return;
      pairs.set([Math.min(a, b), Math.max(a, b)].join(","), [a, b]);
    });
  }
  return [...pairs.values()];
}

/** 3.2: `stop_idx` off the trips `scope` takes. */
export async function removeFromLine(
  db: SqlRunner,
  stop_idx: number,
  scope: LineScope,
  /** With Snap on: the router the streets are asked of. */
  route?: Router
): Promise<Built<RemoveFromLineFacts>> {
  const [stop] = await db.all<{ stop_id: string; place: string; location_type: number }>(`
    SELECT s.stop_id, COALESCE(p.name, s.name, s.stop_id) AS place, COALESCE(s.location_type, 0) AS location_type
    FROM stops s LEFT JOIN stops p ON p.stop_idx = s.parent_idx WHERE s.stop_idx = ${sqlNumber(stop_idx)}`);
  if (!stop) throw new Error(`No stop ${stop_idx}`);
  const [line] = await db.all<{ line: string }>(`
    SELECT COALESCE(NULLIF(short_name, ''), long_name, route_id) AS line FROM routes
    WHERE route_idx = ${sqlNumber(scope.route_idx)}`);
  const facts: RemoveFromLineFacts = {
    stop_id: stop.stop_id,
    name: stop.place,
    location_type: stop.location_type,
    entrances: 0,
    nodes: 0,
    platforms: 0,
    trips: 0,
    routes: [],
    patterns: 0,
    merged: 0,
    headsigns: 0,
    trip_idxs: [],
    route_idx: scope.route_idx,
    line: line?.line ?? "",
    level: scope.level,
    paths: [],
  };
  const trips = await tripsAt(db, scope, scope.level, stop_idx);
  if (!trips.length)
    return { ok: false, refused: { code: "goat_scope_empty", severity: "error" }, facts, checks: [] };
  // Its calls at any stop of its place (samePlace).
  const place = await samePlace(db, stop_idx);
  const pairs = await neighbourPairs(db, place, trips);
  const built = await removeStops(db, place, facts, trips);
  if (!built.ok) return { ...built, facts };
  const rows: ChangeRows = { ...built.rows, kind: "line_stop_remove" };
  if (!pairs.length || !db.fork) {
    const trimmed = await withTrimmedPaths(db, rows, await pathsOf(db, trips));
    return { ...built, facts, rows: trimmed.rows, cut: trimmed.cut };
  }

  // The path between its neighbours drawn anew, on the network as the
  // removal leaves it. A path drawn through the stops (no shape of the
  // feed's) is drawn anew by removeStops: passed over here.
  let redrawn = { rows, checks: built.checks };
  const fork = await db.fork();
  try {
    await fork.exec("BEGIN TRANSACTION");
    try {
      for (const statement of rows.sql) await fork.exec(statement);
      const out = { sql: [...rows.sql], gtfs: [...rows.gtfs], touches: [...rows.touches] };
      const shapes = new Set(rows.shapes ?? []);
      const checks = [...built.checks];
      for (const [a, b] of pairs) {
        const drawn = await reroutePath(fork, a, b, [], scope, route, { trips, direct: true });
        if (!drawn.ok) continue;
        for (const statement of drawn.rows.sql) await fork.exec(statement);
        out.sql.push(...drawn.rows.sql);
        out.gtfs.push(...drawn.rows.gtfs);
        out.touches.push(...drawn.rows.touches);
        for (const s of drawn.rows.shapes ?? []) shapes.add(s);
        facts.paths.push(...drawn.facts.paths);
        for (const c of drawn.checks) if (!checks.some((x) => x.code === c.code)) checks.push(c);
      }
      redrawn = { rows: { ...rows, ...out, shapes: [...shapes] }, checks };
    } finally {
      await fork.exec("ROLLBACK");
    }
  } finally {
    await fork.close();
  }
  // Its first or last stop taken off: its paths end where its trips now do.
  const trimmed = await withTrimmedPaths(db, redrawn.rows, await pathsOf(db, trips));
  return { ok: true, facts, checks: redrawn.checks, rows: trimmed.rows, cut: trimmed.cut };
}

// 3.1: a stop added to a line --------------------------------------------

/** How near a line's path a stop added to it lies on it: the path stays,
 * the stop placed where the path passes it (6 Nov 2026). For a line on the
 * streets, which Snap redraws along them; ON_TRACK_M for the others. */
export const ON_PATH_M = 15;

/** The same for a line Snap does not route (rail, ferry, cable): a station
 * stands beside its tracks, and the path drawn straight to it would lose
 * the tracks' own line between its neighbours (decided 11 Dec 2026). */
export const ON_TRACK_M = 50;

type LonLat = [number, number];

/** The patterns' condition for calling at `a` then `b` back to back (or, the
 * whole line, either way round: its other direction). */
/** The stops a line calls at as `stop_idx`'s place (decided 10 Dec 2026):
 * the stop, its station, and the station's other stops; by the stations the
 * bundle has, never by name or distance. A variant calling at another
 * platform of the stations either side runs the same stretch. */
export async function samePlace(db: SqlRunner, stop_idx: number): Promise<number[]> {
  const rows = await db.all<{ stop_idx: number }>(`
    SELECT s.stop_idx FROM stops s, (SELECT stop_idx, parent_idx FROM stops WHERE stop_idx = ${sqlNumber(stop_idx)}) me
    WHERE s.stop_idx = me.stop_idx
       OR (me.parent_idx IS NOT NULL AND s.parent_idx = me.parent_idx AND COALESCE(s.location_type, 0) = 0)
    ORDER BY 1`);
  return rows.length ? rows.map((r) => r.stop_idx) : [stop_idx];
}

function adjacent(a: number[], b: number[], eitherWay: boolean): string {
  const pair = (x: number[], y: number[]) =>
    `len(list_filter(range(1, len(p.stops)), k -> list_contains([${list(x)}], p.stops[k])
       AND list_contains([${list(y)}], p.stops[k + 1]))) > 0`;
  return eitherWay ? `(${pair(a, b)} OR ${pair(b, a)})` : pair(a, b);
}

/** The trips of `scope` at `level` that call at `a` then `b` back to back,
 * each at any stop of its place (samePlace). */
export async function tripsBetween(
  db: SqlRunner,
  scope: LineScope,
  level: ScopeLevel,
  a: number,
  b: number
): Promise<number[]> {
  const [as, bs] = await Promise.all([samePlace(db, a), samePlace(db, b)]);
  const where =
    level === "variant"
      ? `t.pattern_idx = ${sqlNumber(scope.pattern_idx)}`
      : level === "direction"
        ? `t.pattern_idx IN (${list(scope.direction)})`
        : `t.route_idx = ${sqlNumber(scope.route_idx)}`;
  return (
    await db.all<{ trip_idx: number }>(`
      SELECT t.trip_idx FROM trips t JOIN patterns p USING (pattern_idx)
      WHERE ${where} AND ${adjacent(as, bs, level === "line")} ORDER BY t.trip_idx`)
  ).map((r) => r.trip_idx);
}

/** Every level, with the trips that would call at a stop added between `a`
 * and `b`. */
export async function addScopeOptions(
  db: SqlRunner,
  scope: LineScope,
  a: number,
  b: number
): Promise<ScopeOption[]> {
  return Promise.all(
    SCOPE_LEVELS.map(async (level): Promise<ScopeOption> => {
      const trips = (await tripsBetween(db, scope, level, a, b)).length;
      return trips ? { level, trips } : { level, trips, none: "not_here" };
    })
  );
}

/** How a stop added to a line is timed (3.1), as minutes after the stop
 * before it: worked out per trip from its times at the stops either side
 * and how far along the path between them the stop lies (`auto`), or the
 * same for every trip (`manual`, `after_s`). Chosen by the planner: a trip
 * with no time at a stop either side stays untimed, nothing made up. */
export type InsertTiming = { kind: "auto" } | { kind: "manual"; after_s: number };

export interface AddToLineFacts {
  stop_id: string;
  name: string;
  route_idx: number;
  line: string;
  level: ScopeLevel;
  trips: number;
  trip_idxs: number[];
  /** Where it lies off the path, in metres (the farthest, over the paths). */
  off_path_m: number;
  /** The paths drawn anew through it, for the map to preview (a move's). */
  paths: MoveStopFacts["paths"];
  timing: InsertTiming["kind"];
  /** Trips timed at the stop, and those left untimed (no time either side). */
  timed: number;
  untimed: number;
  /** The fewest and most minutes after the stop before, over the trips
   * timed; null for none. */
  after_min: [number, number] | null;
  /** Per pattern (pattern_idx): metres along its path from the stop before
   * to the new one, and on to the stop after; as the Stops tab's hops. */
  split_m: Record<number, [number, number]>;
  /** Per pattern: the minutes after the stop before its trips are timed at,
   * the median over them (as the Stops tab's figures are); for the panel to
   * show what applying gives. */
  after_by_pattern: Record<number, number>;
}

/** Where `x` is nearest the path `pts` between `lo` and `hi` metres along it:
 * the point, how far along, how far off. */
function nearestOn(
  pts: { lon: number; lat: number; d: number }[],
  x: LonLat,
  lo: number,
  hi: number
): { at: LonLat; d: number; off: number } | null {
  const k = Math.cos((x[1] * Math.PI) / 180) * 111_320;
  const xy = (lon: number, lat: number) => [(lon - x[0]) * k, (lat - x[1]) * 110_540];
  let best: { at: LonLat; d: number; off: number } | null = null;
  for (let i = 1; i < pts.length; i++) {
    const p = pts[i - 1];
    const q = pts[i];
    if (q.d < lo || p.d > hi) continue;
    const [px, py] = xy(p.lon, p.lat);
    const [qx, qy] = xy(q.lon, q.lat);
    const len = (qx - px) ** 2 + (qy - py) ** 2;
    // Within the segment, and within the stretch between the neighbours.
    const span = q.d - p.d;
    const fLo = span > 0 ? Math.max(0, (lo - p.d) / span) : 0;
    const fHi = span > 0 ? Math.min(1, (hi - p.d) / span) : 1;
    const f = Math.max(fLo, Math.min(fHi, len > 0 ? -(px * (qx - px) + py * (qy - py)) / len : 0));
    const d = p.d + f * span;
    const at: LonLat = [p.lon + f * (q.lon - p.lon), p.lat + f * (q.lat - p.lat)];
    const off = metres(at, x);
    if (!best || off < best.off) best = { at, d, off };
  }
  return best;
}

/** 3.1: `stop_idx` added between `a` and `b` for the trips `scope` takes,
 * timed as the planner chose (`timing`, 3 Dec 2026: automatic or manual,
 * minutes after the stop before), the trips' other times kept.
 * Within ON_PATH_M of the path (ON_TRACK_M for a line not on the streets)
 * it is placed where the path passes it; else
 * the path between `a` and `b` is drawn anew through it, straight or with
 * Snap along the streets, as a stop moved there from that point is (a
 * copy where another pattern runs the stretch without it). */
export async function addToLine(
  db: SqlRunner,
  stop_idx: number,
  a: number,
  b: number,
  scope: LineScope,
  route?: Router,
  timing: InsertTiming = { kind: "auto" }
): Promise<Built<AddToLineFacts>> {
  const x = sqlNumber(stop_idx);
  const [stop] = await db.all<{
    stop_id: string;
    place: string;
    lon: number | null;
    lat: number | null;
    location_type: number;
  }>(`
    SELECT s.stop_id, COALESCE(p.name, s.name, s.stop_id) AS place, s.lon, s.lat,
           COALESCE(s.location_type, 0) AS location_type
    FROM stops s LEFT JOIN stops p ON p.stop_idx = s.parent_idx WHERE s.stop_idx = ${x}`);
  if (!stop) throw new Error(`No stop ${stop_idx}`);
  const [line] = await db.all<{ line: string; route_type: number | null }>(`
    SELECT COALESCE(NULLIF(short_name, ''), long_name, route_id) AS line, route_type FROM routes
    WHERE route_idx = ${sqlNumber(scope.route_idx)}`);
  const facts: AddToLineFacts = {
    stop_id: stop.stop_id,
    name: stop.place,
    route_idx: scope.route_idx,
    line: line?.line ?? "",
    level: scope.level,
    trips: 0,
    trip_idxs: [],
    off_path_m: 0,
    paths: [],
    timing: timing.kind,
    timed: 0,
    untimed: 0,
    after_min: null,
    split_m: {},
    after_by_pattern: {},
  };
  const refuse = (code: string, count?: number): Built<AddToLineFacts> => ({
    ok: false,
    refused: { code, severity: "error", ...(count === undefined ? {} : { params: { count } }) },
    facts,
    checks: [],
  });
  // Only a stop or platform is called at; and not as its own neighbour.
  if (stop.location_type !== 0 || stop.lon === null || stop.lat === null)
    return refuse("goat_add_not_a_stop");
  if (stop_idx === a || stop_idx === b) return refuse("goat_add_neighbour");
  const to: LonLat = [stop.lon, stop.lat];
  const trips = await tripsBetween(db, scope, scope.level, a, b);
  if (!trips.length) return refuse("goat_scope_empty");
  facts.trips = trips.length;
  facts.trip_idxs = trips;
  const tripList = list(trips);
  const eitherWay = scope.level === "line";
  // A call at `a` or `b`: at any stop of its place.
  const [atA, atB] = (await Promise.all([samePlace(db, a), samePlace(db, b)])).map((xs) => new Set(xs));
  const pair = (x: number, y: number) =>
    (atA.has(x) && atB.has(y)) || (eitherWay && atB.has(x) && atA.has(y));

  // Each pattern of those trips, the stop added after every call at `a`
  // followed by `b` (or the other way round); one only some of whose trips
  // are in scope split off, one that then runs as another of the line's
  // merged into it.
  const patterns = await db.all<{ pattern_idx: number; stops: ArrayLike<number>; n: number; going: number }>(`
    SELECT p.pattern_idx, p.stops,
           (SELECT CAST(count(*) AS INTEGER) FROM trips t WHERE t.pattern_idx = p.pattern_idx) AS n,
           (SELECT CAST(count(*) AS INTEGER) FROM trips t WHERE t.pattern_idx = p.pattern_idx AND t.trip_idx IN (${tripList})) AS going
    FROM patterns p WHERE p.pattern_idx IN (SELECT pattern_idx FROM trips WHERE trip_idx IN (${tripList}))
    ORDER BY p.pattern_idx`);
  const others = await db.all<{ pattern_idx: number; stops: ArrayLike<number> }>(`
    SELECT pattern_idx, stops FROM patterns WHERE route_idx = ${sqlNumber(scope.route_idx)}`);
  const known = new Map(others.map((p) => [Array.from(p.stops).join(","), p.pattern_idx]));
  let [{ nextPattern }] = await db.all<{ nextPattern: number }>(
    `SELECT CAST(COALESCE(max(pattern_idx) + 1, 0) AS INTEGER) AS nextPattern FROM patterns`
  );
  const sql: string[] = [];
  const touched = new Set<number>();
  /** Per pattern: where the stop goes in it (after these positions), and the
   * pattern its trips in scope run as now. */
  const changed: { pattern_idx: number; after: number[]; to: number; split: boolean }[] = [];
  for (const p of patterns) {
    const stops = Array.from(p.stops);
    const after = stops.flatMap((s, i) => (i + 1 < stops.length && pair(s, stops[i + 1]) ? [i] : []));
    if (!after.length) continue;
    const added = stops.flatMap((s, i) => (after.includes(i) ? [s, stop_idx] : [s]));
    const key = added.join(",");
    let to = known.get(key);
    const split = p.going < p.n;
    if (to === undefined) {
      to = split ? nextPattern++ : p.pattern_idx;
      known.set(key, to);
      if (split)
        sql.push(
          `INSERT INTO patterns SELECT * REPLACE (${sqlNumber(to)} AS pattern_idx, [${list(added)}]::INTEGER[] AS stops,
             ${added.length} AS n_stops) FROM patterns WHERE pattern_idx = ${sqlNumber(p.pattern_idx)}`
        );
      else
        sql.push(
          `UPDATE patterns SET stops = [${list(added)}]::INTEGER[], n_stops = ${added.length}
           WHERE pattern_idx = ${sqlNumber(p.pattern_idx)}`
        );
    }
    changed.push({ pattern_idx: p.pattern_idx, after, to, split });
    touched.add(p.pattern_idx).add(to);
  }

  const onPath = ROAD_MODES.has(modeOf(line?.route_type ?? null)) ? ON_PATH_M : ON_TRACK_M;

  // Their places on the paths their trips run: the stop where the path
  // passes nearest it between its neighbours; the stops past it one on.
  const shapes = await db.all<{ pattern_idx: number; shape_idx: number }>(`
    SELECT DISTINCT pattern_idx, shape_idx FROM trips
    WHERE trip_idx IN (${tripList}) AND shape_idx IS NOT NULL ORDER BY 1, 2`);
  const off: { pattern: number; from: LonLat }[] = [];
  let chained = false;
  // How far along the path between its neighbours the stop lies, as a share,
  // per pattern and path: what automatic timing divides the time by.
  const share = new Map<string, number>();
  for (const c of changed) {
    for (const { shape_idx } of shapes.filter((s) => s.pattern_idx === c.pattern_idx)) {
      const s = sqlNumber(shape_idx);
      const [meta] = await db.all<{ shape_id: string }>(
        `SELECT shape_id FROM shapes_meta WHERE shape_idx = ${s}`
      );
      if (meta?.shape_id.startsWith(STOP_CHAIN_PREFIX)) chained = true;
      const placed = await db.all<{ i: number; d: number }>(`
        SELECT i, d FROM pattern_shape_stops WHERE pattern_idx = ${sqlNumber(c.pattern_idx)} AND shape_idx = ${s} ORDER BY i`);
      const pts = await db.all<{ lon: number; lat: number; d: number }>(
        `SELECT lon, lat, d FROM shape_points WHERE shape_idx = ${s} ORDER BY i`
      );
      const at = (i: number) => placed.find((r) => r.i === i)?.d ?? null;
      const rows = c.after.flatMap((i) => {
        const lo = at(i);
        const hi = at(i + 1);
        if (lo === null || hi === null) return [];
        const near = nearestOn(pts, to, Math.min(lo, hi), Math.max(lo, hi));
        if (!near) return [];
        if (i === Math.min(...c.after) && hi !== lo) {
          share.set(`${c.pattern_idx}|${shape_idx}`, Math.max(0, Math.min(1, (near.d - lo) / (hi - lo))));
          facts.split_m[c.pattern_idx] ??= [Math.abs(near.d - lo), Math.abs(hi - near.d)];
        }
        facts.off_path_m = Math.max(facts.off_path_m, near.off);
        if (near.off > onPath) off.push({ pattern: c.to, from: near.at });
        return [
          `(${sqlNumber(c.to)}, ${s}, ${i + 1 + c.after.filter((k) => k < i).length}, ${sqlNumber(near.d)})`,
        ];
      });
      // The stops past each place it goes in, one on.
      const kept = placed.map(
        (r) => `(${sqlNumber(c.to)}, ${s}, ${r.i + c.after.filter((k) => k < r.i).length}, ${sqlNumber(r.d)})`
      );
      sql.push(`DELETE FROM pattern_shape_stops WHERE pattern_idx = ${sqlNumber(c.to)} AND shape_idx = ${s}`);
      if (placed.length) sql.push(`INSERT INTO pattern_shape_stops VALUES ${[...kept, ...rows].join(", ")}`);
    }
  }

  // The stop times: one at the stop, after the call at its neighbour, timed
  // as chosen and with no distance along the path (none is made up); room
  // made where the two are numbered one apart.
  const calls = await db.all<{
    trip_idx: number;
    trip_id: string;
    pattern_idx: number;
    shape_idx: number | null;
    seq: number;
    next_seq: number;
    dist: number | null;
    next_dist: number | null;
    /** The time leaving the stop before, and reaching the stop after. */
    from_s: number | null;
    to_s: number | null;
  }>(`
    SELECT trip_idx, trip_id, pattern_idx, shape_idx, seq, next_seq, dist, next_dist, from_s, to_s FROM (
      SELECT st.trip_idx, t.trip_id, t.pattern_idx, t.shape_idx, st.stop_sequence AS seq,
             st.shape_dist AS dist, st.stop_idx,
             lead(st.stop_idx) OVER w AS next_stop, lead(st.stop_sequence) OVER w AS next_seq,
             lead(st.shape_dist) OVER w AS next_dist,
             COALESCE(st.departure_s, st.arrival_s) AS from_s,
             lead(COALESCE(st.arrival_s, st.departure_s)) OVER w AS to_s
      FROM stop_times st JOIN trips t USING (trip_idx)
      WHERE st.trip_idx IN (${tripList})
      WINDOW w AS (PARTITION BY st.trip_idx ORDER BY st.stop_sequence)
    )
    WHERE (stop_idx IN (${list([...atA])}) AND next_stop IN (${list([...atB])}))
       ${eitherWay ? `OR (stop_idx IN (${list([...atB])}) AND next_stop IN (${list([...atA])}))` : ""}
    QUALIFY row_number() OVER (PARTITION BY trip_idx ORDER BY seq) = 1
    ORDER BY trip_idx`);
  // Each trip's time there: the share of its time between the stops either
  // side the stop lies along the path (straight between them where the trip
  // has no path placed), to the minute; or the minutes asked after the stop
  // before. None where either side is untimed.
  const pos = new Map(
    (
      await db.all<{ stop_idx: number; lon: number; lat: number }>(`
        SELECT s.stop_idx, coalesce(s.lon, p.lon) AS lon, coalesce(s.lat, p.lat) AS lat
        FROM stops s LEFT JOIN stops p ON p.stop_idx = s.parent_idx
        WHERE s.stop_idx IN (${list([a, b])})`)
    ).map((r) => [r.stop_idx, [r.lon, r.lat] as LonLat])
  );
  const straight = (() => {
    const [pa, pb] = [pos.get(a), pos.get(b)];
    if (!pa || !pb) return 0.5;
    const [da, db_] = [metres(pa, to), metres(to, pb)];
    return da + db_ > 0 ? da / (da + db_) : 0.5;
  })();
  const timeAt = new Map<number, number>();
  const late: number[] = [];
  for (const c of calls) {
    if (c.from_s === null || c.to_s === null) continue;
    const span = c.to_s - c.from_s;
    let after: number;
    if (timing.kind === "manual") {
      after = timing.after_s;
      if (after > span) {
        late.push(c.trip_idx);
        continue;
      }
    } else {
      // A trip running the stretch the other way round has it from b.
      const f = share.get(`${c.pattern_idx}|${c.shape_idx}`) ?? straight;
      after = Math.min(span, Math.round((span * f) / 60) * 60);
    }
    timeAt.set(c.trip_idx, c.from_s + after);
  }
  // Said on the minutes field, not as a toast: the number typed is the problem.
  if (late.length)
    return {
      ok: false,
      refused: {
        code: "goat_insert_after_next",
        severity: "error",
        params: { count: late.length },
        field: "after_s",
      },
      facts,
      checks: [],
    };
  facts.timed = timeAt.size;
  facts.untimed = calls.length - timeAt.size;
  const afters = calls.flatMap((c) =>
    timeAt.has(c.trip_idx) ? [((timeAt.get(c.trip_idx) as number) - (c.from_s as number)) / 60] : []
  );
  facts.after_min = afters.length ? [Math.min(...afters), Math.max(...afters)] : null;
  const byPattern = new Map<number, number[]>();
  for (const c of calls) {
    const t = timeAt.get(c.trip_idx);
    if (t === undefined || c.from_s === null) continue;
    byPattern.set(c.pattern_idx, [...(byPattern.get(c.pattern_idx) ?? []), (t - c.from_s) / 60]);
  }
  for (const [p, xs] of byPattern) {
    const sorted = [...xs].sort((x, y) => x - y);
    facts.after_by_pattern[p] = sorted[Math.floor((sorted.length - 1) / 2)];
  }
  const tight = calls.filter((c) => c.next_seq - c.seq < 2);
  if (tight.length) {
    const room = `CASE trip_idx ${tight.map((c) => `WHEN ${c.trip_idx} THEN ${c.seq}`).join(" ")} END`;
    const where = `trip_idx IN (${list(tight.map((c) => c.trip_idx))}) AND stop_sequence > ${room}`;
    sql.push(
      `UPDATE stop_time_extras SET stop_sequence = stop_sequence + 1 WHERE ${where}`,
      `UPDATE stop_times SET stop_sequence = stop_sequence + 1 WHERE ${where}`
    );
  }
  sql.push(
    `INSERT INTO stop_times (trip_idx, stop_sequence, stop_idx, arrival_s, departure_s, shape_dist) VALUES ${calls
      .map((c) => {
        const at = timeAt.get(c.trip_idx);
        const time = at === undefined ? "NULL" : sqlNumber(at);
        return `(${c.trip_idx}, ${c.seq + 1}, ${x}, ${time}, ${time}, NULL)`;
      })
      .join(", ")}`
  );
  const gtfs: GtfsRowOp[] = calls.flatMap((c): GtfsRowOp[] => [
    ...(c.next_seq - c.seq < 2
      ? [{ role: "stop_times" as const, op: "shift" as const, key: { trip_id: c.trip_id }, after: c.seq }]
      : []),
    {
      role: "stop_times",
      op: "insert",
      key: { trip_id: c.trip_id, stop_sequence: c.seq + 1 },
      values: {
        stop_id: stop.stop_id,
        ...(timeAt.has(c.trip_idx)
          ? {
              arrival_time: gtfsTime(timeAt.get(c.trip_idx) as number),
              departure_time: gtfsTime(timeAt.get(c.trip_idx) as number),
            }
          : {}),
      },
    },
  ]);
  // The trips onto the pattern they now run as; one left with none goes.
  for (const c of changed)
    if (c.to !== c.pattern_idx) {
      sql.push(
        `UPDATE trips SET pattern_idx = ${sqlNumber(c.to)}
         WHERE pattern_idx = ${sqlNumber(c.pattern_idx)} AND trip_idx IN (${tripList})`
      );
      if (!c.split)
        sql.push(
          `DELETE FROM pattern_shape_stops WHERE pattern_idx = ${sqlNumber(c.pattern_idx)}`,
          `DELETE FROM patterns WHERE pattern_idx = ${sqlNumber(c.pattern_idx)}`
        );
    }
  const pats = list([...touched]);
  sql.push(
    `UPDATE patterns SET
       n_trips = (SELECT CAST(count(*) AS INTEGER) FROM trips t WHERE t.pattern_idx = patterns.pattern_idx)
     WHERE pattern_idx IN (${pats})`
  );
  const touches: Touch[] = [
    { table: "stop_times", where: `trip_idx IN (${tripList})` },
    { table: "stop_time_extras", where: `trip_idx IN (${tripList})` },
    { table: "trips", where: `trip_idx IN (${tripList})` },
    { table: "patterns", where: `pattern_idx IN (${pats})` },
    { table: "pattern_shape_stops", where: `pattern_idx IN (${pats})` },
  ];
  let rows: ChangeRows = { kind: "line_stop_add", touches, sql, gtfs };

  // Off the path, or a line drawn through its stops: drawn anew through it,
  // as a stop moved there from where the path passes nearest.
  if ((off.length || chained) && db.fork) {
    const fork = await db.fork();
    try {
      await fork.exec("BEGIN TRANSACTION");
      try {
        for (const statement of sql) await fork.exec(statement);
        const only = [
          ...new Set([...off.map((o) => o.pattern), ...(chained ? changed.map((c) => c.to) : [])]),
        ];
        const moved = await moveStop(fork, stop_idx, to, route, {
          from: off[0]?.from ?? [to[0] + 0.0001, to[1]],
          only,
          stopToStop: true,
        });
        if (!moved.ok) return { ...moved, facts } as Built<AddToLineFacts>;
        facts.paths = moved.facts.paths;
        rows = {
          ...rows,
          sql: [...sql, ...moved.rows.sql],
          touches: [...touches, ...moved.rows.touches],
          // Not a move: the stop stays where it is.
          gtfs: [...gtfs, ...moved.rows.gtfs.filter((o) => o.role !== "stops")],
          shapes: moved.rows.shapes,
        };
        return { ok: true, facts, checks: moved.checks, rows };
      } finally {
        await fork.exec("ROLLBACK");
      }
    } finally {
      await fork.close();
    }
  }
  return { ok: true, facts, checks: [], rows };
}

// 1.4: a line cut back ------------------------------------------------------

/** Which way a line is cut back at a stop: it ends there, or starts there. */
export type CutEnd = "end" | "start";

export interface CutLineFacts {
  stop_id: string;
  name: string;
  route_idx: number;
  line: string;
  level: ScopeLevel;
  end: CutEnd;
  trips: number;
  trip_idxs: number[];
  /** The most stops a trip no longer calls at. */
  dropped: number;
  /** The paths the trips run, for the map to preview: kept as they are
   * (they stay), the part past the cut drawn faint. */
  paths: MoveStopFacts["paths"];
}

/** 1.4: the trips `scope` takes cut back at `stop_idx`: ending there, every
 * stop after it gone, or starting there, every stop before it. The stops
 * stay, as do the paths (a shape may run on past a trip's ends) and every
 * other time; a trip that was headed for its old end is headed for the new
 * one. Refused where a trip would keep fewer than two stops, its new end has
 * no time, or a frequency-based trip would lose the first stop its runs are
 * timed from. At its first call there, where a trip calls twice. */
export async function cutLine(
  db: SqlRunner,
  stop_idx: number,
  end: CutEnd,
  scope: LineScope
): Promise<Built<CutLineFacts>> {
  const x = sqlNumber(stop_idx);
  const [stop] = await db.all<{ stop_id: string; place: string }>(`
    SELECT s.stop_id, COALESCE(p.name, s.name, s.stop_id) AS place
    FROM stops s LEFT JOIN stops p ON p.stop_idx = s.parent_idx WHERE s.stop_idx = ${x}`);
  if (!stop) throw new Error(`No stop ${stop_idx}`);
  const [line] = await db.all<{ line: string }>(`
    SELECT COALESCE(NULLIF(short_name, ''), long_name, route_id) AS line FROM routes
    WHERE route_idx = ${sqlNumber(scope.route_idx)}`);
  const facts: CutLineFacts = {
    stop_id: stop.stop_id,
    name: stop.place,
    route_idx: scope.route_idx,
    line: line?.line ?? "",
    level: scope.level,
    end,
    trips: 0,
    trip_idxs: [],
    dropped: 0,
    paths: [],
  };
  const refuse = (code: string, count?: number): Built<CutLineFacts> => ({
    ok: false,
    refused: { code, severity: "error", ...(count === undefined ? {} : { params: { count } }) },
    facts,
    checks: [],
  });
  const trips = await tripsAt(db, scope, scope.level, stop_idx);
  // A call at any stop of its place (samePlace).
  const place = await samePlace(db, stop_idx);
  const atPlace = new Set(place);
  if (!trips.length) return refuse("goat_scope_empty");
  facts.trips = trips.length;
  facts.trip_idxs = trips;
  const tripList = list(trips);

  // Each trip's call there, what it keeps, and whether its new end is timed.
  const calls = await db.all<{
    trip_idx: number;
    trip_id: string;
    seq: number;
    kept: number;
    dropped: number;
    arr: number | null;
    dep: number | null;
    frequency: boolean;
    headsign: string | null;
    old_end: string | null;
  }>(`
    WITH c AS (
      SELECT st.trip_idx, st.stop_sequence, st.stop_idx, st.arrival_s, st.departure_s,
             COALESCE(p.name, s.name, s.stop_id) AS place
      FROM stop_times st JOIN stops s USING (stop_idx) LEFT JOIN stops p ON p.stop_idx = s.parent_idx
      WHERE st.trip_idx IN (${tripList})
    ),
    here AS (
      SELECT trip_idx, min(stop_sequence) AS seq FROM c WHERE stop_idx IN (${list(place)}) GROUP BY trip_idx
    )
    SELECT h.trip_idx, t.trip_id, h.seq,
           CAST(count(*) FILTER (WHERE ${end === "end" ? "c.stop_sequence <= h.seq" : "c.stop_sequence >= h.seq"}) AS INTEGER) AS kept,
           CAST(count(*) FILTER (WHERE ${end === "end" ? "c.stop_sequence > h.seq" : "c.stop_sequence < h.seq"}) AS INTEGER) AS dropped,
           any_value(c.arrival_s) FILTER (WHERE c.stop_sequence = h.seq) AS arr,
           any_value(c.departure_s) FILTER (WHERE c.stop_sequence = h.seq) AS dep,
           h.trip_idx IN (SELECT trip_idx FROM frequencies) AS frequency,
           t.headsign, arg_max(c.place, c.stop_sequence) AS old_end
    FROM here h JOIN c USING (trip_idx) JOIN trips t ON t.trip_idx = h.trip_idx
    GROUP BY h.trip_idx, t.trip_id, h.seq, t.headsign
    ORDER BY h.trip_idx`);
  facts.dropped = Math.max(0, ...calls.map((c) => c.dropped));
  if (!facts.dropped) return refuse("goat_cut_nothing");
  const short = calls.filter((c) => c.kept < 2);
  if (short.length) return refuse("unusable_trip", short.length);
  const untimed = calls.filter((c) => c.dropped > 0 && (end === "end" ? c.arr === null : c.dep === null));
  if (untimed.length) return refuse("missing_trip_edge", untimed.length);
  if (end === "start") {
    const frequency = calls.filter((c) => c.frequency && c.dropped > 0);
    if (frequency.length) return refuse("goat_frequency_start", frequency.length);
  }

  // The trips' patterns, cut at their first call there; one only some of
  // whose trips are in scope split off, one that then runs as another of the
  // line's merged into it.
  const patterns = await db.all<{ pattern_idx: number; stops: ArrayLike<number>; n: number; going: number }>(`
    SELECT p.pattern_idx, p.stops,
           (SELECT CAST(count(*) AS INTEGER) FROM trips t WHERE t.pattern_idx = p.pattern_idx) AS n,
           (SELECT CAST(count(*) AS INTEGER) FROM trips t WHERE t.pattern_idx = p.pattern_idx AND t.trip_idx IN (${tripList})) AS going
    FROM patterns p WHERE p.pattern_idx IN (SELECT pattern_idx FROM trips WHERE trip_idx IN (${tripList}))
    ORDER BY p.pattern_idx`);
  const others = await db.all<{ pattern_idx: number; stops: ArrayLike<number> }>(`
    SELECT pattern_idx, stops FROM patterns WHERE route_idx = ${sqlNumber(scope.route_idx)}`);
  const known = new Map(others.map((p) => [Array.from(p.stops).join(","), p.pattern_idx]));
  let [{ nextPattern }] = await db.all<{ nextPattern: number }>(
    `SELECT CAST(COALESCE(max(pattern_idx) + 1, 0) AS INTEGER) AS nextPattern FROM patterns`
  );
  const sql: string[] = [];
  const touched = new Set<number>();
  for (const p of patterns) {
    const stops = Array.from(p.stops);
    const at = stops.findIndex((s) => atPlace.has(s));
    if (at < 0) continue;
    const cut = end === "end" ? stops.slice(0, at + 1) : stops.slice(at);
    if (cut.length === stops.length) continue;
    const key = cut.join(",");
    const split = p.going < p.n;
    let to = known.get(key);
    const idx = sqlNumber(p.pattern_idx);
    if (to === undefined) {
      to = split ? nextPattern++ : p.pattern_idx;
      known.set(key, to);
      sql.push(
        split
          ? `INSERT INTO patterns SELECT * REPLACE (${sqlNumber(to)} AS pattern_idx, [${list(cut)}]::INTEGER[] AS stops,
               ${cut.length} AS n_stops) FROM patterns WHERE pattern_idx = ${idx}`
          : `UPDATE patterns SET stops = [${list(cut)}]::INTEGER[], n_stops = ${cut.length} WHERE pattern_idx = ${idx}`
      );
    }
    touched.add(p.pattern_idx).add(to);
    // Its places on the paths its trips in scope run, the cut stops left out.
    const [lo, hi] = end === "end" ? [0, at] : [at, stops.length - 1];
    const t = sqlNumber(to);
    const shapes = `(SELECT shape_idx FROM trips WHERE trip_idx IN (${tripList}) AND pattern_idx = ${idx})`;
    if (to === p.pattern_idx)
      sql.push(
        `DELETE FROM pattern_shape_stops WHERE pattern_idx = ${idx} AND (i < ${lo} OR i > ${hi})`,
        `UPDATE pattern_shape_stops SET i = i - ${lo} WHERE pattern_idx = ${idx}`
      );
    else
      sql.push(
        `INSERT INTO pattern_shape_stops SELECT ${t}, shape_idx, i - ${lo}, d FROM pattern_shape_stops
         WHERE pattern_idx = ${idx} AND i BETWEEN ${lo} AND ${hi} AND shape_idx IN ${shapes}
           AND shape_idx NOT IN (SELECT shape_idx FROM pattern_shape_stops WHERE pattern_idx = ${t})`,
        `UPDATE trips SET pattern_idx = ${t} WHERE pattern_idx = ${idx} AND trip_idx IN (${tripList})`
      );
    if (to !== p.pattern_idx && !split)
      sql.push(
        `DELETE FROM pattern_shape_stops WHERE pattern_idx = ${idx}`,
        `DELETE FROM patterns WHERE pattern_idx = ${idx}`
      );
  }

  // The stop times past the cut, and their extras.
  const cutAt = `CASE trip_idx ${calls.map((c) => `WHEN ${c.trip_idx} THEN ${c.seq}`).join(" ")} END`;
  const gone = `trip_idx IN (${tripList}) AND stop_sequence ${end === "end" ? ">" : "<"} ${cutAt}`;
  const rows = await db.all<{ trip_id: string; stop_sequence: number }>(`
    SELECT DISTINCT t.trip_id, st.trip_idx, st.stop_sequence FROM stop_times st JOIN trips t USING (trip_idx)
    WHERE ${gone.replaceAll("trip_idx", "st.trip_idx").replaceAll("stop_sequence", "st.stop_sequence")}
    ORDER BY st.trip_idx, st.stop_sequence`);
  sql.push(`DELETE FROM stop_time_extras WHERE ${gone}`, `DELETE FROM stop_times WHERE ${gone}`);
  sql.push(tripFiguresSql(tripList));
  // A trip measured along its whole path runs part of it now: from its
  // first stop's place on the path to its last's.
  sql.push(`UPDATE trips SET length_m = (
      SELECT CAST(max(d) - min(d) AS REAL) FROM pattern_shape_stops ps
      WHERE ps.pattern_idx = trips.pattern_idx AND ps.shape_idx = trips.shape_idx)
    WHERE trip_idx IN (${tripList}) AND length_src = 2`);
  const pats = list([...touched]);
  sql.push(
    `UPDATE patterns SET
       n_trips = (SELECT CAST(count(*) AS INTEGER) FROM trips t WHERE t.pattern_idx = patterns.pattern_idx),
       length_m = (SELECT CAST(median(t.length_m) AS REAL) FROM trips t WHERE t.pattern_idx = patterns.pattern_idx)
     WHERE pattern_idx IN (${pats})`
  );
  const gtfs: GtfsRowOp[] = rows.map((r) => ({
    role: "stop_times",
    op: "delete",
    key: { trip_id: r.trip_id, stop_sequence: r.stop_sequence },
  }));
  // Headed for its old end: now for the stop it ends at.
  if (end === "end")
    for (const c of calls)
      if (c.dropped > 0 && c.headsign !== null && c.headsign === c.old_end) {
        sql.push(
          `UPDATE trips SET headsign = ${sqlText(stop.place)} WHERE trip_idx = ${sqlNumber(c.trip_idx)}`
        );
        gtfs.push({
          role: "trips",
          op: "update",
          key: { trip_id: c.trip_id },
          values: { trip_headsign: stop.place },
        });
      }
  const touches: Touch[] = [
    { table: "stop_times", where: `trip_idx IN (${tripList})` },
    { table: "stop_time_extras", where: `trip_idx IN (${tripList})` },
    { table: "trips", where: `trip_idx IN (${tripList})` },
    { table: "patterns", where: `pattern_idx IN (${pats})` },
    { table: "pattern_shape_stops", where: `pattern_idx IN (${pats})` },
  ];
  // Its paths end where its trips now do.
  const trimmed = await withTrimmedPaths(
    db,
    { kind: "line_cut", touches, sql, gtfs },
    await pathsOf(db, trips)
  );
  return { ok: true, facts, checks: [], rows: trimmed.rows, cut: trimmed.cut };
}
