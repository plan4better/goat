// @vitest-environment node
import { beforeEach, describe, expect, it } from "vitest";

import { openFixtureDb } from "@/lib/explorer/__tests__/fixtureDb";
import type { SqlRunner } from "@/lib/explorer/db/types";
import type { Router } from "@/lib/explorer/edit/ops/moveStop";
import {
  NO_LINE_VALUES,
  type NewLineValues,
  newLine,
  newLineProblems,
  scheduleDepartures,
  scheduleProblem,
} from "@/lib/explorer/edit/ops/newLine";
import { EditSession } from "@/lib/explorer/edit/session";
import { DEFAULT_SETTINGS } from "@/lib/explorer/settings";

const TABLES = {
  routes: "route_idx",
  stop_times: "trip_idx, stop_sequence",
  trips: "trip_idx",
  patterns: "pattern_idx",
  pattern_shape_stops: "pattern_idx, shape_idx, i",
  shapes_meta: "shape_idx",
  shape_points: "shape_idx, i",
  shape_route: "shape_idx, route_idx",
};
async function all(db: SqlRunner): Promise<string> {
  const out: Record<string, unknown> = {};
  for (const [t, order] of Object.entries(TABLES))
    out[t] = await db.all(`SELECT * FROM ${t} ORDER BY ${order}`);
  return JSON.stringify(out);
}
const idx = async (db: SqlRunner, stop_id: string) =>
  (await db.all<{ stop_idx: number }>(`SELECT stop_idx FROM stops WHERE stop_id = '${stop_id}'`))[0].stop_idx;
// Always the same id: the tests read the rows it names.
const fixed = () => 0.5;

describe("1.1 draw a new line", () => {
  let db: SqlRunner;
  let values: NewLineValues;
  beforeEach(async () => {
    db = await openFixtureDb();
    // WK: the weekday service, every 30 minutes from 07:00 to 08:00 (the
    // AM peak).
    values = {
      ...NO_LINE_VALUES,
      short_name: "9",
      long_name: "New Line",
      schedule: [{ service: { service_idx: 1 }, first: "07:00", last: "08:00", headways: { am_peak: "30" } }],
    };
  });

  it("runs both ways over the span, every stop timed by its share of the path, and undo takes it back", async () => {
    const before = await all(db);
    // S2, S4 and S6: 680 m apart each, straight along 52.5.
    const stops = [await idx(db, "S2"), await idx(db, "S4"), await idx(db, "S6")];
    const built = await newLine(db, stops, values, undefined, fixed);
    if (!built.ok) throw new Error(built.refused.code);
    expect(built.facts).toMatchObject({ route_id: "goat_80000000", trips: 6, per_direction: 3 });
    const session = new EditSession(db);
    await session.apply({ id: "n", label: "New", ...built.rows });

    const trips = await db.all<{
      trip_id: string;
      headsign: string;
      first_dep_s: number;
      direction_id: number;
    }>(`
      SELECT trip_id, headsign, first_dep_s, direction_id FROM trips WHERE route_idx = ${built.facts.route_idx} ORDER BY trip_idx`);
    expect(trips.map((t) => t.first_dep_s)).toEqual([25200, 27000, 28800, 25200, 27000, 28800]);
    expect(trips[0]).toMatchObject({ trip_id: "goat_80000000_0_001", headsign: "Sixth", direction_id: 0 });
    expect(trips[3]).toMatchObject({ headsign: "Second", direction_id: 1 });
    const times = await db.all<{ arrival_s: number }>(`
      SELECT arrival_s FROM stop_times st JOIN trips t USING (trip_idx)
      WHERE t.trip_id = 'goat_80000000_0_001' ORDER BY stop_sequence`);
    // At the network's average bus speed, to the minute; halfway along at
    // half of it.
    const [{ v }] = await db.all<{ v: number }>(`
      SELECT sum(t.length_m) / sum(t.last_arr_s - t.first_dep_s) AS v
      FROM trips t JOIN routes r USING (route_idx)
      WHERE r.route_type = 3 AND t.route_idx <> ${built.facts.route_idx}
        AND t.length_m > 0 AND t.last_arr_s > t.first_dep_s`);
    const running = Math.max(60, Math.round(built.facts.lengths[0] / v / 60) * 60);
    expect(built.facts.running_min[0]).toBe(running / 60);
    expect(times.map((x) => x.arrival_s - 25200)).toEqual([0, Math.round(running / 2), running]);
    const [route] = await db.all<{ trip_lo: number; trip_hi: number }>(
      `SELECT trip_lo, trip_hi FROM routes WHERE route_id = 'goat_80000000'`
    );
    expect(route.trip_hi - route.trip_lo).toBe(5);

    // Saved: the route, its two shapes, its trips and their stop times.
    const roles = built.rows.gtfs.map((o) => o.role);
    expect(roles[0]).toBe("routes");
    expect(new Set(roles)).toEqual(new Set(["routes", "shapes", "trips", "stop_times"]));
    expect(built.rows.gtfs.find((o) => o.role === "stop_times")).toMatchObject({
      values: { arrival_time: "07:00:00" },
    });

    await session.undo();
    expect(await all(db)).toBe(before);
  });

  it("follows the streets each way with Snap, for a bus", async () => {
    const asked: [number, number][][] = [];
    const road: Router = async (waypoints) => {
      asked.push(waypoints);
      return { line: [waypoints[0], [13.42, 52.501], waypoints[waypoints.length - 1]], snapped: waypoints };
    };
    const built = await newLine(db, [await idx(db, "S2"), await idx(db, "S6")], values, road, fixed);
    if (!built.ok) throw new Error(built.refused.code);
    expect(asked).toHaveLength(2);
    expect(asked[1][0]).toEqual(asked[0][asked[0].length - 1]);
    expect(built.facts.paths[0].coordinates).toContainEqual([13.42, 52.501]);
  });

  it("draws its path each way as the stops are picked, its fields not filled in yet", async () => {
    const stops = [await idx(db, "S1"), await idx(db, "S3"), await idx(db, "S5")];
    const built = await newLine(db, stops, NO_LINE_VALUES, undefined, fixed);
    expect(built.ok).toBe(false);
    expect(built.facts?.paths).toHaveLength(2);
    expect(built.facts?.paths[0].coordinates).toHaveLength(3);
  });

  it("times a bus by the network's buses, whatever type the feed gives them", async () => {
    const stops = [await idx(db, "S2"), await idx(db, "S4"), await idx(db, "S6")];
    const basic = await newLine(db, stops, values, undefined, fixed);
    if (!basic.ok) throw new Error(basic.refused.code);
    // Its buses as an extended type (DELFI's 700): the panel offers 3.
    await db.exec("UPDATE routes SET route_type = 700 WHERE route_type = 3");
    const extended = await newLine(db, stops, values, undefined, fixed);
    if (!extended.ok) throw new Error(extended.refused.code);
    expect(extended.facts.running_min).toEqual(basic.facts.running_min);
  });

  it("needs two stops, a name, a service, and times that make sense", async () => {
    const one = await newLine(db, [await idx(db, "S2")], values, undefined, fixed);
    expect(one.ok ? null : one.refused.code).toBe("goat_line_two_stops");
    expect(newLineProblems({ ...values, short_name: "", long_name: "", schedule: [] })).toEqual({
      short_name: "route_both_short_and_long_name_missing",
      long_name: "route_both_short_and_long_name_missing",
      schedule: "missing_schedule",
    });
    const pattern = values.schedule[0];
    expect(scheduleProblem({ ...pattern, last: "06:00" })).toBe("last_before_first");
    // An empty field takes its default, as the settings' do.
    expect(scheduleProblem({ ...pattern, first: "", last: "", headways: {} })).toBeNull();
    expect(
      scheduleDepartures({ ...pattern, first: "", last: "", headways: {} }, DEFAULT_SETTINGS.periods)[0]
    ).toBe(6 * 3600);
    expect(scheduleProblem({ ...pattern, headways: { am_peak: "0" } })).toBe("invalid_minutes");
    // As the service dialog's headways: 2 to 120 minutes. A fraction of a
    // minute timed no departures apart, and never ended.
    expect(scheduleProblem({ ...pattern, headways: { am_peak: "0.005" } })).toBe("headway_out_of_range");
    expect(scheduleProblem({ ...pattern, headways: { am_peak: "200" } })).toBe("headway_out_of_range");
    expect(
      scheduleDepartures({ ...pattern, headways: { am_peak: "0.005" } }, DEFAULT_SETTINGS.periods)
    ).toEqual([]);
    expect(
      scheduleProblem({ ...pattern, service: { days: 0, start: "2026-01-05", end: "2026-01-16" } })
    ).toBe("missing_days");
    expect(
      scheduleProblem({ ...pattern, service: { days: 31, start: "2026-01-16", end: "2026-01-05" } })
    ).toBe("invalid_dates");
  });

  it("runs each pattern at its own headway in each period, on a service made with it where asked", async () => {
    const stops = [await idx(db, "S2"), await idx(db, "S4"), await idx(db, "S6")];
    const built = await newLine(
      db,
      stops,
      {
        ...values,
        schedule: [
          // Weekdays: every 30 in the AM peak, every 60 at midday.
          {
            service: { service_idx: 1 },
            first: "08:00",
            last: "11:00",
            headways: { am_peak: "30", midday: "60" },
          },
          // Saturdays only, a pattern of its own: every 60 from 10:00.
          {
            service: { days: 32, start: "2026-01-03", end: "2026-01-31" },
            first: "10:00",
            last: "12:00",
            headways: { midday: "60" },
          },
        ],
      },
      undefined,
      fixed
    );
    if (!built.ok) throw new Error(built.refused.code);
    // 08:00, 08:30 (peak), 09:00, 10:00, 11:00 (midday); 10:00, 11:00, 12:00.
    expect(built.facts.per_pattern).toEqual([5, 3]);
    expect(built.facts.per_direction).toBe(8);
    expect(built.rows.gtfs.find((o) => o.role === "calendar")).toMatchObject({
      key: { service_id: "goat_80000000_s2" },
      values: { saturday: 1, monday: 0, start_date: "20260103", end_date: "20260131" },
    });
    const session = new EditSession(db);
    await session.apply({ id: "n", label: "New", ...built.rows });
    const [svc] = await db.all<{ days: number }>(
      "SELECT days FROM services WHERE service_id = 'goat_80000000_s2'"
    );
    expect(svc.days).toBe(32);
    const saturday = await db.all<{ n: number }>(`
      SELECT CAST(count(*) AS INTEGER) AS n FROM trips t JOIN services s USING (service_idx)
      WHERE s.service_id = 'goat_80000000_s2'`);
    // Both ways.
    expect(saturday[0].n).toBe(6);
  });
});
