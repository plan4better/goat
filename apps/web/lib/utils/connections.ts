import { detailOf, reasonsOf } from "@/lib/api/apiError";
import { sharedWithNames } from "@/lib/utils/content";
import { probe } from "@/lib/utils/courier";
import type {
  Connection,
  ConnectionKind,
  Delivery,
  InspectFailure,
  InspectResult,
} from "@/lib/validations/connection";

/** How a connection's kind is named in the UI. */
export const KIND_LABEL: Record<ConnectionKind, string> = {
  wms: "WMS",
  wmts: "WMTS",
  wfs: "WFS",
  xyz: "XYZ",
  cog: "COG",
};

/** The most characters core keeps of a connection's name. */
const NAME_MAX_CHARS = 255;

/** The service title as a connection's default name and stored title: cut to `NAME_MAX_CHARS` characters, counted
 * as core counts them (a character outside the BMP is one, and never cut in half). Core refuses stored settings
 * past a size, and a service's title has no limit of its own. */
export const titleAsName = (title: string): string => Array.from(title).slice(0, NAME_MAX_CHARS).join("");

/**
 * Why a service could not be read or a connection not made. The gateway's reasons, and three that come after it:
 * the browser cannot load the service and this server has no secrets key to show it through GOAT
 * (`browser_blocked`), or core refused the sign-in for an http address (`needs_https`) or for want of a secrets key
 * (`needs_key`).
 */
export type ConnectionFailure = InspectFailure | "browser_blocked" | "needs_https" | "needs_key";

/** Why an inspect answer without a description failed; documents still missing after the last round mean the
 * browser could not fetch them either. */
export const failureOf = (answer: InspectResult): ConnectionFailure =>
  answer.state === "need_documents" ? "unreachable" : (answer.failure ?? "unrecognised");

/** The sentence for each failure; "unrecognised" names the kind (`connection_failure_not_a_service`). */
export const FAILURE_KEY: Record<Exclude<ConnectionFailure, "unrecognised">, string> = {
  unreachable: "connection_failure_unreachable",
  refused_sign_in: "connection_failure_refused_sign_in",
  refused_address: "connection_failure_refused_address",
  document_refused: "connection_failure_document_refused",
  browser_blocked: "connection_failure_browser_blocked",
  needs_https: "connection_sign_in_needs_https",
  needs_key: "connection_sign_in_needs_key",
  invalid: "connect_service_error_invalid_title",
  empty: "connect_service_error_empty_title",
};

/** Core's refusals of a new or changed connection that the form says in its own words; its other refusals are
 * shown as core words them. */
export const CORE_REFUSALS = new Map<string, ConnectionFailure>([
  ["A sign-in needs an https address", "needs_https"],
  ["Sign-in needs a secrets key on this server", "needs_key"],
  ["Showing a service through GOAT needs a secrets key on this server", "browser_blocked"],
]);

/** The servers' refusals of an address with a backslash, a space or a control character in it: core's address check
 * of a connection, and goatlib's of a layer's address (`assert_unambiguous_url`). */
const ADDRESS_CHARACTER_REFUSALS = [
  "The service address contains a control character",
  "The service address holds a backslash, a space or a control character",
];

/**
 * Whether the request was refused for characters the address may not hold, which the forms say in their own words
 * (`address_characters_not_allowed`). Read from what the server says, not from the status: the same refusal comes
 * as a 400 from one check and as a 422 (a request validation error, `reasonsOf`) from another.
 */
export const addressCharactersRefused = (error: unknown): boolean =>
  [detailOf(error), ...reasonsOf(error)].some(
    (text) => !!text && ADDRESS_CHARACTER_REFUSALS.some((refusal) => text.includes(refusal))
  );

/**
 * Who draws a service's layers, from who could read it: a sign-in always goes through GOAT, a service the browser
 * reaches is drawn by the browser, and one only our server reaches goes through GOAT (`viaGateway`), which needs
 * the secrets key to sign its addresses. A failure when neither can show it.
 */
export const chooseDelivery = async ({
  answer,
  kind,
  signedIn,
  hasSecretsKey,
}: {
  /** The inspect answer that described the service. */
  answer: InspectResult;
  kind: ConnectionKind;
  /** A sign-in goes with the connection, typed or kept. */
  signedIn: boolean;
  /** Known to be there: unknown counts as absent. */
  hasSecretsKey: boolean;
}): Promise<{ delivery: Delivery; viaGateway: boolean } | ConnectionFailure> => {
  if (signedIn) return { delivery: "server", viaGateway: false };
  if (kind === "cog") {
    // Always browser delivery: GOAT has no range passing gateway, so a COG the browser is meant to load and cannot
    // is unreachable. The gateway names no probe for a COG (geoapi's raster service reads the file), and the file
    // itself is never fetched to find out.
    if (answer.probe_url && !(await probe(answer.probe_url))) return "unreachable";
    return { delivery: "browser", viaGateway: false };
  }
  if (answer.fetched_by !== "browser" && answer.probe_url && !(await probe(answer.probe_url))) {
    // Our server read it, the browser cannot.
    if (!hasSecretsKey) return "browser_blocked";
    return { delivery: "server", viaGateway: true };
  }
  return { delivery: "browser", viaGateway: false };
};

/** How many recently used connections the Connect data rail lists. */
const RECENT_COUNT = 3;

/** Milliseconds since the epoch, or -Infinity for a time that does not parse, so those sort last. */
const usedAt = (connection: Connection): number => {
  const time = connection.last_used_at ? Date.parse(connection.last_used_at) : NaN;
  return Number.isNaN(time) ? -Infinity : time;
};

/** Most recently used first; `-Infinity - -Infinity` would be NaN, so equal times compare as equal outright. */
const byLastUse = (a: Connection, b: Connection): number => {
  const [x, y] = [usedAt(a), usedAt(b)];
  return x === y ? 0 : y > x ? 1 : -1;
};

/**
 * What the Connect data rail lists above All connections: every pinned connection by name, and the most
 * recently used of the others. Recent holds only connections used at least once: one never opened is not recent,
 * however few the others are.
 */
export const railSections = (items: Connection[]): { pinned: Connection[]; recent: Connection[] } => ({
  pinned: items.filter((c) => c.pinned).sort((a, b) => a.name.localeCompare(b.name)),
  recent: items
    .filter((c) => !c.pinned && !!c.last_used_at)
    .sort(byLastUse)
    .slice(0, RECENT_COUNT),
});

/**
 * "Shared with ..." naming the connection's grantees, organizations first, then teams, then people; null when it
 * is shared with nobody by name. Only explicit shares count: the members of the space it lives in are not named.
 */
export const audienceLabel = (
  c: Connection,
  t: (key: string, values?: Record<string, string>) => string
): string | null => {
  // The list hooks hand over core's answer unparsed; `sharedWithNames` reads a missing bucket as empty.
  const names = sharedWithNames(c);
  return names.length ? t("connection_shared_with", { audience: names.join(", ") }) : null;
};

/**
 * The line under a connection's name: its host, then who owns it when it is not the user's own, as the Content
 * page's details name an item's owner ("Owned by Ana Roth", "Owned by Planning"). The user's own lives in their
 * personal space. One without a space (a gallery connection) names nobody, and so does every one while the
 * personal space is not known yet, so the user's own never shows their name for a moment. `ownerFirst` where the
 * line is cut short (the rail): the owner is what tells two rows of one service apart.
 */
export const connectionSubtitle = (
  c: Connection,
  personalSpaceId: string | undefined,
  t: (key: string, values?: Record<string, string>) => string,
  ownerFirst = false
): string => {
  const owner = personalSpaceId && c.space_id && c.space_id !== personalSpaceId ? c.space_name : null;
  const ownedBy = owner ? t("owned_by", { name: owner }) : "";
  return (ownerFirst ? [ownedBy, c.host] : [c.host, ownedBy]).filter(Boolean).join(" · ");
};

/**
 * The query parameters the "address contains a key" hint looks for. Deliberately not the server's broad list
 * (`KEY_PARAM_NAMES`): its `sr`, `st`, `sp` or `auth` appear in ordinary addresses, where a hint would only alarm.
 */
export const HINT_PARAM_NAMES = ["key", "apikey", "api_key", "token", "access_token"] as const;

/**
 * Query parameters that can carry a credential, as goatlib's `connections.address.KEY_PARAM_NAMES` lists them
 * (signed Azure, S3 and Google Cloud links included). Compared without case, `-` or `_`.
 */
const KEY_PARAM_NAMES = [
  "key",
  "apikey",
  "api_key",
  "token",
  "access_token",
  "authkey",
  "auth",
  "subscription_key",
  "signature",
  "sig",
  "se",
  "sp",
  "sv",
  "sr",
  "st",
  "skoid",
  "x_amz_signature",
  "x_amz_credential",
  "x_amz_security_token",
  "x_goog_signature",
  "x_goog_credential",
];

/** The key a parameter name is compared by on the server: no case, no `-` or `_`. */
const fold = (name: string) => name.toLowerCase().replace(/[-_]/g, "");

const FOLDED_KEY_PARAMS = new Set(KEY_PARAM_NAMES.map(fold));

/** The decoded name of a raw query segment; as typed when it does not decode. */
const nameOf = (segment: string): string => {
  const raw = segment.split("=", 1)[0].replace(/\+/g, " ");
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
};

/**
 * The text before the query, the query's raw `&` segments and the fragment (with its `#`). Split by hand rather
 * than with `URL`, which would encode an XYZ template's `{z}` and so change the address.
 */
const splitQuery = (address: string): { base: string; segments: string[]; fragment: string } => {
  const hash = address.indexOf("#");
  const rest = hash < 0 ? address : address.slice(0, hash);
  const fragment = hash < 0 ? "" : address.slice(hash);
  const question = rest.indexOf("?");
  if (question < 0) return { base: rest, segments: [], fragment };
  const query = rest.slice(question + 1);
  return { base: rest.slice(0, question), segments: query ? query.split("&") : [], fragment };
};

/** The `HINT_PARAM_NAMES` the address's query carries, compared without case, each once, in the address's order. */
export const keyParamsIn = (address: string): string[] => {
  const found: string[] = [];
  for (const segment of splitQuery(address).segments) {
    const name = nameOf(segment).toLowerCase();
    const hint = HINT_PARAM_NAMES.find((entry) => entry === name);
    if (hint && !found.includes(hint)) found.push(hint);
  }
  return found;
};

/**
 * The address without any parameter that can carry a credential (the server's list, and `names`, in any
 * spelling), the rest exactly as typed: what a lookup by address may send, so a key never lands in a query string.
 */
export const withoutKeyParams = (address: string, names: string[] = []): string => {
  const { base, segments, fragment } = splitQuery(address);
  const named = new Set(names.map(fold));
  const kept = segments.filter((segment) => {
    const name = fold(nameOf(segment));
    return !FOLDED_KEY_PARAMS.has(name) && !named.has(name);
  });
  if (kept.length === segments.length) return address;
  return kept.length ? `${base}?${kept.join("&")}${fragment}` : `${base}${fragment}`;
};

/** Whether the address carries a user name or password before its host (`user:pass@`), with or without a scheme. */
export const hasUserInfo = (address: string): boolean => {
  const trimmed = address.trim();
  const scheme = /^[a-z][a-z0-9+.-]*:\/\//i.exec(trimmed);
  const rest = (scheme ? trimmed.slice(scheme[0].length) : trimmed).replace(/^\/\//, "");
  return /^[^/?#]*@/.test(rest);
};
