/**
 * Where on the map an edit is, for the edits list to fly to: the box round
 * the stops in the rows it touched, read from the session's copies of them
 * before and after (session.ts), so a stop moved, made or deleted shows at
 * both ends and nothing more is read from the network. An edit of a stop
 * (its own rows touched) is the stop, not every line through it; any other,
 * the stops its stop times call at. None where it touches nothing placed
 * (a service's days alone).
 */
import type { SqlRunner } from "@/lib/explorer/db/types";

export type Box = [number, number, number, number];

/** The box of the copies of an edit's rows (`name`: a copy of `table`'s). */
export async function copiesBox(
  db: SqlRunner,
  copies: { table: string; name: string }[]
): Promise<Box | null> {
  const own = copies.filter((c) => c.table === "stops").map((c) => `SELECT lon, lat FROM ${c.name}`);
  const calls = copies
    .filter((c) => c.table === "stop_times")
    .map((c) => `SELECT s.lon, s.lat FROM ${c.name} x JOIN stops s USING (stop_idx)`);
  // The stops' own rows where it has any; else where its stop times call: a
  // stop taken off a line touches its stops' rows but changes none of them
  // (17 Dec 2026: it had no place to fly to).
  return (await boxOf(db, own)) ?? (await boxOf(db, calls));
}

async function boxOf(db: SqlRunner, parts: string[]): Promise<Box | null> {
  if (!parts.length) return null;
  const [b] = await db.all<{ w: number | null; s: number | null; e: number | null; n: number | null }>(`
    SELECT min(lon) AS w, min(lat) AS s, max(lon) AS e, max(lat) AS n
    FROM (${parts.join(" UNION ALL ")}) WHERE lon IS NOT NULL AND lat IS NOT NULL`);
  return b && b.w !== null && b.s !== null && b.e !== null && b.n !== null ? [b.w, b.s, b.e, b.n] : null;
}
