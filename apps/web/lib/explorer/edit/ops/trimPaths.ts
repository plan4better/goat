/**
 * Paths kept in step with their trips (17 Dec 2026): an edit that shortens
 * or removes trips (a line cut back, a first or last stop taken off or
 * deleted, trips deleted, a headway or span that drops some) cuts each path
 * its trips ran back to where the trips still on it start and end, on the
 * map at once and in the bundle on save (a reshape with an end and no
 * points, as a reroute is sent).
 */
import type { SqlRunner } from "@/lib/explorer/db/types";
import { STOP_CHAIN_PREFIX } from "@/lib/explorer/edit/ops/chains";
import { cutAt } from "@/lib/explorer/edit/ops/moveStop";
import type { ChangeRows, PathPreview } from "@/lib/explorer/edit/ops/types";
import { sqlNumber, sqlText } from "@/lib/explorer/edit/sql";
import type { GtfsRowOp } from "@/lib/explorer/edit/types";
import { modeOf, routeColor } from "@/lib/explorer/modes";

const list = (xs: number[]) => (xs.length ? xs.map(sqlNumber).join(", ") : "NULL");

/** The paths (shape_idx) `trips` run, read before an edit changes them. */
export async function pathsOf(db: SqlRunner, trips: number[]): Promise<number[]> {
  if (!trips.length) return [];
  return (
    await db.all<{ shape_idx: number }>(`
      SELECT DISTINCT shape_idx FROM trips WHERE trip_idx IN (${list(trips)}) AND shape_idx IS NOT NULL
      ORDER BY shape_idx`)
  ).map((r) => r.shape_idx);
}

/** `rows` with `paths` (shape_idx) cut back to where their trips start and
 * end once `rows` are applied, and each path cut as the map previews it
 * (the part cut faint). Each path is cut to the furthest any trip on
 * it still goes, so one another trip runs on keeps that part; one no trip
 * runs any more is left (the save drops it). Paths made through the stops
 * (stop chains) and ones with a stop not placed on them are left too. */
export async function withTrimmedPaths(
  db: SqlRunner,
  rows: ChangeRows,
  paths: number[]
): Promise<{ rows: ChangeRows; cut: PathPreview[] }> {
  if (!db.fork || !paths.length) return { rows, cut: [] };
  const previews: PathPreview[] = [];
  const fork = await db.fork();
  const cut = { sql: [] as string[], gtfs: [] as GtfsRowOp[], shapes: [] as number[] };
  try {
    await fork.exec("BEGIN TRANSACTION");
    try {
      // The edit as one batch: statement by statement, a big line's edit
      // took twice as long.
      if (rows.sql.length) await fork.exec(rows.sql.join(";\n"));
      // Per path: how far its trips now reach, and how far it runs.
      const reach = await fork.all<{
        shape_idx: number;
        shape_id: string;
        lo: number;
        hi: number;
        first: number;
        last: number;
      }>(`
        SELECT t.shape_idx, m.shape_id, min(ps.d) AS lo, max(ps.d) AS hi,
               (SELECT min(d) FROM shape_points WHERE shape_idx = t.shape_idx) AS first,
               (SELECT max(d) FROM shape_points WHERE shape_idx = t.shape_idx) AS last
        FROM trips t JOIN shapes_meta m USING (shape_idx)
        LEFT JOIN pattern_shape_stops ps ON ps.pattern_idx = t.pattern_idx AND ps.shape_idx = t.shape_idx
        WHERE t.shape_idx IN (${list(paths)})
          AND NOT starts_with(m.shape_id, ${sqlText(STOP_CHAIN_PREFIX)})
        GROUP BY t.shape_idx, m.shape_id
        HAVING count(*) = count(ps.d)`);
      for (const p of reach) {
        // Under a metre is no change.
        const head = p.lo > p.first + 1;
        const tail = p.hi < p.last - 1;
        if (!head && !tail) continue;
        const idx = sqlNumber(p.shape_idx);
        const pts = await fork.all<{ lon: number; lat: number; d: number }>(
          `SELECT lon, lat, d FROM shape_points WHERE shape_idx = ${idx} ORDER BY i`
        );
        // The point `x` metres along it.
        const at = (x: number) => {
          const k = Math.max(
            1,
            pts.findIndex((q) => q.d >= x)
          );
          const [a, b] = [pts[k - 1], pts[k] ?? pts[k - 1]];
          const f = b.d > a.d ? (x - a.d) / (b.d - a.d) : 0;
          return { lon: a.lon + f * (b.lon - a.lon), lat: a.lat + f * (b.lat - a.lat), d: x };
        };
        // Only the end cut moves; the other stays as it is.
        const kept = [
          ...(head ? [at(p.lo)] : []),
          ...pts.filter((q) => (!head || q.d > p.lo) && (!tail || q.d < p.hi)),
          ...(tail ? [at(p.hi)] : []),
        ];
        cut.sql.push(
          `DELETE FROM shape_points WHERE shape_idx = ${idx}`,
          `INSERT INTO shape_points VALUES ${kept
            .map((q, k) => `(${idx}, ${k}, ${sqlNumber(q.lon)}, ${sqlNumber(q.lat)}, ${sqlNumber(q.d)})`)
            .join(", ")}`,
          `UPDATE shapes_meta SET length_m = ${sqlNumber(kept[kept.length - 1].d - kept[0].d)} WHERE shape_idx = ${idx}`
        );
        // For the bundle: the same cut, as a reroute is sent (an end with no
        // points). Its trips' distances follow.
        const on = await fork.all<{ trip_id: string }>(`SELECT trip_id FROM trips WHERE shape_idx = ${idx}`);
        const share = (x: number) => (x - p.first) / (p.last - p.first);
        cut.gtfs.push({
          role: "shapes",
          op: "reshape",
          key: { shape_id: p.shape_id },
          source: p.shape_id,
          trips: on.map((t) => t.trip_id),
          stretches: [
            ...(head ? [{ from: null, to: share(p.lo), at: null, points: [] }] : []),
            ...(tail ? [{ from: share(p.hi), to: null, at: null, points: [] }] : []),
          ],
        });
        cut.shapes.push(p.shape_idx);
        const [line] = await fork.all<{ color: string | null; route_type: number | null }>(`
          SELECT r.color, r.route_type FROM shape_route sr JOIN routes r USING (route_idx)
          WHERE sr.shape_idx = ${idx} LIMIT 1`);
        previews.push({
          shape_idx: p.shape_idx,
          color: routeColor(line?.color ?? null, modeOf(line?.route_type ?? null)),
          coordinates: pts.map((q) => [q.lon, q.lat]),
          drawn: [],
          replaces: p.shape_id,
          old: cutAt(pts, [...(head ? [{ a: null, b: p.lo }] : []), ...(tail ? [{ a: p.hi, b: null }] : [])]),
        });
      }
    } finally {
      await fork.exec("ROLLBACK");
    }
  } finally {
    await fork.close();
  }
  if (!cut.shapes.length) return { rows, cut: [] };
  const shapes = list(cut.shapes);
  const trimmed: ChangeRows = {
    ...rows,
    sql: [...rows.sql, ...cut.sql],
    gtfs: [...rows.gtfs, ...cut.gtfs],
    touches: [
      ...rows.touches,
      { table: "shape_points", where: `shape_idx IN (${shapes})` },
      { table: "shapes_meta", where: `shape_idx IN (${shapes})` },
    ],
    shapes: [...new Set([...(rows.shapes ?? []), ...cut.shapes])],
  };
  return { rows: trimmed, cut: previews };
}
