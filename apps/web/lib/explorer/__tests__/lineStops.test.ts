// @vitest-environment node
import { beforeEach, describe, expect, it } from "vitest";

import { openFixtureDb } from "@/lib/explorer/__tests__/fixtureDb";
import type { SqlRunner } from "@/lib/explorer/db/types";
import {
  type LineScope,
  addScopeOptions,
  addToLine,
  cutLine,
  removeFromLine,
  removeScopeOptions,
} from "@/lib/explorer/edit/ops/lineStops";
import { EditSession } from "@/lib/explorer/edit/session";

const TABLES = {
  stops: "stop_idx",
  stop_times: "trip_idx, stop_sequence",
  trips: "trip_idx",
  patterns: "pattern_idx",
  pattern_shape_stops: "pattern_idx, shape_idx, i",
  shape_points: "shape_idx, i",
};
async function all(db: SqlRunner): Promise<string> {
  const out: Record<string, unknown> = {};
  for (const [t, order] of Object.entries(TABLES))
    out[t] = await db.all(`SELECT * FROM ${t} ORDER BY ${order}`);
  return JSON.stringify(out);
}
const idx = async (db: SqlRunner, stop_id: string) =>
  (await db.all<{ stop_idx: number }>(`SELECT stop_idx FROM stops WHERE stop_id = '${stop_id}'`))[0].stop_idx;
const calls = async (db: SqlRunner, trip_id: string) =>
  (
    await db.all<{ calls: string[] }>(`
      SELECT list(s.stop_id ORDER BY st.stop_sequence) AS calls
      FROM trips t JOIN stop_times st USING (trip_idx) JOIN stops s ON s.stop_idx = st.stop_idx
      WHERE t.trip_id = '${trip_id}'`)
  )[0].calls;

describe("3.2 remove a stop from a line", () => {
  let db: SqlRunner;
  let scope: LineScope;
  beforeEach(async () => {
    db = await openFixtureDb();
    // Line 0, its first direction shown: pattern 0 (S1..S5), with its
    // short turn (pattern 2, S1..S3); the other direction is pattern 1.
    scope = { route_idx: 0, level: "variant", pattern_idx: 0, direction: [0, 2] };
  });

  it("takes the stop off the variant's trips only, keeping the stop, and undo puts it all back", async () => {
    const before = await all(db);
    const s3 = await idx(db, "S3");
    const built = await removeFromLine(db, s3, scope);
    if (!built.ok) throw new Error(built.refused.code);
    const session = new EditSession(db);
    await session.apply({ id: "r", label: "Removed", ...built.rows });
    expect(await calls(db, "T1")).not.toContain("S3");
    // The other direction and the short turn keep calling there.
    expect(await calls(db, "T4")).toContain("S3");
    expect(await db.all(`SELECT 1 FROM stops WHERE stop_idx = ${s3}`)).toHaveLength(1);
    // The bundle keeps the stop: only stop times go.
    expect(built.rows.gtfs.every((o) => o.role !== "stops")).toBe(true);
    await session.undo();
    expect(await all(db)).toBe(before);
  });

  it("draws the path anew between the stops either side, a copy where trips not taken run it, and undo puts it back", async () => {
    const before = await all(db);
    const built = await removeFromLine(db, await idx(db, "S3"), scope);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts.paths.length).toBeGreaterThan(0);
    // The stretch S2..S4 drawn straight for T1 and T2; the short turn T4,
    // still calling at S3, keeps SH1 as it was.
    const reshape = built.rows.gtfs.find((o) => o.op === "reshape");
    expect(reshape).toMatchObject({ source: "SH1" });
    const session = new EditSession(db);
    await session.apply({ id: "r", label: "Removed", ...built.rows });
    const shapeOf = async (trip_id: string) =>
      (
        await db.all<{ shape_id: string }>(`
          SELECT m.shape_id FROM trips t JOIN shapes_meta m USING (shape_idx) WHERE t.trip_id = '${trip_id}'`)
      )[0].shape_id;
    expect(await shapeOf("T1")).toMatch(/^SH1_goat/);
    expect(await shapeOf("T4")).toBe("SH1");
    await session.undo();
    expect(await all(db)).toBe(before);
  });

  it("offers each level with the trips it takes, and says why one takes none", async () => {
    const options = await removeScopeOptions(db, scope, await idx(db, "S3"));
    const by = Object.fromEntries(options.map((o) => [o.level, o]));
    expect(by.variant.trips).toBeGreaterThan(0);
    expect(by.direction.trips).toBeGreaterThan(by.variant.trips);
    expect(by.line.trips).toBeGreaterThan(by.direction.trips);
    // S5 is not on the short turn: the variant shown there takes none.
    const short = await removeScopeOptions(db, { ...scope, pattern_idx: 2 }, await idx(db, "S5"));
    expect(short.find((o) => o.level === "variant")).toMatchObject({ trips: 0, none: "not_here" });
  });

  it("takes it off a variant calling at another platform of its station", async () => {
    const s2 = await idx(db, "S2");
    const [{ next }] = await db.all<{ next: number }>(
      "SELECT CAST(max(stop_idx) + 1 AS INTEGER) AS next FROM stops"
    );
    const [station, s2b] = [next, next + 1];
    await db.exec(`INSERT INTO stops SELECT * REPLACE (${station} AS stop_idx, 'ST2' AS stop_id, 1 AS location_type)
      FROM stops WHERE stop_idx = ${s2}`);
    await db.exec(
      `INSERT INTO stops SELECT * REPLACE (${s2b} AS stop_idx, 'S2b' AS stop_id) FROM stops WHERE stop_idx = ${s2}`
    );
    await db.exec(`UPDATE stops SET parent_idx = ${station} WHERE stop_idx IN (${s2}, ${s2b})`);
    await db.exec(`UPDATE stop_times SET stop_idx = ${s2b}
      WHERE stop_idx = ${s2} AND trip_idx IN (SELECT trip_idx FROM trips WHERE trip_id = 'T4')`);
    await db.exec(`UPDATE patterns SET stops = list_transform(stops, s -> CASE WHEN s = ${s2} THEN ${s2b} ELSE s END)
      WHERE pattern_idx = 2`);
    const built = await removeFromLine(db, s2, { ...scope, level: "direction" });
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "r", label: "Removed", ...built.rows });
    expect(Array.from(await calls(db, "T1"))).toEqual(["S1", "S3", "S4", "S5"]);
    expect(Array.from(await calls(db, "T4"))).toEqual(["S1", "S3"]);
  });

  it("previews the part of the path a first or last stop taken off cuts, as a cut does", async () => {
    const last = await removeFromLine(db, await idx(db, "S5"), scope);
    const cutEnd = await cutLine(db, await idx(db, "S4"), "end", scope);
    const first = await removeFromLine(db, await idx(db, "S1"), scope);
    const cutStart = await cutLine(db, await idx(db, "S2"), "start", scope);
    if (!last.ok || !cutEnd.ok || !first.ok || !cutStart.ok) throw new Error("refused");
    expect(last.cut?.length).toBeGreaterThan(0);
    for (const p of last.cut ?? []) expect(p.old?.replaced.length).toBeGreaterThan(0);
    expect(last.cut?.map((p) => p.old)).toEqual(cutEnd.cut?.map((p) => p.old));
    // The path's start its short turn still runs: nothing cut, so none faint.
    expect(first.cut).toEqual([]);
    expect(cutStart.cut).toEqual([]);
  });

  it("is placed where its trips call, for the edits list to show it", async () => {
    const built = await removeFromLine(db, await idx(db, "S3"), scope);
    if (!built.ok) throw new Error(built.refused.code);
    const summary = await new EditSession(db).apply({ id: "r", label: "Remove", ...built.rows });
    expect(summary.bbox).toBeDefined();
  });

  it("ends the path at the new last stop when the last one is taken off", async () => {
    const built = await removeFromLine(db, await idx(db, "S5"), scope);
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "r", label: "Remove", ...built.rows });
    const r = await reachOf(db, "T1");
    expect(r.last).toBeCloseTo(r.hi, 3);
  });

  it("refuses to leave a trip with fewer than two stops", async () => {
    // The short turn S1..S3 without two of its three stops: refused at the second.
    const first = await removeFromLine(db, await idx(db, "S3"), { ...scope, pattern_idx: 2 });
    if (!first.ok) throw new Error(first.refused.code);
    await new EditSession(db).apply({ id: "a", label: "a", ...first.rows });
    const [p] = await db.all<{ pattern_idx: number }>("SELECT pattern_idx FROM trips WHERE trip_id = 'T4'");
    const second = await removeFromLine(db, await idx(db, "S2"), { ...scope, pattern_idx: p.pattern_idx });
    expect(second.ok).toBe(false);
    if (!second.ok) expect(second.refused.code).toBe("unusable_trip");
  });
});

describe("3.1 add a stop to a line", () => {
  let db: SqlRunner;
  let scope: LineScope;
  beforeEach(async () => {
    db = await openFixtureDb();
    scope = { route_idx: 0, level: "variant", pattern_idx: 0, direction: [0, 2] };
  });
  const times = (trip_id: string) =>
    db.all<{ stop_id: string; seq: number; arr: number | null; dep: number | null }>(`
      SELECT s.stop_id, st.stop_sequence AS seq, st.arrival_s AS arr, st.departure_s AS dep
      FROM stop_times st JOIN stops s USING (stop_idx) JOIN trips t USING (trip_idx)
      WHERE t.trip_id = '${trip_id}' ORDER BY st.stop_sequence`);

  it("adds a stop off the path between two neighbours: timed automatically, the path drawn through it, undo puts it all back", async () => {
    const before = await all(db);
    const t1 = await times("T1");
    const [s2, s3, x] = [await idx(db, "S2"), await idx(db, "S3"), await idx(db, "X")];
    const built = await addToLine(db, x, s2, s3, scope);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts.off_path_m).toBeGreaterThan(15);
    expect(built.facts.paths.length).toBeGreaterThan(0);
    const session = new EditSession(db);
    await session.apply({ id: "a", label: "Added", ...built.rows });
    const after = await times("T1");
    expect(after.map((r) => r.stop_id)).toEqual(["S1", "S2", "X", "S3", "S4", "S5"]);
    // Timed between its neighbours, to the minute after the stop before;
    // every other time as it was; numbered in order.
    const added = after.find((r) => r.stop_id === "X");
    const [s2t, s3t] = [t1.find((r) => r.stop_id === "S2"), t1.find((r) => r.stop_id === "S3")];
    const from = (s2t?.dep ?? s2t?.arr) as number;
    expect(added?.arr).toBe(added?.dep);
    expect(added?.arr).toBeGreaterThanOrEqual(from);
    expect(added?.arr).toBeLessThanOrEqual((s3t?.arr ?? s3t?.dep) as number);
    expect(((added?.arr as number) - from) % 60).toBe(0);
    expect(built.facts).toMatchObject({ timing: "auto", untimed: 0 });
    expect(after.filter((r) => r.stop_id !== "X").map((r) => [r.arr, r.dep])).toEqual(
      t1.map((r) => [r.arr, r.dep])
    );
    expect(after.every((r, k) => k === 0 || r.seq > after[k - 1].seq)).toBe(true);
    // Placed on T1's path, every stop of its pattern.
    const [n] = await db.all<{ placed: number; stops: number }>(`
      SELECT CAST(count(*) AS INTEGER) AS placed,
             any_value(len((SELECT stops FROM patterns WHERE pattern_idx = t.pattern_idx))) AS stops
      FROM trips t JOIN pattern_shape_stops ps ON ps.pattern_idx = t.pattern_idx AND ps.shape_idx = t.shape_idx
      WHERE t.trip_id = 'T1'`);
    expect(n.placed).toBe(n.stops);
    // The bundle: the row inserted (room made first where needed), the path redrawn.
    const ops = built.rows.gtfs;
    expect(ops).toContainEqual(
      expect.objectContaining({
        role: "stop_times",
        op: "insert",
        values: expect.objectContaining({ stop_id: "X", arrival_time: expect.any(String) }),
      })
    );
    expect(ops.some((o) => o.op === "reshape")).toBe(true);
    expect(ops.some((o) => o.role === "stops")).toBe(false);
    await session.undo();
    expect(await all(db)).toBe(before);
  });

  it("adds it to a variant calling at another platform of the stations either side", async () => {
    // S2 and a second platform, S2b, of one station; T4 (pattern 2) calls at
    // S2b.
    const [s2, s3, x] = [await idx(db, "S2"), await idx(db, "S3"), await idx(db, "X")];
    const [{ next }] = await db.all<{ next: number }>(
      "SELECT CAST(max(stop_idx) + 1 AS INTEGER) AS next FROM stops"
    );
    const [station, s2b] = [next, next + 1];
    await db.exec(`INSERT INTO stops SELECT * REPLACE (${station} AS stop_idx, 'ST2' AS stop_id, 1 AS location_type)
      FROM stops WHERE stop_idx = ${s2}`);
    await db.exec(`INSERT INTO stops SELECT * REPLACE (${s2b} AS stop_idx, 'S2b' AS stop_id, lat + 0.0003 AS lat)
      FROM stops WHERE stop_idx = ${s2}`);
    await db.exec(`UPDATE stops SET parent_idx = ${station} WHERE stop_idx IN (${s2}, ${s2b})`);
    await db.exec(`UPDATE stop_times SET stop_idx = ${s2b}
      WHERE stop_idx = ${s2} AND trip_idx IN (SELECT trip_idx FROM trips WHERE trip_id = 'T4')`);
    await db.exec(`UPDATE patterns SET stops = list_transform(stops, s -> CASE WHEN s = ${s2} THEN ${s2b} ELSE s END)
      WHERE pattern_idx = 2`);
    const built = await addToLine(db, x, s2, s3, { ...scope, level: "direction" });
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "a", label: "Added", ...built.rows });
    expect((await times("T1")).map((r) => r.stop_id)).toEqual(["S1", "S2", "X", "S3", "S4", "S5"]);
    expect((await times("T4")).map((r) => r.stop_id)).toEqual(["S1", "S2b", "X", "S3"]);
  });

  it("leaves a variant calling at a stop of the same name outside the station", async () => {
    // S2b named as S2 and beside it, but no stop of its station: not its place.
    const [s2, s3, x] = [await idx(db, "S2"), await idx(db, "S3"), await idx(db, "X")];
    const [{ next }] = await db.all<{ next: number }>(
      "SELECT CAST(max(stop_idx) + 1 AS INTEGER) AS next FROM stops"
    );
    await db.exec(`INSERT INTO stops SELECT * REPLACE (${next} AS stop_idx, 'S2b' AS stop_id, NULL AS parent_idx)
      FROM stops WHERE stop_idx = ${s2}`);
    await db.exec(`UPDATE stop_times SET stop_idx = ${next}
      WHERE stop_idx = ${s2} AND trip_idx IN (SELECT trip_idx FROM trips WHERE trip_id = 'T4')`);
    await db.exec(`UPDATE patterns SET stops = list_transform(stops, s -> CASE WHEN s = ${s2} THEN ${next} ELSE s END)
      WHERE pattern_idx = 2`);
    const built = await addToLine(db, x, s2, s3, { ...scope, level: "direction" });
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts.trips).toBe(2);
  });

  it("places a stop lying on the path where it passes, the path as it was", async () => {
    // A stop on SH1 halfway between S2 and S3.
    const [mid] = await db.all<{ lon: number; lat: number }>(`
      WITH placed AS (SELECT i, d FROM pattern_shape_stops WHERE pattern_idx = 0 AND shape_idx = 0)
      SELECT lon, lat FROM shape_points WHERE shape_idx = 0
      ORDER BY abs(d - ((SELECT d FROM placed WHERE i = 1) + (SELECT d FROM placed WHERE i = 2)) / 2) LIMIT 1`);
    await db.exec(`INSERT INTO stops (stop_idx, stop_id, name, lat, lon, location_type)
                   VALUES (950, 'ON', 'On the line', ${mid.lat}, ${mid.lon}, 0)`);
    const built = await addToLine(db, 950, await idx(db, "S2"), await idx(db, "S3"), scope);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts.off_path_m).toBeLessThan(15);
    expect(built.rows.gtfs.some((o) => o.op === "reshape")).toBe(false);
    await new EditSession(db).apply({ id: "a", label: "Added", ...built.rows });
    expect((await times("T1")).map((r) => r.stop_id)).toEqual(["S1", "S2", "ON", "S3", "S4", "S5"]);
  });

  it("keeps a rail line's path for a stop beside its tracks, and redraws a bus's", async () => {
    // A stop 30 m off SH1 halfway between S2 and S3 (0.00027 degrees of
    // latitude): beside the track for a train, off the street for a bus.
    const [mid] = await db.all<{ lon: number; lat: number }>(`
      WITH placed AS (SELECT i, d FROM pattern_shape_stops WHERE pattern_idx = 0 AND shape_idx = 0)
      SELECT lon, lat FROM shape_points WHERE shape_idx = 0
      ORDER BY abs(d - ((SELECT d FROM placed WHERE i = 1) + (SELECT d FROM placed WHERE i = 2)) / 2) LIMIT 1`);
    await db.exec(`INSERT INTO stops (stop_idx, stop_id, name, lat, lon, location_type)
                   VALUES (950, 'BY', 'By the line', ${mid.lat + 0.00027}, ${mid.lon}, 0)`);
    const [s2, s3] = [await idx(db, "S2"), await idx(db, "S3")];
    const bus = await addToLine(db, 950, s2, s3, scope);
    if (!bus.ok) throw new Error(bus.refused.code);
    expect(bus.facts.off_path_m).toBeGreaterThan(15);
    expect(bus.facts.off_path_m).toBeLessThan(50);
    expect(bus.rows.gtfs.some((o) => o.op === "reshape")).toBe(true);
    await db.exec("UPDATE routes SET route_type = 2 WHERE route_idx = 0");
    const rail = await addToLine(db, 950, s2, s3, scope);
    if (!rail.ok) throw new Error(rail.refused.code);
    expect(rail.rows.gtfs.some((o) => o.op === "reshape")).toBe(false);
  });

  const onTheLine = async () => {
    // A stop halfway between S2 and S3, on SH1: the path runs straight
    // between them (its points are at the stops).
    const [mid] = await db.all<{ lon: number; lat: number }>(`
      SELECT avg(lon) AS lon, avg(lat) AS lat FROM stops WHERE stop_id IN ('S2', 'S3')`);
    await db.exec(`INSERT INTO stops (stop_idx, stop_id, name, lat, lon, location_type)
                   VALUES (950, 'ON', 'On the line', ${mid.lat}, ${mid.lon}, 0)`);
    return { s2: await idx(db, "S2"), s3: await idx(db, "S3") };
  };
  const between = async (trip_id: string) => {
    const t = await times(trip_id);
    const [a, x, b] = ["S2", "ON", "S3"].map((id) => t.find((r) => r.stop_id === id));
    return { from: (a?.dep ?? a?.arr) as number, at: x?.arr ?? null, to: (b?.arr ?? b?.dep) as number };
  };

  it("times a stop halfway along at half its trips' time between its neighbours, to the minute", async () => {
    const { s2, s3 } = await onTheLine();
    const built = await addToLine(db, 950, s2, s3, scope, undefined, { kind: "auto" });
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "a", label: "Added", ...built.rows });
    const { from, at, to } = await between("T1");
    // Half the time, to the minute.
    expect(Math.abs((at as number) - (from + (to - from) / 2))).toBeLessThanOrEqual(30);
    expect(built.facts.after_min?.[0]).toBe(((at as number) - from) / 60);
    // The panel's figure for the variant: what applying gave its trips.
    expect(built.facts.after_by_pattern[0]).toBe(((at as number) - from) / 60);
    // Where it splits the stretch, for the panel's hops.
    const [before, beyond] = built.facts.split_m[0];
    expect(Math.abs(before - beyond)).toBeLessThan(0.2 * (before + beyond));
  });

  it("times it the minutes asked after the stop before, and refuses more than the trips take", async () => {
    const { s2, s3 } = await onTheLine();
    const { from, to } = await between("T1");
    const manual = (after_s: number) =>
      addToLine(db, 950, s2, s3, scope, undefined, { kind: "manual", after_s });
    // Past the next stop for some trip: refused, counted.
    const tooLate = await manual(to - from + 60);
    expect(tooLate.ok).toBe(false);
    // On the field, not as a toast.
    if (!tooLate.ok)
      expect(tooLate.refused).toMatchObject({ code: "goat_insert_after_next", field: "after_s" });
    const built = await manual(60);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts).toMatchObject({ timing: "manual", after_min: [1, 1] });
    await new EditSession(db).apply({ id: "a", label: "Added", ...built.rows });
    expect((await between("T1")).at).toBe(from + 60);
  });

  it("leaves a trip untimed there where a stop either side has no time", async () => {
    const { s2, s3 } = await onTheLine();
    await db.exec(`UPDATE stop_times SET arrival_s = NULL, departure_s = NULL
                   WHERE stop_idx = ${s3} AND trip_idx = (SELECT trip_idx FROM trips WHERE trip_id = 'T1')`);
    const built = await addToLine(db, 950, s2, s3, scope);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts.untimed).toBeGreaterThanOrEqual(1);
    await new EditSession(db).apply({ id: "a", label: "Added", ...built.rows });
    expect((await between("T1")).at).toBeNull();
  });

  it("counts the other direction for the whole line, and refuses a stop as its own neighbour", async () => {
    const [s2, s3] = [await idx(db, "S2"), await idx(db, "S3")];
    const options = await addScopeOptions(db, scope, s2, s3);
    const by = Object.fromEntries(options.map((o) => [o.level, o]));
    expect(by.line.trips).toBeGreaterThan(by.direction.trips);
    const own = await addToLine(db, s2, s2, s3, scope);
    expect(own.ok).toBe(false);
    if (!own.ok) expect(own.refused.code).toBe("goat_add_neighbour");
  });
});

const reachOf = async (db: SqlRunner, trip_id: string) =>
  (
    await db.all<{ first: number; last: number; lo: number; hi: number }>(`
      SELECT (SELECT min(d) FROM shape_points WHERE shape_idx = t.shape_idx) AS first,
             (SELECT max(d) FROM shape_points WHERE shape_idx = t.shape_idx) AS last,
             (SELECT min(ps.d) FROM pattern_shape_stops ps WHERE ps.pattern_idx = t.pattern_idx AND ps.shape_idx = t.shape_idx) AS lo,
             (SELECT max(ps.d) FROM pattern_shape_stops ps WHERE ps.pattern_idx = t.pattern_idx AND ps.shape_idx = t.shape_idx) AS hi
      FROM trips t WHERE t.trip_id = '${trip_id}'`)
  )[0];

describe("1.4 cut a line back", () => {
  let db: SqlRunner;
  let scope: LineScope;
  beforeEach(async () => {
    db = await openFixtureDb();
    scope = { route_idx: 0, level: "variant", pattern_idx: 0, direction: [0, 2] };
  });

  it("ends the variant's trips at a stop, the stops past it gone from them, and undo puts it all back", async () => {
    const before = await all(db);
    const built = await cutLine(db, await idx(db, "S4"), "end", scope);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts).toMatchObject({ end: "end", dropped: 1 });
    expect(built.facts.trips).toBe(built.facts.trip_idxs.length);
    expect(built.facts.trips).toBeGreaterThan(0);
    // The part of the path cut is previewed faint.
    expect(built.cut?.length).toBeGreaterThan(0);
    for (const p of built.cut ?? []) expect(p.old?.replaced.length).toBeGreaterThan(0);
    const session = new EditSession(db);
    await session.apply({ id: "c", label: "Cut", ...built.rows });
    expect(Array.from(await calls(db, "T1"))).toEqual(["S1", "S2", "S3", "S4"]);
    // The short turn and the other direction as they were.
    expect(Array.from(await calls(db, "T4"))).toEqual(["S1", "S2", "S3"]);
    // Its last time now at S4; the stops themselves stay.
    const [t1] = await db.all<{ last: number; s4: number }>(`
      SELECT t.last_arr_s AS last, st.arrival_s AS s4 FROM trips t JOIN stop_times st USING (trip_idx)
      JOIN stops s USING (stop_idx) WHERE t.trip_id = 'T1' AND s.stop_id = 'S4'`);
    expect(t1.last).toBe(t1.s4);
    expect(await db.all("SELECT 1 FROM stops WHERE stop_id = 'S5'")).toHaveLength(1);
    // The bundle loses each trip's stop time at S5, nothing else of the stop.
    const deleted = built.rows.gtfs.filter((o) => o.role === "stop_times" && o.op === "delete");
    expect(deleted).toHaveLength(built.facts.trips);
    expect(built.rows.gtfs.every((o) => o.role !== "stops")).toBe(true);
    // Its path now ends at S4, where the furthest of its trips does: in the
    // snapshot, and for the bundle a reshape dropping its end.
    const [reach] = await db.all<{ last: number; hi: number }>(`
      SELECT (SELECT max(d) FROM shape_points WHERE shape_idx = t.shape_idx) AS last,
             (SELECT max(ps.d) FROM pattern_shape_stops ps WHERE ps.pattern_idx = t.pattern_idx AND ps.shape_idx = t.shape_idx) AS hi
      FROM trips t WHERE t.trip_id = 'T1'`);
    expect(reach.last).toBeCloseTo(reach.hi, 3);
    const reshape = built.rows.gtfs.find((o) => o.op === "reshape");
    expect(reshape).toMatchObject({ role: "shapes", stretches: [{ to: null, points: [] }] });
    await session.undo();
    expect(await all(db)).toBe(before);
  });

  it("starts them at a stop, the stops before it gone", async () => {
    const built = await cutLine(db, await idx(db, "S2"), "start", scope);
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "c", label: "Cut", ...built.rows });
    expect(Array.from(await calls(db, "T1"))).toEqual(["S2", "S3", "S4", "S5"]);
  });

  it("cuts the direction back, its variants merged where they now run the same stops", async () => {
    const before = await all(db);
    const built = await cutLine(db, await idx(db, "S2"), "end", { ...scope, level: "direction" });
    if (!built.ok) throw new Error(built.refused.code);
    const session = new EditSession(db);
    await session.apply({ id: "c", label: "Cut", ...built.rows });
    expect(Array.from(await calls(db, "T1"))).toEqual(["S1", "S2"]);
    expect(Array.from(await calls(db, "T4"))).toEqual(["S1", "S2"]);
    const [p] = await db.all<{ n: number }>(`
      SELECT CAST(count(DISTINCT pattern_idx) AS INTEGER) AS n FROM trips WHERE trip_id IN ('T1', 'T4')`);
    expect(p.n).toBe(1);
    await session.undo();
    expect(await all(db)).toBe(before);
  });

  it("ends its path where the furthest of the path's trips now ends", async () => {
    // The direction cut back at S2: every trip on the path now ends there.
    const built = await cutLine(db, await idx(db, "S2"), "end", { ...scope, level: "direction" });
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "c", label: "Cut", ...built.rows });
    const r = await reachOf(db, "T1");
    expect(r.last).toBeCloseTo(r.hi, 3);
    expect(built.rows.shapes?.length).toBeGreaterThan(0);
  });

  it("keeps a path's start that another trip on it still runs", async () => {
    // The variant started at S2: its short turn, on the same path, still
    // starts at S1.
    const built = await cutLine(db, await idx(db, "S2"), "start", scope);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.rows.gtfs.some((o) => o.op === "reshape")).toBe(false);
    await new EditSession(db).apply({ id: "c", label: "Cut", ...built.rows });
    const r = await reachOf(db, "T4");
    expect(r.first).toBeCloseTo(r.lo, 3);
  });

  it("refuses a cut that leaves one stop, cuts nothing, or ends a trip where it has no time", async () => {
    const one = await cutLine(db, await idx(db, "S1"), "end", scope);
    expect(!one.ok && one.refused.code).toBe("unusable_trip");
    const none = await cutLine(db, await idx(db, "S5"), "end", scope);
    expect(!none.ok && none.refused.code).toBe("goat_cut_nothing");
    await db.exec(`UPDATE stop_times SET arrival_s = NULL, departure_s = NULL
                   WHERE trip_idx = (SELECT trip_idx FROM trips WHERE trip_id = 'T1')
                     AND stop_idx = (SELECT stop_idx FROM stops WHERE stop_id = 'S4')`);
    const untimed = await cutLine(db, await idx(db, "S4"), "end", scope);
    expect(!untimed.ok && untimed.refused.code).toBe("missing_trip_edge");
  });
});
