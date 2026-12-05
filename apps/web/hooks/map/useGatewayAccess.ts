"use client";

// The signed paths of layers drawn through GOAT (server delivery). Every map, legend and panel that shows such a
// layer reads one shared entry per layer and service style: the first asks the gateway, the others read the answer.
// An entry is asked again before its paths expire while anyone shows it. A refusal (the connection trashed, its share
// revoked, the layer no longer offered) shows that state at once and is not asked again in a loop: a signed-in
// session gets one more ask after a minute for a 403 (a moment without a session token looks the same to the
// gateway), then the entry stops until its last caller leaves or the layer read's connection changes. After a failure
// that may pass (a server error, no network) the entry waits longer each time; when its connection may have been
// fixed (`refreshLayerAccess`, a change of the layer read's connection, its answer handed out again) it is asked at
// once instead, and waits from the first step if that ask fails too.
//
// A layer whose read says its connection needs the sign-in is asked too, but its answer is not handed out: it is not
// drawn while its read says so, and a print or thumbnail must not wait for it. The ask lets the gateway read the
// service again, which clears that state for the next read once the service answers. Those asks fail while the
// service refuses the sign-in, so such a layer usually waits after failures when its sign-in is fixed.
//
// A module store rather than SWR: an anonymous viewer of a published project asks too, and the authed SWR wrapper
// asks nothing there.
import { useEffect, useMemo, useRef, useSyncExternalStore } from "react";

import { detailOf, statusOf } from "@/lib/api/apiError";
import { gatewayUrl, getLayerAccess } from "@/lib/api/connections";
import { getAccessToken } from "@/lib/api/fetcher";
import { GATEWAY_KINDS, type GatewayAccess, serviceStyleOf } from "@/lib/style/layerSource";
import type { ConnectionLayerState, ConnectionSummary } from "@/lib/validations/connection";

export type { GatewayAccess } from "@/lib/style/layerSource";

/** How long the gateway's signed paths work when its answer names no usable `expires_at` (see `lifetimeOf`). */
const ACCESS_LIFETIME_MS = 900_000;
/** A signed path is asked for again at this share of its lifetime. */
const REFRESH_SHARE = 0.8;
/** When paths without a usable `expires_at` are asked for again. */
export const ACCESS_REFRESH_MS = ACCESS_LIFETIME_MS * REFRESH_SHARE;
/** A signed-in session refused with a 403 asks once more after this: longer than `getAccessToken` keeps a missing
 * session, so the second ask carries the token if the session is back. */
export const RECHECK_MS = 60_000;
/** After a failure that may pass (a server error, no network): the first wait, doubled each time up to the refresh
 * interval. */
const RETRY_MS = 15_000;

/** The wait before the next try after `failures` failures in a row that may pass. */
export const retryDelayMs = (failures: number): number =>
  Math.min(RETRY_MS * 2 ** Math.max(0, failures - 1), ACCESS_REFRESH_MS);

/** Whether a failed request is a refusal that asking again will not change: a 4xx other than 401, 408 or 429. A
 * server error or no answer at all may pass. */
export function isFinalRefusal(error: unknown): boolean {
  const status = statusOf(error);
  return status !== undefined && status >= 400 && status < 500 && ![401, 408, 429].includes(status);
}

/** A layer that may need the gateway's paths. */
export interface GatewayLayer {
  /** The view layer's key; the answer is keyed by it. */
  key: string;
  /** The dataset, which the gateway's paths name. */
  layerId: string;
  /** The layer's connection; with its status, trashed and allow_public (a layer read's summary), a change of these
   * asks a refused layer, or one waiting after failures, again at once. */
  connection?:
    | (Pick<ConnectionSummary, "delivery" | "kind"> &
        Partial<Pick<ConnectionSummary, "status" | "trashed" | "allow_public">>)
    | null;
  connection_state?: ConnectionLayerState | null;
  /** The service style the layer's style chose (`render.service_style`); none for the service's default. */
  serviceStyle?: string;
}

interface Entry {
  layerId: string;
  style: string;
  access: GatewayAccess;
  /** How many callers show the layer: it is asked again only while one does. */
  users: number;
  /** When the paths shown were answered (ms since the epoch); 0 before any answer. */
  answeredAt: number;
  /** When the paths shown stop working (ms since the epoch, the answer's `expires_at`). */
  expiresAt: number;
  /** When the paths shown are asked for again (ms since the epoch). */
  refreshAt: number;
  timer?: ReturnType<typeof setTimeout>;
  pending: boolean;
  /** Refused for good: asked again only once its callers left, or after its connection changed. */
  stopped: boolean;
  /** A 403 was already asked once more since the last answer that drew. */
  rechecked: boolean;
  /** Failures in a row that may pass. */
  failures: number;
  /** The layer read's connection (status, trashed, allow_public) when a caller last told it. */
  readToken?: string;
}

const LOADING: GatewayAccess = { legends: [], state: "loading" };

const entries = new Map<string, Entry>();
const listeners = new Set<() => void>();
let revision = 0;
/** A request of this page carried a session token: a signed-in viewer, whose 403 is asked once more. */
let sessionSeen = false;

const entryKey = (layerId: string, style: string) => `${layerId}\n${style}`;

function notify(): void {
  revision += 1;
  listeners.forEach((listener) => listener());
}

const isRefused = (entry: Entry) => entry.access.state !== "ok" && entry.access.state !== "loading";

const expired = (entry: Entry) => entry.answeredAt > 0 && Date.now() >= entry.expiresAt;

/** When paths answered at `answeredAt` stop working and when they are asked for again: by the answer's `expires_at`
 * (epoch seconds), at a share of the lifetime left. Without one, or with one that leaves less than the first retry
 * wait by this browser's clock (a clock ahead of the server's, which asking at once would only repeat), by the
 * fallback lifetime. */
function lifetimeOf(
  expiresAt: number | undefined,
  answeredAt: number
): { expiresAt: number; refreshAt: number } {
  const left =
    typeof expiresAt === "number" && Number.isFinite(expiresAt) ? expiresAt * 1000 - answeredAt : 0;
  if (left < RETRY_MS)
    return { expiresAt: answeredAt + ACCESS_LIFETIME_MS, refreshAt: answeredAt + ACCESS_REFRESH_MS };
  return { expiresAt: answeredAt + left, refreshAt: answeredAt + Math.round(left * REFRESH_SHARE) };
}

/** What a caller is handed: never paths past their lifetime (a caller mounting before the entry was asked again). */
const accessOf = (entry: Entry | undefined): GatewayAccess =>
  !entry || (entry.access.state === "ok" && expired(entry)) ? LOADING : entry.access;

/** What a refusal means for the layer; undefined for a failure that may pass. */
function refusalOf(error: unknown): GatewayAccess["state"] | undefined {
  if (!isFinalRefusal(error)) return undefined;
  const status = statusOf(error);
  if (status === 403) return "not_public";
  // 400: the style the layer chose is no longer one the service offers.
  if (status === 400) return "no_longer_offered";
  if (status === 404 && detailOf(error) === "no_longer_offered") return "no_longer_offered";
  return "source_missing";
}

function schedule(entry: Entry, delay: number): void {
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = undefined;
  if (entry.users <= 0 || entry.stopped) return;
  entry.timer = setTimeout(() => {
    entry.timer = undefined;
    void ask(entry);
  }, delay);
}

async function ask(entry: Entry): Promise<void> {
  if (entry.pending || entry.stopped) return;
  entry.pending = true;
  try {
    if (await getAccessToken().catch(() => null)) sessionSeen = true;
    const answer = await getLayerAccess(entry.layerId, { style: entry.style || undefined });
    entry.pending = false;
    entry.failures = 0;
    entry.rechecked = false;
    entry.answeredAt = Date.now();
    Object.assign(entry, lifetimeOf(answer.expires_at, entry.answeredAt));
    entry.access = {
      state: "ok",
      tiles: gatewayUrl(answer.tiles),
      legends: answer.legends.map(gatewayUrl),
      ...(answer.tile_size ? { tileSize: answer.tile_size } : {}),
    };
    notify();
    schedule(entry, entry.refreshAt - entry.answeredAt);
  } catch (error) {
    entry.pending = false;
    const refused = refusalOf(error);
    if (!refused) {
      // What was shown stays while its paths may still be valid.
      if (entry.access.state === "ok" && expired(entry)) {
        entry.access = LOADING;
        notify();
      }
      entry.failures += 1;
      schedule(entry, retryDelayMs(entry.failures));
      return;
    }
    entry.access = { state: refused, legends: [] };
    notify();
    if (statusOf(error) === 403 && sessionSeen && !entry.rechecked) {
      entry.rechecked = true;
      schedule(entry, RECHECK_MS);
      return;
    }
    entry.stopped = true;
  }
}

/** A refused entry asked afresh: its state back to loading, nothing pending from the refusal. */
function restart(entry: Entry): void {
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = undefined;
  entry.stopped = false;
  entry.rechecked = false;
  entry.failures = 0;
  entry.answeredAt = 0;
  entry.expiresAt = 0;
  entry.refreshAt = 0;
  entry.access = LOADING;
  notify();
}

/** An entry asked again at once, for a connection that may have been fixed: a refused one afresh, one waiting after
 * failures that may pass without the rest of its wait (what it shows stays). An entry with no failure since its last
 * answer (its last ask drew, or its first ask is on its way) is left alone. */
function askAgain(entry: Entry): void {
  if (isRefused(entry)) restart(entry);
  else if (entry.failures > 0) {
    if (entry.timer) clearTimeout(entry.timer);
    entry.timer = undefined;
    // Also while an ask is on its way: should that one fail, the next waits only the first step.
    entry.failures = 0;
  } else return;
  if (entry.users > 0) void ask(entry);
}

/** Records what the layer read says of the connection; an entry whose connection changed is asked again. */
function retoken(entry: Entry, readToken: string | undefined): void {
  if (readToken === undefined) return;
  const changed = entry.readToken !== undefined && entry.readToken !== readToken;
  entry.readToken = readToken;
  if (changed) askAgain(entry);
}

/** An entry whose answer a caller hands out again (its read no longer asks for the sign-in): asked again while it
 * has nothing to show. A refusal is an answer, and stays. */
function reveal(entry: Entry): void {
  if (accessOf(entry).state === "loading") askAgain(entry);
}

function acquire(id: string, readToken: string | undefined): () => void {
  let entry = entries.get(id);
  if (!entry) {
    const [layerId, style] = id.split("\n");
    entry = {
      layerId,
      style,
      access: LOADING,
      users: 0,
      answeredAt: 0,
      expiresAt: 0,
      refreshAt: 0,
      pending: false,
      stopped: false,
      rechecked: false,
      failures: 0,
    };
    entries.set(id, entry);
  }
  const held = entry;
  held.users += 1;
  const first = held.users === 1;
  retoken(held, readToken);
  // A refusal belongs to the callers that saw it: the next one to show the layer asks once.
  if (first && isRefused(held)) restart(held);
  if (!held.pending && !held.stopped && !held.timer) {
    if (!held.answeredAt) void ask(held);
    else if (first) {
      const wait = held.refreshAt - Date.now();
      if (expired(held)) {
        held.access = LOADING;
        notify();
      }
      if (wait <= 0) void ask(held);
      else schedule(held, wait);
    }
  }
  return () => {
    held.users = Math.max(0, held.users - 1);
    if (held.users > 0) return;
    if (held.timer) clearTimeout(held.timer);
    held.timer = undefined;
    if (isRefused(held) && entries.get(id) === held) entries.delete(id);
  };
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};
const getRevision = () => revision;

/** Asks the gateway at once for refused layers and layers waiting after failures (all of them without `layerIds`),
 * e.g. after their connection was opened and fixed; a layer whose last ask drew is left alone. Only layers still
 * shown are asked. */
export function refreshLayerAccess(layerIds?: readonly string[]): void {
  for (const entry of entries.values()) if (!layerIds || layerIds.includes(entry.layerId)) askAgain(entry);
}

/** Forgets every entry and its timer: for tests, whose cases must not share answers. */
export function resetGatewayAccess(): void {
  for (const entry of entries.values()) if (entry.timer) clearTimeout(entry.timer);
  entries.clear();
  sessionSeen = false;
  notify();
}

/** What a layer read says that no answer of the gateway changes: the connection is gone, or the service no longer
 * offers the layer. */
const NOT_ASKED: readonly ConnectionLayerState[] = ["source_missing", "no_longer_offered"];

const asksGateway = ({ connection, connection_state }: GatewayLayer) =>
  connection?.delivery === "server" &&
  GATEWAY_KINDS.includes(connection.kind) &&
  (!connection_state || !NOT_ASKED.includes(connection_state));

/** Whether the layer's answer is handed out: not while its read says the connection needs the sign-in, since the
 * layer is not drawn then. */
const handsOut = ({ connection_state }: GatewayLayer) => connection_state !== "needs_sign_in";

/** What a layer read says of the connection that may change whether the gateway draws the layer. */
const readTokenOf = (connection: GatewayLayer["connection"]): string | undefined =>
  connection?.status !== undefined
    ? `${connection.status}|${connection.trashed ?? ""}|${connection.allow_public ?? ""}`
    : undefined;

/**
 * The gateway's paths of the layers drawn through GOAT, by the layers' keys; layers delivered to the browser, those the
 * gateway does not draw (a WFS copy, a COG) and those whose read says their source is gone or no longer offered are
 * not asked and have no entry. A layer whose read says the sign-in is needed is asked but has no entry either. Callers
 * showing the same layer in the same service style share one request.
 */
export function useGatewayAccess(layers: ReadonlyArray<GatewayLayer>): Record<string, GatewayAccess> {
  const signature = layers
    .filter(asksGateway)
    .map(
      (layer) =>
        `${layer.key}\t${entryKey(layer.layerId, layer.serviceStyle ?? "")}\t${readTokenOf(layer.connection) ?? ""}\t${handsOut(layer) ? "1" : ""}`
    )
    .join("\r");
  const rows = useMemo(
    () =>
      signature
        ? signature.split("\r").map((row) => row.split("\t") as [string, string, string, string])
        : [],
    [signature]
  );

  // Each entry is held while this caller shows it: a change of other layers neither releases nor asks it again.
  const held = useRef(new Map<string, () => void>());
  /** The entries this caller handed out at its last change. */
  const handedOut = useRef(new Set<string>());
  useEffect(() => {
    const wanted = new Map<string, string | undefined>();
    const handing = new Set<string>();
    for (const [, id, token, shown] of rows) {
      if (!wanted.has(id) || token) wanted.set(id, token || undefined);
      if (shown) handing.add(id);
    }
    for (const [id, release] of held.current)
      if (!wanted.has(id)) {
        release();
        held.current.delete(id);
      }
    for (const [id, token] of wanted) {
      const entry = held.current.has(id) ? entries.get(id) : undefined;
      if (!entry) held.current.set(id, acquire(id, token));
      else {
        retoken(entry, token);
        if (handing.has(id) && !handedOut.current.has(id)) reveal(entry);
      }
    }
    handedOut.current = handing;
  }, [rows]);
  useEffect(() => {
    const current = held.current;
    return () => {
      current.forEach((release) => release());
      current.clear();
    };
  }, []);

  const current = useSyncExternalStore(subscribe, getRevision, getRevision);
  const last = useRef<Record<string, GatewayAccess>>({});
  return useMemo(() => {
    const next: Record<string, GatewayAccess> = {};
    for (const [key, id, , shown] of rows) if (shown) next[key] = accessOf(entries.get(id));
    const previous = last.current;
    const keys = Object.keys(next);
    const same =
      keys.length === Object.keys(previous).length && keys.every((key) => previous[key] === next[key]);
    if (!same) last.current = next;
    return last.current;
    // `current` is the store's revision: a new answer recomputes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, current]);
}

/** Whether every asked layer has its answer (paths or a refusal): a print or thumbnail waits for it. */
export const allAnswered = (access: Record<string, GatewayAccess>): boolean =>
  Object.values(access).every((answer) => answer.state !== "loading");

/** What `useGatewayAccess` needs of a view layer (a project layer with its style, a dataset, a published layer).
 * Every map, legend and tree builds it here, so the same layer always asks with the same key. */
export function gatewayLayerOf(layer: {
  id: number | string;
  layer_id?: string | null;
  connection?: GatewayLayer["connection"];
  connection_state?: ConnectionLayerState | null;
  style?: { document?: unknown } | null;
}): GatewayLayer {
  return {
    key: String(layer.id),
    layerId: String(layer.layer_id ?? layer.id),
    connection: layer.connection,
    connection_state: layer.connection_state,
    serviceStyle: serviceStyleOf(layer.style?.document),
  };
}

/** The layers, each that has the gateway's paths with them; the same array when none has. */
export function withGateway<T extends { id: number | string }>(
  layers: T[],
  access: Record<string, GatewayAccess>
): T[] {
  if (!layers.some((layer) => access[String(layer.id)])) return layers;
  return layers.map((layer) => {
    const gateway = access[String(layer.id)];
    return gateway ? { ...layer, gateway } : layer;
  });
}
