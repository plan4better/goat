// @vitest-environment node
import { describe, expect, it } from "vitest";

import { openFixtureDb } from "@/lib/explorer/__tests__/fixtureDb";
import { EditSession } from "@/lib/explorer/edit/session";

describe("where an edit is on the map", () => {
  it("is the stops its stop times call at, read from the session's copies", async () => {
    const db = await openFixtureDb();
    const [{ trip_idx }] = await db.all<{ trip_idx: number }>(
      "SELECT trip_idx FROM trips WHERE trip_id = 'T1'"
    );
    const [b] = await db.all<{ w: number; s: number; e: number; n: number }>(`
      SELECT min(s.lon) AS w, min(s.lat) AS s, max(s.lon) AS e, max(s.lat) AS n
      FROM stop_times st JOIN stops s USING (stop_idx) WHERE st.trip_idx = ${trip_idx}`);
    const summary = await new EditSession(db).apply({
      id: "t",
      label: "Later",
      kind: "trip_shift",
      touches: [
        { table: "trips", where: `trip_idx = ${trip_idx}` },
        { table: "stop_times", where: `trip_idx = ${trip_idx}` },
      ],
      sql: [`UPDATE stop_times SET arrival_s = arrival_s + 60 WHERE trip_idx = ${trip_idx}`],
      gtfs: [],
    });
    expect(summary.bbox).toEqual([b.w, b.s, b.e, b.n]);
  });

  it("is the stop itself for an edit of a stop, where it was and where it went", async () => {
    const db = await openFixtureDb();
    const [s] = await db.all<{ stop_idx: number; lon: number; lat: number }>(
      "SELECT stop_idx, lon, lat FROM stops WHERE stop_id = 'S2'"
    );
    const summary = await new EditSession(db).apply({
      id: "m",
      label: "Moved",
      kind: "stop_move",
      touches: [
        { table: "stops", where: `stop_idx = ${s.stop_idx}` },
        { table: "stop_times", where: `stop_idx = ${s.stop_idx}` },
      ],
      sql: [`UPDATE stops SET lon = lon + 0.01 WHERE stop_idx = ${s.stop_idx}`],
      gtfs: [],
    });
    expect(summary.bbox?.[0]).toBeCloseTo(s.lon);
    expect(summary.bbox?.[2]).toBeCloseTo(s.lon + 0.01);
    expect(summary.bbox?.[1]).toBeCloseTo(s.lat);
  });

  it("is nowhere for what is not placed", async () => {
    const db = await openFixtureDb();
    const summary = await new EditSession(db).apply({
      id: "d",
      label: "Days",
      kind: "service",
      touches: [{ table: "services", where: "service_idx = 1" }],
      sql: [],
      gtfs: [],
    });
    expect(summary.bbox).toBeUndefined();
  });
});
