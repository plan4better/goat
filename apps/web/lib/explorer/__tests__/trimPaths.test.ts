// @vitest-environment node
import { beforeEach, describe, expect, it } from "vitest";

import { openFixtureDb } from "@/lib/explorer/__tests__/fixtureDb";
import type { SqlRunner } from "@/lib/explorer/db/types";
import { deleteStop } from "@/lib/explorer/edit/ops/deleteStop";
import { deleteTrips } from "@/lib/explorer/edit/ops/trips";
import { EditSession } from "@/lib/explorer/edit/session";

const idx = async (db: SqlRunner, stop_id: string) =>
  (await db.all<{ stop_idx: number }>(`SELECT stop_idx FROM stops WHERE stop_id = '${stop_id}'`))[0].stop_idx;
/** How far trip `trip_id`'s path runs, and how far the trips on it reach. */
const reach = async (db: SqlRunner, trip_id: string) =>
  (
    await db.all<{ last: number; hi: number }>(`
      SELECT (SELECT max(d) FROM shape_points WHERE shape_idx = t.shape_idx) AS last,
             (SELECT max(ps.d) FROM trips o JOIN pattern_shape_stops ps
                ON ps.pattern_idx = o.pattern_idx AND ps.shape_idx = o.shape_idx
              WHERE o.shape_idx = t.shape_idx) AS hi
      FROM trips t WHERE t.trip_id = '${trip_id}'`)
  )[0];

describe("paths kept in step with their trips", () => {
  let db: SqlRunner;
  beforeEach(async () => {
    db = await openFixtureDb();
  });

  it("ends a path at the new last stop when the last stop is deleted", async () => {
    const built = await deleteStop(db, await idx(db, "S5"));
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "d", label: "Delete", ...built.rows });
    const r = await reach(db, "T1");
    expect(r.last).toBeCloseTo(r.hi, 3);
  });

  it("ends a shared path where the trips left on it do when the longer ones are deleted", async () => {
    // Pattern 0 runs S1..S5, its short turn (T4) S1..S3, on the same path.
    const full = (
      await db.all<{ trip_idx: number }>(
        "SELECT trip_idx FROM trips WHERE pattern_idx = (SELECT pattern_idx FROM trips WHERE trip_id = 'T1')"
      )
    ).map((r) => r.trip_idx);
    const before = await reach(db, "T4");
    const built = await deleteTrips(db, full);
    if (!built.ok) throw new Error(built.refused.code);
    await new EditSession(db).apply({ id: "t", label: "Delete trips", ...built.rows });
    const after = await reach(db, "T4");
    expect(after.last).toBeLessThan(before.last);
    expect(after.last).toBeCloseTo(after.hi, 3);
  });
});
