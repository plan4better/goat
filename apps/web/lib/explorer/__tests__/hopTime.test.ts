// @vitest-environment node
import { beforeEach, describe, expect, it } from "vitest";

import { openFixtureDb } from "@/lib/explorer/__tests__/fixtureDb";
import type { SqlRunner } from "@/lib/explorer/db/types";
import { setHopTime, setHopTimes } from "@/lib/explorer/edit/ops/hopTime";
import type { LineScope } from "@/lib/explorer/edit/ops/lineStops";
import { EditSession } from "@/lib/explorer/edit/session";

const TABLES = { trips: "trip_idx", stop_times: "trip_idx, stop_sequence" };
async function all(db: SqlRunner): Promise<string> {
  const out: Record<string, unknown> = {};
  for (const [t, order] of Object.entries(TABLES))
    out[t] = await db.all(`SELECT * FROM ${t} ORDER BY ${order}`);
  return JSON.stringify(out);
}
const idx = async (db: SqlRunner, stop_id: string) =>
  (await db.all<{ stop_idx: number }>(`SELECT stop_idx FROM stops WHERE stop_id = '${stop_id}'`))[0].stop_idx;
const times = async (db: SqlRunner, trip_id: string) =>
  db.all<{ stop_id: string; arr: number | null; dep: number | null }>(`
    SELECT s.stop_id, st.arrival_s AS arr, st.departure_s AS dep
    FROM trips t JOIN stop_times st USING (trip_idx) JOIN stops s ON s.stop_idx = st.stop_idx
    WHERE t.trip_id = '${trip_id}' ORDER BY st.stop_sequence`);
const at = (hh: number, mm: number) => hh * 3600 + mm * 60;

describe("5.3 running time between two stops", () => {
  let db: SqlRunner;
  // Line 0's first direction: pattern 0 (S1..S5, T1 and T2) and its short
  // turn (pattern 2, S1..S3, T4).
  const scope: LineScope = { route_idx: 0, level: "variant", pattern_idx: 0, direction: [0, 2] };
  beforeEach(async () => {
    db = await openFixtureDb();
  });

  it("runs the stretch in the minutes asked, the stops after moved by as much, and undo puts it back", async () => {
    const before = await all(db);
    const was = await times(db, "T1");
    const short = await times(db, "T4");
    const [s2, s3] = [await idx(db, "S2"), await idx(db, "S3")];
    const built = await setHopTime(db, s2, s3, 5, scope, null);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts).toMatchObject({ from_name: expect.any(String), trips: 2, untimed: 0 });
    const session = new EditSession(db);
    await session.apply({ id: "h", label: "Hop", ...built.rows });
    const now = await times(db, "T1");
    const k = now.findIndex((c) => c.stop_id === "S3");
    expect(now[k].arr).toBe((now[k - 1].dep as number) + 5 * 60);
    const by = (now[k].arr as number) - (was[k].arr as number);
    // Before it as they were; after it moved by as much.
    expect(now.slice(0, k)).toEqual(was.slice(0, k));
    now.slice(k).forEach((c, j) => expect(c.arr).toBe((was[k + j].arr as number) + by));
    // Saved: the stop times from S3 on.
    expect(built.rows.gtfs.filter((o) => o.role === "stop_times" && o.key.trip_id === "T1")).toHaveLength(
      was.length - k
    );
    // The short turn, not in the variant, as it was.
    expect(await times(db, "T4")).toEqual(short);
    await session.undo();
    expect(await all(db)).toBe(before);
  });

  it("says what the trips take now before anything is typed, with nothing to apply", async () => {
    const built = await setHopTime(db, await idx(db, "S2"), await idx(db, "S3"), null, scope, null);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts.now).not.toBeNull();
    expect(built.rows.sql).toHaveLength(0);
  });

  it("takes only the trips leaving the first stop in a period, and refuses one none leaves in", async () => {
    const [s2, s3] = [await idx(db, "S2"), await idx(db, "S3")];
    const none = await setHopTime(db, s2, s3, 5, scope, { start_s: at(20, 0), end_s: at(22, 0) });
    expect(none.ok ? null : none.refused.code).toBe("goat_hop_no_trips");
  });

  it("sets several stretches at once, each from where the one before left the trip", async () => {
    const [s2, s3, s4] = [await idx(db, "S2"), await idx(db, "S3"), await idx(db, "S4")];
    const was = await times(db, "T1");
    const i = was.findIndex((c) => c.stop_id === "S2");
    const built = await setHopTimes(
      db,
      [
        { a: s2, b: s3, minutes: 7 },
        { a: s3, b: s4, minutes: 9 },
      ],
      scope,
      null
    );
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "h", label: "Hops", ...built.rows });
    const now = await times(db, "T1");
    expect(now[i + 1].arr).toBe((now[i].dep as number) + 7 * 60);
    expect(now[i + 2].arr).toBe((now[i + 1].dep as number) + 9 * 60);
  });

  it("judges a period on the trip's own times, not as a stretch before moved them", async () => {
    const [s2, s3, s4] = [await idx(db, "S2"), await idx(db, "S3"), await idx(db, "S4")];
    const was = await times(db, "T1");
    const i = was.findIndex((c) => c.stop_id === "S2");
    const [d2, d3] = [was[i].dep as number, was[i + 1].dep as number];
    const m1 = Math.round(((was[i + 1].arr as number) - d2) / 60) + 5;
    const m2 = Math.round(((was[i + 2].arr as number) - d3) / 60) + 5;
    // T1 leaves S2 and S3 in the period; the first stretch made longer moves
    // S3 past its end, and the second is still the trip's.
    const period = { start_s: d2 - 60, end_s: d3 + 30 };
    const built = await setHopTimes(
      db,
      [
        { a: s2, b: s3, minutes: m1 },
        { a: s3, b: s4, minutes: m2 },
      ],
      scope,
      period
    );
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "h", label: "Hops", ...built.rows });
    const now = await times(db, "T1");
    expect(now[i + 2].arr).toBe((now[i + 1].dep as number) + m2 * 60);
  });

  it("takes only the trips of the services picked, from the service dialog", async () => {
    const [s2, s3] = [await idx(db, "S2"), await idx(db, "S3")];
    const [{ service_idx }] = await db.all<{ service_idx: number }>(
      "SELECT service_idx FROM trips WHERE trip_id = 'T1'"
    );
    const theirs = await setHopTime(db, s2, s3, 5, scope, null, [service_idx]);
    if (!theirs.ok) throw new Error(theirs.refused.code);
    expect(theirs.facts.trip_idxs.length).toBeGreaterThan(0);
    const none = await setHopTime(db, s2, s3, 5, scope, null, [-1]);
    expect(none.ok ? null : none.refused.code).toBe("goat_scope_empty");
  });

  it("refuses minutes out of range on its field", async () => {
    const built = await setHopTime(db, await idx(db, "S2"), await idx(db, "S3"), 999, scope, null);
    expect(built.ok ? null : built.refused).toMatchObject({
      code: "goat_hop_out_of_range",
      field: "minutes",
    });
  });
});
