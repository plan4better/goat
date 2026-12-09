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

describe("the weekdays a run of dates keeps", () => {
  it("finds a weekly rule in dates alone, and none in one date", async () => {
    const { weekdaysOfDates } = await import("@/lib/explorer/derive/serviceCalendar");
    // Saturdays in January 2026, one skipped: still Saturdays.
    expect(weekdaysOfDates(["2026-01-03", "2026-01-10", "2026-01-24", "2026-01-31"])).toEqual([6]);
    // Three working weeks, a holiday out (Thursday the 15th): Monday to Friday.
    const weekdays = ["05", "06", "07", "08", "09", "12", "13", "14", "16", "19", "20", "21", "22", "23"].map(
      (d) => `2026-01-${d}`
    );
    expect(weekdaysOfDates(weekdays)).toEqual([1, 2, 3, 4, 5]);
    expect(weekdaysOfDates(["2026-01-03"])).toEqual([]);
  });
});

describe("a service of dates alone, read as weekly", () => {
  it("says the dates it skips on its weekdays as its exceptions", async () => {
    const db = await openFixtureDb();
    await db.exec(`INSERT INTO services (service_idx, service_id, days, start_date, end_date)
      VALUES (98, 'SATS', NULL, DATE '2026-01-03', DATE '2026-01-31')`);
    await db.exec(`INSERT INTO calendar_dates (service_idx, date, exception_type) VALUES
      (98, DATE '2026-01-03', 1), (98, DATE '2026-01-10', 1), (98, DATE '2026-01-24', 1), (98, DATE '2026-01-31', 1)`);
    await db.exec("UPDATE trips SET service_idx = 98 WHERE trip_id = 'T4'");
    const types = await serviceDayTypes(db, ["2026-01-01", "2026-01-31"]);
    expect(types.find((ty) => ty.key === "98")).toMatchObject({
      weekdays: [6],
      except: ["2026-01-17"],
      adds: [],
    });
  });
});
