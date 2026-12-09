import * as z from "zod";

import { sharedWithSchema } from "@/lib/validations/content";

// Saved connections: core's connection routes (`/api/v2/connection`) and
// geoapi's gateway (`/connections/...`, `/layers/{id}/...`). Imports only
// `content.ts`: the layer and project schemas import this file.

export const connectionKind = z.enum(["wms", "wmts", "xyz", "cog", "wfs"]);
export const authKind = z.enum(["none", "basic", "api_key"]);
export const delivery = z.enum(["browser", "server"]);
export const connectionStatus = z.enum(["ok", "failed", "needs_sign_in", "unknown"]);
/** What a layer read says about drawing the layer from its connection. */
export const connectionLayerState = z.enum(["ok", "source_missing", "needs_sign_in", "no_longer_offered"]);
export const granteeType = z.enum(["user", "team", "organization"]);
export const connectionGrantRole = z.enum(["connection-viewer", "connection-editor"]);
/** Why the gateway could not describe a service. */
export const inspectFailure = z.enum([
  "invalid",
  "unreachable",
  "refused_sign_in",
  "unrecognised",
  "empty",
  "document_refused",
  "refused_address",
]);

/** A style the service offers for a layer's one service layer; its legend only for browser delivery. */
export const offeredStyleSchema = z.object({
  name: z.string(),
  title: z.string().nullable().optional(),
  legend_url: z.string().nullable().optional(),
});

/** What a layer read says about the layer's connection. */
export const connectionSummarySchema = z.object({
  id: z.string().uuid(),
  name: z.string(),
  kind: connectionKind,
  status: connectionStatus,
  delivery: delivery,
  allow_public: z.boolean(),
  trashed: z.boolean(),
});

/** A connection's display hint of its sign-in, for its owners and editors only: a user name, or a key's last four
 * characters (absent for a short key). */
export const secretHintSchema = z.object({
  username: z.string().optional(),
  key_last4: z.string().optional(),
});

/** A connection as core reads it: never its sign-in nor its stored service description. */
export const connectionSchema = z.object({
  id: z.string().uuid(),
  name: z.string(),
  description: z.string().nullable().optional(),
  kind: connectionKind,
  url: z.string(),
  config: z.record(z.unknown()).default({}),
  delivery: delivery,
  auth_kind: authKind,
  secret_hint: secretHintSchema.nullable().optional(),
  allow_public: z.boolean(),
  restricted: z.boolean(),
  status: connectionStatus,
  status_detail: z.string().nullable().optional(),
  checked_at: z.string().nullable().optional(),
  failing_since: z.string().nullable().optional(),
  gallery_id: z.string().nullable().optional(),
  user_id: z.string().uuid().nullable().optional(),
  space_id: z.string().uuid().nullable().optional(),
  folder_id: z.string().uuid().nullable().optional(),
  deleted_at: z.string().nullable().optional(),
  /** When the service description the gateway stores was read. */
  described_at: z.string().nullable(),
  created_at: z.string().nullable().optional(),
  updated_at: z.string().nullable().optional(),
  my_role: z.string().nullable().optional(),
  shared_with: sharedWithSchema.default({}),
  pinned: z.boolean().default(false),
  last_used_at: z.string().nullable().optional(),
  /** The address's host, "" when it has none. */
  host: z.string().default(""),
  /** The kind of space the connection lives in; none for a gallery connection. */
  space_kind: z.enum(["personal", "team", "organization"]).nullable().optional(),
  /** Who owns it: the team's or organization's name, or for a personal space its owner's name. */
  space_name: z.string().nullable().optional(),
});

export const connectionListSchema = z.object({
  items: z.array(connectionSchema),
  /** How many of `items` are failed or need a sign-in. */
  failing: z.number().int(),
});

export const connectionUsageSchema = z.object({
  layer_count: z.number().int(),
  project_count: z.number().int(),
});

/** What one live layer shows of the connection's service, for its editors (fixing an address). */
export const connectionLayerResourceSchema = z.object({
  layer_id: z.string().uuid(),
  data_type: z.string(),
  resource: z.record(z.unknown()),
  state: z.enum(["ok", "no_longer_offered", "source_missing"]),
});

// --- request bodies of core's connection routes --------------------------------------

/** A sign-in as typed; sent on create and apply only, never read back. */
export const connectionSecretSchema = z.object({
  username: z.string().optional(),
  password: z.string().optional(),
  key: z.string().optional(),
});

/** Non secret settings of a connection, kept as sent. In an apply a field sent as null is removed: `version`,
 * `title`, `layer_count` and any other key. `api_key_in` and `api_key_name` are never null (core refuses it); left
 * out, they keep their value. */
export const connectionConfigSchema = z
  .object({
    version: z.string().nullable().optional(),
    title: z.string().nullable().optional(),
    api_key_in: z.enum(["query", "header"]).optional(),
    api_key_name: z.string().optional(),
    layer_count: z.number().int().nullable().optional(),
  })
  .passthrough();

export const connectionCreateSchema = z.object({
  name: z.string().min(1).max(255),
  kind: connectionKind,
  url: z.string().min(1),
  space_id: z.string().uuid(),
  delivery: delivery,
  auth_kind: authKind.optional(),
  secret: connectionSecretSchema.nullable().optional(),
  config: connectionConfigSchema.optional(),
});

/** Rename (needs write), and "Can be shown in published projects" (needs share). */
export const connectionUpdateSchema = z.object({
  name: z.string().min(1).max(255).optional(),
  allow_public: z.boolean().optional(),
});

/** One live layer of a browser delivered connection after an address change. */
export const connectionApplyLayerSchema = z.object({
  layer_id: z.string().uuid(),
  offered: z.boolean(),
  url: z.string().nullable().optional(),
  legend_urls: z.array(z.string()).optional(),
  /** Null keeps the stored resource. */
  resource: z.record(z.unknown()).nullable().optional(),
  /** Null keeps the stored styles. */
  styles: z.array(offeredStyleSchema).nullable().optional(),
});

/** Change a connection's address, sign-in or delivery; a field left out or null keeps the stored value. */
export const connectionApplySchema = z.object({
  url: z.string().nullable().optional(),
  name: z.string().nullable().optional(),
  auth_kind: authKind.nullable().optional(),
  secret: connectionSecretSchema.nullable().optional(),
  config: connectionConfigSchema.nullable().optional(),
  delivery: delivery.nullable().optional(),
  layers: z.array(connectionApplyLayerSchema).optional(),
});

export const connectionApplyResultSchema = z.object({
  connection: connectionSchema,
  updated: z.number().int(),
  no_longer_offered: z.number().int(),
});

export const connectionShareCreateSchema = z.object({
  grantee_type: granteeType,
  grantee_id: z.string().uuid(),
  role: connectionGrantRole,
});

export const connectionGrantSchema = z.object({
  grantee_type: granteeType,
  grantee_id: z.string().uuid(),
  grantee_name: z.string(),
  role: z.string(),
});

export const connectionGrantsResponseSchema = z.object({
  grants: z.array(connectionGrantSchema),
});

// --- the service description (goatlib `ServiceDescription`, as a browser gets it) ----
// Every object passes unknown fields through: the browser posts the description back to
// the resolve route, and a field the gateway adds later must survive that round trip.

const bboxSchema = z.tuple([z.number(), z.number(), z.number(), z.number()]);

export const refusalSchema = z
  .object({
    reason: z.enum(["projection", "no_tiles", "format", "grid", "other_host"]),
    crs: z.array(z.string()).default([]),
  })
  .passthrough();

export const layerStyleSchema = z
  .object({
    name: z.string(),
    title: z.string().nullable().default(null),
    legend_url: z.string().nullable().default(null),
    is_default: z.boolean().default(false),
  })
  .passthrough();

export const tileGridSchema = z
  .object({
    tile_matrix_set: z.string(),
    prefix: z.string().default(""),
  })
  .passthrough();

/** The size in pixels of the images a WMS template asks for, which the map draws each at; none for the other kinds,
 * whose service decides it. */
const tileSize = z.number().int().positive().nullable().optional();

/** What the map loads for a layer in browser delivery: one tile template and its legends. */
export const mapRequestSchema = z
  .object({
    template: z.string(),
    legend_urls: z.array(z.string()).default([]),
    tile_size: tileSize,
  })
  .passthrough();

export const serviceLayerSchema = z
  .object({
    name: z.string(),
    title: z.string(),
    abstract: z.string().nullable().default(null),
    /** WGS84 west, south, east, north. */
    bbox: bboxSchema.nullable().default(null),
    crs: z.array(z.string()).default([]),
    styles: z.array(layerStyleSchema).default([]),
    formats: z.array(z.string()).default([]),
    group_id: z.string().default("root"),
    group_title: z.string().nullable().default(null),
    tile_matrix_sets: z.array(z.string()).default([]),
    grid: tileGridSchema.nullable().default(null),
    grids: z.array(tileGridSchema).default([]),
    resource_template: z.string().nullable().default(null),
    default_crs: z.string().nullable().default(null),
    /** WFS: prefix and URI of a prefixed type name. */
    namespace: z.tuple([z.string(), z.string()]).nullable().default(null),
    refusal: refusalSchema.nullable().default(null),
    /** Browser delivery only. */
    browser: mapRequestSchema.nullable().default(null),
  })
  .passthrough();

export const alsoWfsSchema = z
  .object({
    version: z.string().nullable().default(null),
    count: z.number().int(),
  })
  .passthrough();

export const serviceDescriptionSchema = z
  .object({
    kind: connectionKind,
    address: z.string(),
    title: z.string(),
    multiple: z.boolean(),
    mode: z.enum(["live", "copy"]),
    direct: z.boolean(),
    version: z.string().nullable().default(null),
    provider: z.string().nullable().default(null),
    layers: z.array(serviceLayerSchema).default([]),
    get_map_base: z.string().nullable().default(null),
    tile_kvp_base: z.string().nullable().default(null),
    /** WMS 1.3.0: the widest and highest image the service draws; the gateway asks smaller tiles of a service below
     * 512 px. */
    max_width: z.number().nullable().optional(),
    max_height: z.number().nullable().optional(),
    output_formats: z.array(z.string()).default([]),
    json_format: z.string().nullable().default(null),
    also_wfs: alsoWfsSchema.nullable().default(null),
    paging: z.boolean().default(false),
    count_default: z.number().int().nullable().default(null),
    /** The layers a pasted GetMap address names that the service offers, in that order. */
    preselect: z.array(z.string()).default([]),
  })
  .passthrough();

// --- the gateway's routes --------------------------------------------------------------

/** A document the browser fetched for the gateway: its raw bytes in base64, or how the request failed. */
export const courierDocumentSchema = z.object({
  url: z.string(),
  status: z.number().int().nullable().optional(),
  body_base64: z.string().nullable().optional(),
  content_type: z.string().nullable().optional(),
  failure: z.literal("network").nullable().optional(),
});

/** The body of `POST /connections/inspect`. Sent as built: an `auth_kind` named changes what the request means. */
export const inspectRequestSchema = z.object({
  url: z.string().min(1),
  kind: connectionKind.optional(),
  /** Left out: no sign-in, or a saved connection's stored one. */
  auth_kind: authKind.optional(),
  username: z.string().optional(),
  password: z.string().optional(),
  key: z.string().optional(),
  api_key_in: z.enum(["query", "header"]).optional(),
  api_key_name: z.string().optional(),
  connection_id: z.string().optional(),
  delivery: delivery.optional(),
  documents: z.array(courierDocumentSchema).optional(),
  /** Read the service even when a stored description exists. */
  refresh: z.boolean().optional(),
});

export const inspectResultSchema = z.object({
  state: z.enum(["described", "need_documents", "failed"]),
  /** The documents the browser fetches and posts back. */
  need: z.array(z.string()).default([]),
  description: serviceDescriptionSchema.nullable().optional(),
  fetched_by: z.enum(["server", "browser", "stored"]).nullable(),
  described_at: z.string().nullable().optional(),
  /** What the browser probes to choose the delivery. */
  probe_url: z.string().nullable().optional(),
  failure: inspectFailure.nullable().optional(),
  upstream_status: z.number().int().nullable().optional(),
  /** The service's own error text, redacted. */
  detail: z.string().nullable().optional(),
});

export const resolvedLayerSchema = z.object({
  offered: z.boolean(),
  url: z.string().nullable().optional(),
  legend_urls: z.array(z.string()).default([]),
  resource: z.record(z.unknown()).nullable().optional(),
  styles: z.array(offeredStyleSchema).default([]),
  /** The size of the images `url` asks for (WMS). */
  tile_size: tileSize,
});

export const resolveResultSchema = z.object({
  results: z.array(resolvedLayerSchema),
});

/** Signed paths relative to geoapi's root; both stop working at `expires_at` (epoch seconds). Without it, a caller
 * assumes the gateway's usual lifetime. */
export const layerAccessSchema = z.object({
  tiles: z.string(),
  legends: z.array(z.string()).default([]),
  expires_at: z.number().optional(),
  /** The size of the images the tile path answers with (WMS). */
  tile_size: tileSize,
});

export const boundsReadSchema = z.object({
  state: z.enum(["described", "need_documents", "failed"]),
  /** WGS84 west, south, east, north. */
  bbox: bboxSchema.nullable().optional(),
  need: z.array(z.string()).default([]),
});

export type ConnectionKind = z.infer<typeof connectionKind>;
export type AuthKind = z.infer<typeof authKind>;
export type Delivery = z.infer<typeof delivery>;
export type ConnectionStatus = z.infer<typeof connectionStatus>;
export type ConnectionLayerState = z.infer<typeof connectionLayerState>;
export type GranteeType = z.infer<typeof granteeType>;
export type InspectFailure = z.infer<typeof inspectFailure>;
export type OfferedStyle = z.infer<typeof offeredStyleSchema>;
export type ConnectionSummary = z.infer<typeof connectionSummarySchema>;
export type Connection = z.infer<typeof connectionSchema>;
export type ConnectionList = z.infer<typeof connectionListSchema>;
export type ConnectionUsage = z.infer<typeof connectionUsageSchema>;
export type ConnectionLayerResource = z.infer<typeof connectionLayerResourceSchema>;
export type ConnectionCreate = z.infer<typeof connectionCreateSchema>;
export type ConnectionUpdate = z.infer<typeof connectionUpdateSchema>;
export type ConnectionApplyLayer = z.infer<typeof connectionApplyLayerSchema>;
export type ConnectionApply = z.infer<typeof connectionApplySchema>;
export type ConnectionApplyResult = z.infer<typeof connectionApplyResultSchema>;
export type ConnectionShareCreate = z.infer<typeof connectionShareCreateSchema>;
export type ConnectionGrant = z.infer<typeof connectionGrantSchema>;
export type ConnectionGrantsResponse = z.infer<typeof connectionGrantsResponseSchema>;
export type ServiceDescription = z.infer<typeof serviceDescriptionSchema>;
export type ServiceLayer = z.infer<typeof serviceLayerSchema>;
export type CourierDocument = z.infer<typeof courierDocumentSchema>;
export type InspectRequest = z.infer<typeof inspectRequestSchema>;
export type InspectResult = z.infer<typeof inspectResultSchema>;
export type ResolvedLayer = z.infer<typeof resolvedLayerSchema>;
export type LayerAccess = z.infer<typeof layerAccessSchema>;
export type BoundsRead = z.infer<typeof boundsReadSchema>;
