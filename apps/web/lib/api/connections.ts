// Saved connections: core's connection routes, and geoapi's gateway that reads a service, builds browser templates
// and hands out signed paths for layers drawn through GOAT.
import { mutate } from "swr";

import { apiErrorOf } from "@/lib/api/apiError";
import { fetcher, getAccessToken } from "@/lib/api/fetcher";
import { useAuthedSWR } from "@/lib/api/useAuthedSWR";
import { GEOAPI_BASE_URL } from "@/lib/constants";
import type {
  BoundsRead,
  Connection,
  ConnectionApply,
  ConnectionApplyResult,
  ConnectionCreate,
  ConnectionGrantsResponse,
  ConnectionKind,
  ConnectionLayerResource,
  ConnectionList,
  ConnectionShareCreate,
  ConnectionUpdate,
  ConnectionUsage,
  CourierDocument,
  GranteeType,
  InspectRequest,
  InspectResult,
  LayerAccess,
  ResolvedLayer,
  ServiceDescription,
} from "@/lib/validations/connection";
import {
  boundsReadSchema,
  connectionApplyResultSchema,
  connectionGrantsResponseSchema,
  connectionSchema,
  inspectResultSchema,
  layerAccessSchema,
  resolveResultSchema,
} from "@/lib/validations/connection";

export const CONNECTIONS_API_BASE_URL = new URL("api/v2/connection", process.env.NEXT_PUBLIC_API_URL).href;

/** SWR key matcher for every connection list and read, as `matchesContentFeedKey`. */
export const matchesConnectionsKey = (key: unknown): boolean => {
  const url = Array.isArray(key) ? key[0] : key;
  return typeof url === "string" && url.startsWith(CONNECTIONS_API_BASE_URL);
};

/** Refresh every connection list and read after a change. */
export const refreshConnections = () => mutate(matchesConnectionsKey);

/** A geoapi address from a path relative to its root, such as the signed paths of `getLayerAccess`. Plain
 * concatenation: `new URL` would encode the `{z}`, `{x}` and `{y}` placeholders. */
export const gatewayUrl = (path: string): string => `${GEOAPI_BASE_URL}${path}`;

/** Sends a request with the signed-in user's token, and none without one (a viewer of a published project). The
 * body goes as JSON, exactly as given. */
const send = async (url: string, method: string, body?: unknown): Promise<Response> => {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const token = await getAccessToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return fetch(url, { method, headers, ...(body !== undefined ? { body: JSON.stringify(body) } : {}) });
};

/** The response of a request that must succeed; an ApiError with the status and `detail` otherwise. */
const ok = async (url: string, method: string, body?: unknown): Promise<Response> => {
  const response = await send(url, method, body);
  if (!response.ok) throw await apiErrorOf(response);
  return response;
};

const connectionUrl = (id: string, path = "") => `${CONNECTIONS_API_BASE_URL}/${id}${path}`;

// --- hooks ---------------------------------------------------------------------------

export type UseConnectionsParams = {
  scope?: "all" | "mine" | "shared";
  /** Part of the name, type or address. */
  search?: string;
  /** Only connections with this address; send it without any key parameter. */
  url?: string;
  kind?: ConnectionKind;
};

/** The connections the caller can use; null asks nothing. */
export const useConnections = (params?: UseConnectionsParams | null) => {
  const query = Object.fromEntries(Object.entries(params ?? {}).filter(([, value]) => value !== undefined));
  const key =
    params === null
      ? null
      : Object.keys(query).length
        ? [CONNECTIONS_API_BASE_URL, query]
        : CONNECTIONS_API_BASE_URL;
  const { data, isLoading, error, mutate } = useAuthedSWR<ConnectionList>(key, fetcher);
  return { connections: data?.items ?? [], failing: data?.failing ?? 0, isLoading, isError: error, mutate };
};

export const useConnection = (id?: string) => {
  const { data, isLoading, error, mutate } = useAuthedSWR<Connection>(id ? connectionUrl(id) : null, fetcher);
  return { connection: data, isLoading, isError: error, mutate };
};

/** How many live layers and projects use the connection. */
export const useConnectionUsage = (id?: string) => {
  const { data, isLoading, error, mutate } = useAuthedSWR<ConnectionUsage>(
    id ? connectionUrl(id, "/usage") : null,
    fetcher
  );
  return { usage: data, isLoading, isError: error, mutate };
};

/** What each live layer shows of the service, for the connection's editors (fixing an address). */
export const useConnectionLayers = (id?: string) => {
  const { data, isLoading, error, mutate } = useAuthedSWR<ConnectionLayerResource[]>(
    id ? connectionUrl(id, "/layers") : null,
    fetcher
  );
  return { layers: data ?? [], isLoading, isError: error, mutate };
};

/** Who the connection is shared with, for those who may share it. */
export const useConnectionGrants = (id?: string | null) => {
  const { data, isLoading, error, mutate } = useAuthedSWR<ConnectionGrantsResponse>(
    id ? connectionUrl(id, "/share") : null,
    fetcher
  );
  return { grants: data?.grants ?? [], isLoading, isError: error, mutate };
};

// --- calls to core -------------------------------------------------------------------

export const createConnection = async (body: ConnectionCreate): Promise<Connection> => {
  const response = await ok(CONNECTIONS_API_BASE_URL, "POST", body);
  return connectionSchema.parse(await response.json());
};

export const updateConnection = async (id: string, body: ConnectionUpdate): Promise<Connection> => {
  const response = await ok(connectionUrl(id), "PATCH", body);
  return connectionSchema.parse(await response.json());
};

/** Moves the connection to the trash. */
export const deleteConnection = async (id: string): Promise<void> => {
  await ok(connectionUrl(id), "DELETE");
};

/** Changes the address, sign-in or delivery, and every layer drawn from the connection with it. */
export const applyConnection = async (id: string, body: ConnectionApply): Promise<ConnectionApplyResult> => {
  const response = await ok(connectionUrl(id, "/apply"), "POST", body);
  return connectionApplyResultSchema.parse(await response.json());
};

export const setConnectionPinned = async (id: string, pinned: boolean): Promise<void> => {
  await ok(connectionUrl(id, "/pin"), "PUT", { pinned });
};

/** Notes that the caller opened the connection or added layers from it. */
export const markConnectionUsed = async (id: string): Promise<void> => {
  await ok(connectionUrl(id, "/used"), "POST");
};

/** The longest status detail core takes, in characters (code points). */
const STATUS_DETAIL_MAX = 300;

/** A status detail core takes: each run of control characters one space, a lone surrogate (half of a character
 * outside the basic plane) the replacement character, cut to `STATUS_DETAIL_MAX` characters without splitting one.
 * Core refuses any of these with a 422, which would lose the whole report. */
const statusDetail = (detail: string): string =>
  Array.from(detail.replace(/[\u0000-\u001f\u007f]+/g, " ").trim(), (point) =>
    /^[\ud800-\udfff]$/.test(point) ? "\ufffd" : point
  )
    .slice(0, STATUS_DETAIL_MAX)
    .join("");

/** Whether a browser delivered service answered the browser's own request. */
export const reportConnectionStatus = async (
  id: string,
  status: "ok" | "failed",
  detail?: string
): Promise<void> => {
  const text = detail === undefined ? "" : statusDetail(detail);
  await ok(connectionUrl(id, "/status"), "POST", { status, ...(text ? { detail: text } : {}) });
};

/** Gives a person, team or the organization a role on the connection; answers with every grant. */
export const shareConnectionGrant = async (
  id: string,
  grant: ConnectionShareCreate
): Promise<ConnectionGrantsResponse> => {
  const response = await ok(connectionUrl(id, "/share"), "POST", grant);
  return connectionGrantsResponseSchema.parse(await response.json());
};

export const deleteConnectionGrant = async (
  id: string,
  granteeType: GranteeType,
  granteeId: string
): Promise<void> => {
  await ok(connectionUrl(id, `/share/${granteeType}/${granteeId}`), "DELETE");
};

// --- calls to the gateway ------------------------------------------------------------

/** What a service offers, read by our server, from the browser's documents (`need_documents`; see
 * `inspectWithCourier`) or from a saved connection's stored description. */
export const inspectService = async (body: InspectRequest): Promise<InspectResult> => {
  const response = await ok(gatewayUrl("/connections/inspect"), "POST", body);
  return inspectResultSchema.parse(await response.json());
};

/** The service layers a resource names: a WMS resource's `layers`, a WMTS resource's `layer`, a WFS resource's
 * `type_name`; none for an address that is itself the layer. */
const namedLayers = ({ layers, layer, type_name }: Record<string, unknown>): string[] => [
  ...(Array.isArray(layers) ? layers.filter((name): name is string => typeof name === "string") : []),
  ...(typeof layer === "string" ? [layer] : []),
  ...(typeof type_name === "string" ? [type_name] : []),
];

/** What the map loads for each resource of a browser delivered service. The gateway looks up only the layers the
 * resources name, so the description goes with those layers alone: a large service's whole list would make the body
 * larger than the route takes. */
export const resolveLayers = async (
  description: ServiceDescription,
  resources: Record<string, unknown>[]
): Promise<ResolvedLayer[]> => {
  const named = new Set(resources.flatMap(namedLayers));
  const posted = { ...description, layers: description.layers.filter((layer) => named.has(layer.name)) };
  const response = await ok(gatewayUrl("/connections/resolve"), "POST", { description: posted, resources });
  return resolveResultSchema.parse(await response.json()).results;
};

/** The signed tile and legend paths of a layer drawn through GOAT; `style` is the service style the project layer
 * chose, none for the service's default. */
export const getLayerAccess = async (layerId: string, opts?: { style?: string }): Promise<LayerAccess> => {
  const query = opts?.style ? `?${new URLSearchParams({ style: opts.style })}` : "";
  const response = await ok(gatewayUrl(`/layers/${layerId}/access${query}`), "GET");
  return layerAccessSchema.parse(await response.json());
};

/** The signed paths that preview service layers of a connection drawn through GOAT, in one map request: one style per
 * layer ("" for its default), or none for every default. */
export const getConnectionPreviewAccess = async (
  id: string,
  { layers, styles }: { layers: string[]; styles?: string[] }
): Promise<LayerAccess> => {
  const query = new URLSearchParams({ layers: layers.join(",") });
  if (styles?.length) query.set("styles", styles.join(","));
  const response = await ok(gatewayUrl(`/connections/${id}/access?${query}`), "GET");
  return layerAccessSchema.parse(await response.json());
};

/** The WGS84 box of a connection layer stored without an extent; the courier's documents when the gateway asked for
 * them (see `boundsWithCourier`). */
export const getLayerBounds = async (layerId: string, documents?: CourierDocument[]): Promise<BoundsRead> => {
  const response = await ok(gatewayUrl(`/layers/${layerId}/bounds`), "POST", { documents: documents ?? [] });
  return boundsReadSchema.parse(await response.json());
};
