import { beforeEach, describe, expect, it, vi } from "vitest";

import { detailOf, statusOf } from "@/lib/api/apiError";
import {
  CONNECTIONS_API_BASE_URL,
  applyConnection,
  createConnection,
  deleteConnection,
  deleteConnectionGrant,
  gatewayUrl,
  getConnectionPreviewAccess,
  getLayerAccess,
  getLayerBounds,
  inspectService,
  markConnectionUsed,
  matchesConnectionsKey,
  refreshConnections,
  reportConnectionStatus,
  resolveLayers,
  setConnectionPinned,
  shareConnectionGrant,
  updateConnection,
  useConnection,
  useConnectionGrants,
  useConnectionLayers,
  useConnectionUsage,
  useConnections,
} from "@/lib/api/connections";
import {
  connectionConfigSchema,
  connectionSchema,
  layerAccessSchema,
  serviceDescriptionSchema,
} from "@/lib/validations/connection";
import { contentItemSchema } from "@/lib/validations/content";
import { createRasterLayerSchema } from "@/lib/validations/layer";
import { projectLayerSchema } from "@/lib/validations/project";

const { useAuthedSWRMock, getAccessTokenMock, mutateMock } = vi.hoisted(() => ({
  useAuthedSWRMock: vi.fn(),
  getAccessTokenMock: vi.fn(),
  mutateMock: vi.fn(),
}));
vi.mock("@/lib/api/useAuthedSWR", () => ({ useAuthedSWR: useAuthedSWRMock }));
vi.mock("@/lib/api/fetcher", () => ({
  getAccessToken: getAccessTokenMock,
  fetcher: vi.fn(),
  apiRequestAuth: vi.fn(),
}));
vi.mock("swr", () => ({ mutate: mutateMock }));

const API = "http://localhost:8000/api/v2/connection";
const GEOAPI = "http://localhost:8100";
const ID = "11111111-1111-4111-8111-111111111111";
const SPACE = "22222222-2222-4222-8222-222222222222";
const TEAM = "33333333-3333-4333-8333-333333333333";
const LAYER = "44444444-4444-4444-8444-444444444444";

const connectionRead = {
  id: ID,
  name: "Basemap",
  description: null,
  kind: "wms",
  url: "https://geo.example.org/wms",
  config: { version: "1.3.0" },
  delivery: "browser",
  auth_kind: "none",
  secret_hint: null,
  allow_public: false,
  restricted: false,
  status: "ok",
  status_detail: null,
  checked_at: null,
  failing_since: null,
  gallery_id: null,
  user_id: "55555555-5555-4555-8555-555555555555",
  space_id: SPACE,
  folder_id: "66666666-6666-4666-8666-666666666666",
  deleted_at: null,
  described_at: "2026-11-15T09:00:00Z",
  created_at: "2026-11-15T08:00:00Z",
  updated_at: "2026-11-15T08:00:00Z",
  my_role: "owner",
  shared_with: { teams: [], organizations: [], users: [] },
  pinned: false,
  last_used_at: null,
  host: "geo.example.org",
};

const fetchMock = vi.fn();

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const noContent = () => new Response(null, { status: 204 });

/** The URL, method, headers and parsed JSON body of the last fetch. */
const lastRequest = () => {
  const [url, init = {}] = fetchMock.mock.calls.at(-1) as [string, RequestInit | undefined];
  const headers = (init.headers ?? {}) as Record<string, string>;
  return {
    url,
    method: init.method ?? "GET",
    headers,
    body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
  };
};

/** The SWR key a hook asks for. Named `use…` so the rules-of-hooks lint accepts a wrapper that calls a hook. */
const useKeyOf = (useHook: () => unknown) => {
  useHook();
  return useAuthedSWRMock.mock.calls.at(-1)?.[0];
};

beforeEach(() => {
  useAuthedSWRMock.mockReset().mockReturnValue({ data: undefined, isLoading: true, mutate: vi.fn() });
  getAccessTokenMock.mockReset().mockResolvedValue("token-1");
  mutateMock.mockReset();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

describe("connection hooks", () => {
  it("lists from core's connection route", () => {
    expect(CONNECTIONS_API_BASE_URL).toBe(API);
    expect(useKeyOf(() => useConnections())).toBe(API);
  });

  it("sends the filters it is given and leaves unset ones out", () => {
    expect(
      useKeyOf(() =>
        useConnections({ scope: "mine", search: undefined, url: "https://geo.example.org/wms", kind: "wms" })
      )
    ).toEqual([API, { scope: "mine", url: "https://geo.example.org/wms", kind: "wms" }]);
  });

  it("asks nothing for a null filter", () => {
    expect(useKeyOf(() => useConnections(null))).toBeNull();
  });

  it("reads one connection, its usage, its layers and its grants", () => {
    expect(useKeyOf(() => useConnection(ID))).toBe(`${API}/${ID}`);
    expect(useKeyOf(() => useConnectionUsage(ID))).toBe(`${API}/${ID}/usage`);
    expect(useKeyOf(() => useConnectionLayers(ID))).toBe(`${API}/${ID}/layers`);
    expect(useKeyOf(() => useConnectionGrants(ID))).toBe(`${API}/${ID}/share`);
  });

  it("asks nothing without an id", () => {
    expect(useKeyOf(() => useConnection(undefined))).toBeNull();
    expect(useKeyOf(() => useConnectionUsage(undefined))).toBeNull();
    expect(useKeyOf(() => useConnectionLayers(undefined))).toBeNull();
    expect(useKeyOf(() => useConnectionGrants(null))).toBeNull();
  });

  it("refreshes every connection list and read by prefix", () => {
    refreshConnections();
    expect(mutateMock).toHaveBeenCalledWith(matchesConnectionsKey);
    expect(matchesConnectionsKey(API)).toBe(true);
    expect(matchesConnectionsKey([API, { scope: "mine" }])).toBe(true);
    expect(matchesConnectionsKey(`${API}/${ID}/usage`)).toBe(true);
    expect(matchesConnectionsKey("http://localhost:8000/api/v2/layer")).toBe(false);
  });
});

describe("connection calls to core", () => {
  it("creates a connection", async () => {
    fetchMock.mockResolvedValue(json(connectionRead, 201));
    const body = {
      name: "Basemap",
      kind: "wms" as const,
      url: "https://geo.example.org/wms",
      space_id: SPACE,
      delivery: "browser" as const,
    };
    const created = await createConnection(body);
    expect(lastRequest()).toMatchObject({ url: API, method: "POST", body });
    expect(lastRequest().headers).toMatchObject({
      Authorization: "Bearer token-1",
      "Content-Type": "application/json",
    });
    expect(created.id).toBe(ID);
    expect(created.described_at).toBe("2026-11-15T09:00:00Z");
  });

  it("renames a connection", async () => {
    fetchMock.mockResolvedValue(json({ ...connectionRead, name: "Aerial" }));
    const updated = await updateConnection(ID, { name: "Aerial" });
    expect(lastRequest()).toMatchObject({ url: `${API}/${ID}`, method: "PATCH", body: { name: "Aerial" } });
    expect(updated.name).toBe("Aerial");
  });

  it("moves a connection to the trash", async () => {
    fetchMock.mockResolvedValue(noContent());
    await deleteConnection(ID);
    expect(lastRequest()).toMatchObject({ url: `${API}/${ID}`, method: "DELETE" });
  });

  it("applies a new address", async () => {
    fetchMock.mockResolvedValue(json({ connection: connectionRead, updated: 2, no_longer_offered: 1 }));
    const body = {
      url: "https://geo.example.org/wms2",
      layers: [{ layer_id: LAYER, offered: false }],
    };
    const result = await applyConnection(ID, body);
    expect(lastRequest()).toMatchObject({ url: `${API}/${ID}/apply`, method: "POST", body });
    expect(result).toMatchObject({ updated: 2, no_longer_offered: 1, connection: { id: ID } });
  });

  it("pins and unpins", async () => {
    fetchMock.mockResolvedValue(noContent());
    await setConnectionPinned(ID, true);
    expect(lastRequest()).toMatchObject({ url: `${API}/${ID}/pin`, method: "PUT", body: { pinned: true } });
    fetchMock.mockResolvedValue(noContent());
    await setConnectionPinned(ID, false);
    expect(lastRequest().body).toEqual({ pinned: false });
  });

  it("notes a use", async () => {
    fetchMock.mockResolvedValue(noContent());
    await markConnectionUsed(ID);
    expect(lastRequest()).toMatchObject({ url: `${API}/${ID}/used`, method: "POST" });
  });

  it("reports a browser's status, with the detail only when there is one", async () => {
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "failed", "Layer x unknown");
    expect(lastRequest()).toMatchObject({
      url: `${API}/${ID}/status`,
      method: "POST",
      body: { status: "failed", detail: "Layer x unknown" },
    });
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "ok");
    expect(lastRequest().body).toEqual({ status: "ok" });
  });

  it("sends a status detail core accepts: no control characters, at most 300 characters", async () => {
    // Core refuses either with a 422, and the report would be lost.
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "failed", "Tile failed:\r\n\tHTTP 500\u0000");
    expect(lastRequest().body).toEqual({ status: "failed", detail: "Tile failed: HTTP 500" });
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "failed", "x".repeat(400));
    expect(lastRequest().body.detail).toHaveLength(300);
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "failed", "\n");
    expect(lastRequest().body).toEqual({ status: "failed" });
  });

  it("cuts a status detail by characters and never leaves half of one", async () => {
    // Core counts characters, and refuses a lone surrogate (half of an emoji) with a 422.
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "failed", `${"x".repeat(299)}\u{1F600}y`);
    expect(lastRequest().body.detail).toBe(`${"x".repeat(299)}\u{1F600}`);
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "failed", `${"x".repeat(300)}\u{1F600}`);
    expect(lastRequest().body.detail).toBe("x".repeat(300));
    fetchMock.mockResolvedValue(noContent());
    await reportConnectionStatus(ID, "failed", "a\ud83db\ude00c");
    expect(lastRequest().body.detail).toBe("a\ufffdb\ufffdc");
  });

  it("shares with a team and removes the grant", async () => {
    const grant = { grantee_type: "team" as const, grantee_id: TEAM, role: "connection-viewer" as const };
    fetchMock.mockResolvedValue(json({ grants: [{ ...grant, grantee_name: "Team A" }] }));
    const result = await shareConnectionGrant(ID, grant);
    expect(lastRequest()).toMatchObject({ url: `${API}/${ID}/share`, method: "POST", body: grant });
    expect(result.grants[0].grantee_name).toBe("Team A");

    fetchMock.mockResolvedValue(noContent());
    await deleteConnectionGrant(ID, "team", TEAM);
    expect(lastRequest()).toMatchObject({ url: `${API}/${ID}/share/team/${TEAM}`, method: "DELETE" });
  });

  it("throws the status and core's detail of a refused call", async () => {
    fetchMock.mockResolvedValue(
      json({ detail: "Only a connection the browser loads directly takes a status report" }, 409)
    );
    const error = await reportConnectionStatus(ID, "ok").catch((caught: unknown) => caught);
    expect(statusOf(error)).toBe(409);
    expect(detailOf(error)).toBe("Only a connection the browser loads directly takes a status report");
  });
});

const description = {
  kind: "wms",
  address: "https://geo.example.org/wms",
  title: "Geo",
  multiple: true,
  mode: "live",
  direct: false,
  layers: [{ name: "roads", title: "Roads" }],
};

describe("gateway calls to geoapi", () => {
  it("inspects with the body exactly as given", async () => {
    fetchMock.mockResolvedValue(
      json({ state: "described", need: [], description, fetched_by: "server", probe_url: null })
    );
    const body = { url: "https://geo.example.org/wms", kind: "wms" as const };
    const result = await inspectService(body);
    expect(lastRequest()).toMatchObject({ url: `${GEOAPI}/connections/inspect`, method: "POST" });
    // No defaults added: an auth_kind would change what the request means.
    expect(lastRequest().body).toEqual(body);
    expect(lastRequest().headers.Authorization).toBe("Bearer token-1");
    expect(result.state).toBe("described");
    expect(result.description?.layers[0].styles).toEqual([]);
  });

  it("resolves resources into browser templates", async () => {
    const resolved = {
      offered: true,
      url: "https://geo.example.org/wms?LAYERS=roads",
      legend_urls: [],
      resource: { layers: ["roads"] },
      styles: [{ name: "default", title: null, legend_url: null }],
    };
    fetchMock.mockResolvedValue(json({ results: [resolved] }));
    const parsed = serviceDescriptionSchema.parse(description);
    const results = await resolveLayers(parsed, [{ layers: ["roads"] }]);
    expect(lastRequest()).toMatchObject({
      url: `${GEOAPI}/connections/resolve`,
      method: "POST",
      body: { description: parsed, resources: [{ layers: ["roads"] }] },
    });
    expect(results).toEqual([resolved]);
  });

  it("posts only the layers the resources name, so a large service's description stays small", async () => {
    fetchMock.mockResolvedValue(json({ results: [] }));
    // A service of 6,000 layers, each with an abstract, styles and the browser's map request.
    const layers = Array.from({ length: 6000 }, (_, n) => ({
      name: `layer_${n}`,
      title: `Layer ${n}`,
      abstract: "A".repeat(400),
      styles: [{ name: "default", title: "Default", legend_url: `https://geo.example.org/legend/${n}.png` }],
      browser: {
        template: `https://geo.example.org/wms?LAYERS=layer_${n}&BBOX={bbox-epsg-3857}`,
        legend_urls: [],
      },
    }));
    const big = serviceDescriptionSchema.parse({ ...description, layers });
    const resources = [{ layers: ["layer_3", "layer_7"] }, { layers: ["layer_3"], styles: ["default"] }];

    await resolveLayers(big, resources);

    const [, init] = fetchMock.mock.calls.at(-1) as [string, RequestInit];
    const sent = String(init.body);
    expect(sent.length).toBeLessThan(10_000);
    const { description: posted, resources: postedResources } = JSON.parse(sent);
    expect(posted.layers.map((layer: { name: string }) => layer.name)).toEqual(["layer_3", "layer_7"]);
    // Everything but the layers goes as it is, and so do the resources.
    expect({ ...posted, layers: [] }).toEqual({ ...big, layers: [] });
    expect(postedResources).toEqual(resources);
  });

  it("posts the named WMTS layer and WFS feature type, and no layer for an address that is itself one", async () => {
    fetchMock.mockImplementation(async () => json({ results: [] }));
    const layers = ["a", "b", "c"].map((name) => ({ name, title: name }));
    const wmts = serviceDescriptionSchema.parse({ ...description, kind: "wmts", layers });
    await resolveLayers(wmts, [{ layer: "b" }]);
    expect(lastRequest().body.description.layers.map((layer: { name: string }) => layer.name)).toEqual(["b"]);

    const wfs = serviceDescriptionSchema.parse({ ...description, kind: "wfs", layers });
    await resolveLayers(wfs, [{ type_name: "c" }]);
    expect(lastRequest().body.description.layers.map((layer: { name: string }) => layer.name)).toEqual(["c"]);

    const direct = serviceDescriptionSchema.parse({ ...description, kind: "xyz", direct: true, layers });
    await resolveLayers(direct, [{}]);
    expect(lastRequest().body.description.layers).toEqual([]);
  });

  it("asks a layer's access with the token", async () => {
    fetchMock.mockResolvedValue(
      json({ tiles: "/layers/x/proxy/tiles/{z}/{x}/{y}?v=1", legends: [], expires_at: 1 })
    );
    const access = await getLayerAccess(LAYER);
    expect(lastRequest()).toMatchObject({ url: `${GEOAPI}/layers/${LAYER}/access`, method: "GET" });
    expect(lastRequest().headers.Authorization).toBe("Bearer token-1");
    expect(access.tiles).toBe("/layers/x/proxy/tiles/{z}/{x}/{y}?v=1");
  });

  it("asks a layer's access without a token for a public viewer", async () => {
    getAccessTokenMock.mockResolvedValue(null);
    fetchMock.mockResolvedValue(json({ tiles: "/t/{z}/{x}/{y}", legends: [], expires_at: 1 }));
    await getLayerAccess(LAYER);
    expect(lastRequest().headers).not.toHaveProperty("Authorization");
  });

  it("names the style only when one is chosen", async () => {
    fetchMock.mockResolvedValue(json({ tiles: "/t/{z}/{x}/{y}", legends: [], expires_at: 1 }));
    await getLayerAccess(LAYER, { style: "night" });
    expect(lastRequest().url).toBe(`${GEOAPI}/layers/${LAYER}/access?style=night`);
    fetchMock.mockResolvedValue(json({ tiles: "/t/{z}/{x}/{y}", legends: [], expires_at: 1 }));
    await getLayerAccess(LAYER, { style: "" });
    expect(lastRequest().url).toBe(`${GEOAPI}/layers/${LAYER}/access`);
  });

  it("throws the gateway's refusal of a layer's access", async () => {
    getAccessTokenMock.mockResolvedValue(null);
    fetchMock.mockResolvedValue(json({ detail: "not_shared_for_public_use" }, 403));
    const error = await getLayerAccess(LAYER).catch((caught: unknown) => caught);
    expect(statusOf(error)).toBe(403);
    expect(detailOf(error)).toBe("not_shared_for_public_use");
  });

  it("asks a connection's preview with the layers and styles joined by commas", async () => {
    fetchMock.mockResolvedValue(json({ tiles: "/p/{z}/{x}/{y}", legends: ["/l/0"], expires_at: 1 }));
    const access = await getConnectionPreviewAccess(ID, {
      layers: ["roads", "rivers"],
      styles: ["", "night"],
    });
    const url = new URL(lastRequest().url);
    expect(`${url.origin}${url.pathname}`).toBe(`${GEOAPI}/connections/${ID}/access`);
    expect(url.searchParams.get("layers")).toBe("roads,rivers");
    expect(url.searchParams.get("styles")).toBe(",night");
    expect(access.legends).toEqual(["/l/0"]);
  });

  it("sends no styles for a preview in every default style", async () => {
    fetchMock.mockResolvedValue(json({ tiles: "/p/{z}/{x}/{y}", legends: [], expires_at: 1 }));
    await getConnectionPreviewAccess(ID, { layers: ["roads"] });
    expect(new URL(lastRequest().url).searchParams.has("styles")).toBe(false);
  });

  it("asks a layer's bounds, with the courier's documents when there are some", async () => {
    fetchMock.mockResolvedValue(json({ state: "described", bbox: [5, 47, 15, 55], need: [] }));
    const bounds = await getLayerBounds(LAYER);
    expect(lastRequest()).toMatchObject({
      url: `${GEOAPI}/layers/${LAYER}/bounds`,
      method: "POST",
      body: { documents: [] },
    });
    expect(bounds.bbox).toEqual([5, 47, 15, 55]);

    const documents = [
      { url: "https://geo.example.org/wms?REQUEST=GetCapabilities", failure: "network" as const },
    ];
    fetchMock.mockResolvedValue(json({ state: "failed", bbox: null, need: [] }));
    await getLayerBounds(LAYER, documents);
    expect(lastRequest().body).toEqual({ documents });
  });

  it("builds a gateway address without encoding its placeholders", () => {
    expect(gatewayUrl("/layers/x/proxy/tiles/{z}/{x}/{y}?v=1")).toBe(
      `${GEOAPI}/layers/x/proxy/tiles/{z}/{x}/{y}?v=1`
    );
  });
});

describe("connection schemas", () => {
  it("reads a connection as core sends it", () => {
    const parsed = connectionSchema.parse({ ...connectionRead, secret_hint: { key_last4: "abcd" } });
    expect(parsed.secret_hint).toEqual({ key_last4: "abcd" });
    expect(parsed.described_at).toBe("2026-11-15T09:00:00Z");
  });

  it("fills a description's defaults and keeps fields it does not know", () => {
    const parsed = serviceDescriptionSchema.parse({ ...description, added_later: 1 });
    expect(parsed).toMatchObject({
      version: null,
      provider: null,
      get_map_base: null,
      tile_kvp_base: null,
      output_formats: [],
      json_format: null,
      also_wfs: null,
      paging: false,
      count_default: null,
      preselect: [],
      added_later: 1,
    });
    expect(parsed.layers[0]).toMatchObject({
      abstract: null,
      bbox: null,
      crs: [],
      styles: [],
      formats: [],
      group_id: "root",
      group_title: null,
      tile_matrix_sets: [],
      grid: null,
      grids: [],
      resource_template: null,
      default_crs: null,
      namespace: null,
      refusal: null,
      browser: null,
    });
  });

  it("reads a layer's refusal, styles, namespace and browser request", () => {
    const parsed = serviceDescriptionSchema.parse({
      ...description,
      layers: [
        {
          name: "app:roads",
          title: "Roads",
          styles: [{ name: "night", is_default: true }],
          namespace: ["app", "https://example.org/app"],
          refusal: { reason: "projection", crs: ["EPSG:31467"] },
          browser: { template: "https://geo.example.org/wms?LAYERS=roads" },
        },
      ],
    });
    const [layer] = parsed.layers;
    expect(layer.styles[0]).toEqual({ name: "night", title: null, legend_url: null, is_default: true });
    expect(layer.namespace).toEqual(["app", "https://example.org/app"]);
    expect(layer.refusal).toEqual({ reason: "projection", crs: ["EPSG:31467"] });
    expect(layer.browser).toEqual({ template: "https://geo.example.org/wms?LAYERS=roads", legend_urls: [] });
  });

  it("removes only the settings core lets a null remove", () => {
    expect(connectionConfigSchema.safeParse({ version: null, title: null, layer_count: null }).success).toBe(
      true
    );
    expect(connectionConfigSchema.safeParse({ api_key_in: null }).success).toBe(false);
    expect(connectionConfigSchema.safeParse({ api_key_name: null }).success).toBe(false);
    expect(connectionConfigSchema.safeParse({ api_key_in: "header", api_key_name: "X-Key" }).success).toBe(
      true
    );
  });

  it("reads an access answer without legends", () => {
    expect(layerAccessSchema.parse({ tiles: "/t/{z}/{x}/{y}", expires_at: 1 }).legends).toEqual([]);
  });

  it("reads a connection row of the content feed", () => {
    const row = contentItemSchema.parse({
      type: "connection",
      id: ID,
      name: "Basemap",
      space_id: SPACE,
      updated_at: "2026-11-15T08:00:00Z",
      created_at: "2026-11-15T08:00:00Z",
      my_role: "owner",
      connection_kind: "wms",
      connection_status: "needs_sign_in",
    });
    expect(row).toMatchObject({
      type: "connection",
      connection_kind: "wms",
      connection_status: "needs_sign_in",
    });
  });
});

describe("layer schemas with a connection", () => {
  const projectLayer = {
    id: 1,
    layer_id: LAYER,
    name: "Roads",
    type: "raster",
    updated_at: "2026-11-15T08:00:00Z",
    created_at: "2026-11-15T08:00:00Z",
  };
  const connectionFields = {
    connection_id: ID,
    connection: {
      id: ID,
      name: "Basemap",
      kind: "wms",
      status: "ok",
      delivery: "server",
      allow_public: false,
      trashed: false,
    },
    connection_state: "needs_sign_in",
    connection_legend_urls: ["https://geo.example.org/legend.png"],
    connection_styles: [{ name: "night", title: "Night", legend_url: null }],
  };

  it("reads a project layer's connection fields", () => {
    const parsed = projectLayerSchema.parse({ ...projectLayer, ...connectionFields });
    expect(parsed).toMatchObject(connectionFields);
  });

  it("reads a project layer without a connection, the fields absent or null", () => {
    expect(() => projectLayerSchema.parse(projectLayer)).not.toThrow();
    expect(() =>
      projectLayerSchema.parse({
        ...projectLayer,
        connection_id: null,
        connection: null,
        connection_state: null,
        connection_legend_urls: null,
        connection_styles: null,
      })
    ).not.toThrow();
  });

  it("creates a raster layer from a connection without a url", () => {
    const parsed = createRasterLayerSchema.parse({
      name: "Roads",
      folder_id: SPACE,
      type: "raster",
      data_type: "wms",
      other_properties: {},
      connection_id: ID,
      resource: { layers: ["roads"] },
      legend_urls: [],
      styles: [{ name: "night", title: "Night" }],
    });
    expect(parsed).toMatchObject({ connection_id: ID, resource: { layers: ["roads"] } });
    expect(parsed.url).toBeUndefined();
  });

  it("still needs a url without a connection", () => {
    expect(
      createRasterLayerSchema.safeParse({
        name: "Roads",
        folder_id: SPACE,
        type: "raster",
        data_type: "wms",
        other_properties: {},
      }).success
    ).toBe(false);
  });

  it("takes a resource, legends or styles only with a connection", () => {
    const layer = {
      name: "Roads",
      folder_id: SPACE,
      type: "raster",
      data_type: "wms",
      url: "https://geo.example.org/wms?LAYERS=roads",
      other_properties: {},
    };
    expect(createRasterLayerSchema.safeParse(layer).success).toBe(true);
    expect(createRasterLayerSchema.safeParse({ ...layer, resource: { layers: ["roads"] } }).success).toBe(
      false
    );
    expect(createRasterLayerSchema.safeParse({ ...layer, legend_urls: [] }).success).toBe(false);
    expect(createRasterLayerSchema.safeParse({ ...layer, styles: [{ name: "night" }] }).success).toBe(false);
  });
});
