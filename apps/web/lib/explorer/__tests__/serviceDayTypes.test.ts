// @vitest-environment node
import { describe, expect, it } from "vitest";

import { openFixtureDb } from "@/lib/explorer/__tests__/fixtureDb";
import { serviceDayTypes } from "@/lib/explorer/derive/serviceCalendar";

describe("the network's services as day types (the Scheduler's patterns)", () => {
  it("lists each service with trips by its days in the window, most lines first", async () => {
    const db = await openFixtureDb();
    const types = await serviceDayTypes(db, ["2026-01-05", "2026-01-16"]);
    expect(types.length).toBeGreaterThan(0);
    // Most lines first.
    const lines = types.map((ty) => ty.lines as number);
    expect(lines).toEqual([...lines].sort((a, b) => b - a));
    expect(lines.every((n) => n > 0)).toBe(true);
    // Its days in the window, each on one of its weekdays or added.
    for (const ty of types) {
      expect(ty.days.every((d) => d >= "2026-01-05" && d <= "2026-01-16")).toBe(true);
      expect(ty.days.length).toBeGreaterThan(0);
    }
    // The weekday service (WK, service_idx 1): Monday to Friday.
    const weekday = types.find((ty) => ty.key === "1");
    expect(weekday?.weekdays).toEqual([1, 2, 3, 4, 5]);
  });

  it("lists the weekly patterns before those on individual dates", async () => {
    const db = await openFixtureDb();
    // T4 on a service of its own, on two dates only.
    await db.exec(`INSERT INTO services (service_idx, service_id, days, start_date, end_date)
      VALUES (99, 'ONLY', 0, DATE '2026-01-05', DATE '2026-01-16')`);
    await db.exec(`INSERT INTO calendar_dates (service_idx, date, exception_type)
      VALUES (99, DATE '2026-01-07', 1), (99, DATE '2026-01-09', 1)`);
    await db.exec("UPDATE trips SET service_idx = 99 WHERE trip_id = 'T4'");
    const types = await serviceDayTypes(db, ["2026-01-05", "2026-01-16"]);
    const only = types.findIndex((ty) => ty.key === "99");
    expect(types[only]).toMatchObject({
      weekdays: [],
      days: ["2026-01-07", "2026-01-09"],
      adds: ["2026-01-07", "2026-01-09"],
    });
    expect(types.slice(0, only).every((ty) => ty.weekdays.length > 0)).toBe(true);
  });
});
