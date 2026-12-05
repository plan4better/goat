import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Connection } from "@/lib/validations/connection";

import { useEditConnectionFlow } from "@/hooks/addLayer/useEditConnectionFlow";

/** Keys as text, with their values after a colon, so what goes into a placeholder is checked too. */
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) => {
      const shown = Object.entries(values ?? {})
        .filter(([name]) => name !== "interpolation")
        .map(([name, value]) => `${name}=${String(value)}`);
      return shown.length ? `${key}:${shown.join(",")}` : key;
    },
  }),
}));
vi.mock("react-toastify", () => ({ toast: { error: vi.fn() } }));

/** The gateway and core, as the connections module reaches them; the courier itself runs for real. */
const api = vi.hoisted(() => ({
  inspect: vi.fn(),
  apply: vi.fn(),
  update: vi.fn(),
  resolve: vi.fn(),
  refresh: vi.fn(),
  /** What `GET /connection/{id}/layers` answers when the save asks again. */
  reloadLayers: vi.fn(),
}));
vi.mock("@/lib/api/connections", () => ({
  inspectService: api.inspect,
  getLayerBounds: vi.fn(),
  applyConnection: api.apply,
  updateConnection: api.update,
  resolveLayers: api.resolve,
  refreshConnections: api.refresh,
  // Empty while it loads, as the hook hands it over: the save asks again.
  useConnectionLayers: () => ({ layers: [], isLoading: true, isError: undefined, mutate: api.reloadLayers }),
}));

const features = vi.hoisted(() => ({ value: { connection_secrets: true } as unknown }));
vi.mock("@/lib/api/users", () => ({ useFeatures: () => ({ features: features.value, isLoading: false }) }));
vi.mock("@/lib/api/content", () => ({ refreshContentFeed: vi.fn() }));
vi.mock("@/lib/api/projects", () => ({ projectLayersKey: (id: string) => [`/project/${id}/layer`] }));

const ID = "00000000-0000-4000-8000-0000000000c1";
const L1 = "00000000-0000-4000-8000-0000000000d1";
const L2 = "00000000-0000-4000-8000-0000000000d2";
const WMS = "https://geo.example.org/wms";
const MOVED = "https://geo.example.org/ows/wms";
const CAPS = "https://geo.example.org/ows/wms?SERVICE=WMS&REQUEST=GetCapabilities";

const connection = (overrides: Partial<Connection> = {}): Connection => ({
  id: ID,
  name: "Musterstadt",
  kind: "wms",
  url: WMS,
  config: { version: "1.3.0", title: "Geoportal Musterstadt", layer_count: 2 },
  delivery: "browser",
  auth_kind: "none",
  allow_public: false,
  restricted: false,
  status: "failed",
  described_at: null,
  shared_with: { users: [], teams: [], organizations: [] },
  pinned: false,
  host: "geo.example.org",
  my_role: "owner",
  ...overrides,
});

const signedIn = (overrides: Partial<Connection> = {}) =>
  connection({ delivery: "server", auth_kind: "basic", secret_hint: { username: "geo" }, ...overrides });

const description = (overrides: Record<string, unknown> = {}) => ({
  kind: "wms",
  address: MOVED,
  title: "Geoportal Musterstadt",
  multiple: true,
  mode: "live",
  direct: false,
  version: "1.3.0",
  provider: null,
  layers: [
    { name: "a", title: "A" },
    { name: "b", title: "B" },
  ],
  also_wfs: null,
  ...overrides,
});

const described = (fetchedBy = "server", overrides: Record<string, unknown> = {}) => ({
  state: "described",
  need: [],
  description: description(overrides),
  fetched_by: fetchedBy,
  probe_url: CAPS,
});

const fetchMock = vi.fn();

const render = (conn: Connection = connection(), projectId?: string) => {
  const onSaved = vi.fn();
  const hook = renderHook(() => useEditConnectionFlow({ connection: conn, projectId, onSaved }));
  return { ...hook, onSaved };
};

type Hook = ReturnType<typeof render>["result"];

const save = async (result: Hook) => {
  await act(async () => {
    await result.current.action.run();
  });
};

const inspectBody = (call = 0) => api.inspect.mock.calls[call][0];
const appliedBody = () => api.apply.mock.calls[0][1];

beforeEach(() => {
  api.inspect.mockReset();
  api.apply.mockReset().mockImplementation(async (id: string) => ({
    connection: connection({ id }),
    updated: 0,
    no_longer_offered: 0,
  }));
  api.update.mockReset().mockResolvedValue(connection());
  api.resolve.mockReset();
  api.refresh.mockReset().mockResolvedValue(undefined);
  api.reloadLayers.mockReset().mockResolvedValue([]);
  features.value = { connection_secrets: true };
  fetchMock.mockReset().mockResolvedValue(new Response("", { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
});

describe("useEditConnectionFlow", () => {
  it("starts from the stored address, name and sign-in", () => {
    const { result } = render(signedIn());

    expect(result.current.form.address).toBe(WMS);
    expect(result.current.form.name).toBe("Musterstadt");
    expect(result.current.form.kind).toBe("wms");
    expect(result.current.form.authKind).toBe("basic");
    expect(result.current.form.username).toBe("geo");
    expect(result.current.form.password).toBe("");
    expect(result.current.form.passwordPlaceholder).toBe("connection_password_saved");
    expect(result.current.form.duplicate).toBeUndefined();
    expect(result.current.form.savedIn).toBeUndefined();
    expect(result.current.action.label).toBe("save");
    expect(result.current.action.disabled).toBe(false);
  });

  it("applies a server connection without layers", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result, onSaved } = render(signedIn());
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    // The stored sign-in, kept: no sign-in kind named.
    expect(inspectBody()).toMatchObject({ url: MOVED, kind: "wms", connection_id: ID });
    expect(inspectBody()).not.toHaveProperty("auth_kind");
    expect(api.apply).toHaveBeenCalledTimes(1);
    expect(api.apply.mock.calls[0][0]).toBe(ID);
    expect(appliedBody()).toMatchObject({ url: MOVED, auth_kind: "basic", delivery: "server", layers: [] });
    expect(appliedBody().secret).toBeUndefined();
    expect(api.resolve).not.toHaveBeenCalled();
    expect(api.reloadLayers).not.toHaveBeenCalled();
    expect(api.update).not.toHaveBeenCalled();
    expect(api.refresh).toHaveBeenCalled();
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("stores a long service title cut as a new connection's, so core takes the change", async () => {
    // Characters as core counts them: one outside the BMP is one character, never half of one.
    const title = "a".repeat(254) + "𝔊".repeat(4_746);
    expect(Array.from(title)).toHaveLength(5_000);
    api.inspect.mockResolvedValue(described("server", { title }));
    const { result } = render(signedIn());
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    expect(api.apply).toHaveBeenCalledTimes(1);
    expect(Array.from(appliedBody().config.title).length).toBe(255);
    expect(appliedBody().config.title).toBe("a".repeat(254) + "𝔊");
  });

  it("rebuilds every browser layer through resolveLayers", async () => {
    api.inspect.mockResolvedValue(described("server"));
    api.reloadLayers.mockResolvedValue([
      { layer_id: L1, data_type: "raster", resource: { layers: ["a"] }, state: "ok" },
      { layer_id: L2, data_type: "raster", resource: { layers: ["gone"] }, state: "ok" },
    ]);
    const template = `${MOVED}?SERVICE=WMS&REQUEST=GetMap&LAYERS=a&BBOX={bbox-epsg-3857}`;
    api.resolve.mockResolvedValue([
      {
        offered: true,
        url: template,
        legend_urls: [`${MOVED}?REQUEST=GetLegendGraphic&LAYER=a`],
        resource: { layers: ["a"], styles: [""], format: "image/png", version: "1.3.0", crs: "EPSG:3857" },
        styles: [{ name: "default", title: "Default", legend_url: null }],
      },
      { offered: false, legend_urls: [], styles: [] },
    ]);
    const { result, onSaved } = render(connection());
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    // No sign-in: named as none, with the connection, so the stored sign-in is not used.
    expect(inspectBody()).toMatchObject({ url: MOVED, kind: "wms", connection_id: ID, auth_kind: "none" });
    expect(fetchMock).toHaveBeenCalledWith(CAPS, { credentials: "omit" });
    expect(api.reloadLayers).toHaveBeenCalledTimes(1);
    expect(api.resolve).toHaveBeenCalledWith(expect.objectContaining({ address: MOVED }), [
      { layers: ["a"] },
      { layers: ["gone"] },
    ]);
    expect(appliedBody()).toEqual({
      url: MOVED,
      auth_kind: "none",
      delivery: "browser",
      config: { version: "1.3.0", title: "Geoportal Musterstadt", layer_count: 2 },
      layers: [
        {
          layer_id: L1,
          offered: true,
          url: template,
          legend_urls: [`${MOVED}?REQUEST=GetLegendGraphic&LAYER=a`],
          resource: { layers: ["a"], styles: [""], format: "image/png", version: "1.3.0", crs: "EPSG:3857" },
          styles: [{ name: "default", title: "Default", legend_url: null }],
        },
        { layer_id: L2, offered: false },
      ],
    });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("keeps the secret when the field is empty", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render(
      signedIn({
        auth_kind: "api_key",
        secret_hint: { key_last4: "abcd" },
        config: { api_key_in: "header", api_key_name: "X-Key" },
      })
    );
    expect(result.current.form.keyPlaceholder).toBe("connection_key_saved:last4=abcd");
    expect(result.current.form.apiKeyIn).toBe("header");
    expect(result.current.form.apiKeyName).toBe("X-Key");
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    expect(inspectBody()).not.toHaveProperty("auth_kind");
    expect(inspectBody()).not.toHaveProperty("key");
    expect(appliedBody().secret).toBeUndefined();
    expect(appliedBody()).toMatchObject({
      auth_kind: "api_key",
      delivery: "server",
      config: { api_key_in: "header", api_key_name: "X-Key" },
      layers: [],
    });
  });

  it("shows Key saved without an ending for a short key", () => {
    const { result } = render(signedIn({ auth_kind: "api_key", secret_hint: {} }));

    expect(result.current.form.keyPlaceholder).toBe("connection_key_saved_no_ending");
  });

  it("asks for the sign-in again on a new host", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render(signedIn());

    act(() => result.current.form.setAddress("https://maps.example.com/wms"));
    expect(result.current.form.newHostNeedsSignIn).toBe(true);
    expect(result.current.form.passwordPlaceholder).toBeUndefined();
    expect(result.current.action.disabled).toBe(true);

    act(() => result.current.form.setPassword("s3cret"));
    expect(result.current.form.newHostNeedsSignIn).toBe(false);
    expect(result.current.action.disabled).toBe(false);

    await save(result);

    expect(inspectBody()).toMatchObject({
      url: "https://maps.example.com/wms",
      connection_id: ID,
      auth_kind: "basic",
      username: "geo",
      password: "s3cret",
    });
    expect(appliedBody()).toMatchObject({
      url: "https://maps.example.com/wms",
      auth_kind: "basic",
      secret: { username: "geo", password: "s3cret" },
      delivery: "server",
      layers: [],
    });
  });

  it("asks for the password again when the user name changes", () => {
    const { result } = render(signedIn());

    act(() => result.current.form.setUsername("someone"));

    expect(result.current.form.passwordPlaceholder).toBeUndefined();
    expect(result.current.action.disabled).toBe(true);
  });

  it("sends no layers for a WFS connection, whatever its delivery", async () => {
    api.inspect.mockResolvedValue(
      described("server", {
        kind: "wfs",
        mode: "copy",
        version: "2.0.0",
        layers: [{ name: "a", title: "A" }],
      })
    );
    const { result } = render(connection({ kind: "wfs" }));
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    expect(appliedBody()).toMatchObject({ delivery: "browser", layers: [] });
    expect(api.reloadLayers).not.toHaveBeenCalled();
    expect(api.resolve).not.toHaveBeenCalled();
  });

  it("shows a service the browser cannot load through GOAT, without layers", async () => {
    api.inspect.mockResolvedValue(described("server"));
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const { result } = render(connection());
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    expect(appliedBody()).toMatchObject({ auth_kind: "none", delivery: "server", layers: [] });
    expect(api.resolve).not.toHaveBeenCalled();
  });

  it("offers Can be shown in published projects to owners and editors of a server connection, and saves it after the apply", async () => {
    api.inspect.mockResolvedValue(described("server"));
    expect(render(connection()).result.current.form.allowPublic).toBeUndefined();
    expect(
      render(signedIn({ my_role: "connection-viewer" })).result.current.form.allowPublic
    ).toBeUndefined();

    const { result } = render(signedIn({ my_role: "connection-editor" }));
    expect(result.current.form.allowPublic).toBe(false);
    act(() => result.current.form.setAddress(MOVED));
    act(() => result.current.form.setAllowPublic(true));

    await save(result);

    expect(api.apply).toHaveBeenCalledTimes(1);
    expect(api.update).toHaveBeenCalledWith(ID, { allow_public: true });
    expect(api.apply.mock.invocationCallOrder[0]).toBeLessThan(api.update.mock.invocationCallOrder[0]);
  });

  it("saves only the name and Can be shown in published projects when the address and sign-in stay", async () => {
    const { result, onSaved } = render(signedIn());
    act(() => result.current.form.setName("Stadtplan"));
    act(() => result.current.form.setAllowPublic(true));

    await save(result);

    expect(api.inspect).not.toHaveBeenCalled();
    expect(api.apply).not.toHaveBeenCalled();
    expect(api.update).toHaveBeenCalledTimes(1);
    expect(api.update).toHaveBeenCalledWith(ID, { name: "Stadtplan", allow_public: true });
    expect(api.refresh).toHaveBeenCalled();
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("goes back without a request when nothing changed", async () => {
    const { result, onSaved } = render(connection());

    await save(result);

    expect(api.inspect).not.toHaveBeenCalled();
    expect(api.apply).not.toHaveBeenCalled();
    expect(api.update).not.toHaveBeenCalled();
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("reads the service and applies a new sign-in on the same address", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render(signedIn());
    act(() => result.current.form.setName("Stadtplan"));
    act(() => result.current.form.setPassword("n3w"));

    await save(result);

    expect(inspectBody()).toMatchObject({ url: WMS, auth_kind: "basic", username: "geo", password: "n3w" });
    expect(appliedBody()).toMatchObject({
      url: WMS,
      name: "Stadtplan",
      auth_kind: "basic",
      secret: { username: "geo", password: "n3w" },
      delivery: "server",
      layers: [],
    });
    expect(api.update).not.toHaveBeenCalled();
  });

  it("applies a sign-in removed on the same address, without a secret", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render(signedIn());
    act(() => result.current.form.setAuthKind("none"));

    await save(result);

    expect(inspectBody()).toMatchObject({ url: WMS, connection_id: ID, auth_kind: "none" });
    expect(appliedBody()).toMatchObject({ url: WMS, auth_kind: "none", delivery: "browser" });
    expect(appliedBody().secret).toBeUndefined();
  });

  it("leaves Can be shown in published projects alone once the switch is gone", async () => {
    const { result } = render(connection());
    act(() => result.current.form.setAuthKind("basic"));
    expect(result.current.form.allowPublic).toBe(false);
    act(() => result.current.form.setAllowPublic(true));
    // Back to no sign-in: a browser connection, where the switch is not offered.
    act(() => result.current.form.setAuthKind("none"));
    expect(result.current.form.allowPublic).toBeUndefined();
    act(() => result.current.form.setName("Stadtplan"));

    await save(result);

    expect(api.update).toHaveBeenCalledWith(ID, { name: "Stadtplan" });
  });

  it("does not fall back to GOAT without a secrets key, and saves nothing", async () => {
    features.value = { connection_secrets: false };
    api.inspect.mockResolvedValue(described("server"));
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const { result, onSaved } = render(connection());
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    expect(result.current.form.failure).toBe("browser_blocked");
    expect(api.apply).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("keeps Save disabled while the features load", () => {
    features.value = undefined;
    const { result } = render(connection());
    act(() => result.current.form.setAddress(MOVED));

    expect(result.current.action.disabled).toBe(true);
  });

  it("never drops a stored sign-in for a rename on a server without its secrets key", async () => {
    features.value = { connection_secrets: false };
    const { result, onSaved } = render(signedIn());
    expect(result.current.form.signInAvailable).toBe(false);
    act(() => result.current.form.setName("Stadtplan"));

    await save(result);

    expect(api.inspect).not.toHaveBeenCalled();
    expect(api.apply).not.toHaveBeenCalled();
    expect(api.update).toHaveBeenCalledWith(ID, { name: "Stadtplan" });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("stays on the form with the reason when the service cannot be read", async () => {
    api.inspect.mockResolvedValue({
      state: "failed",
      need: [],
      fetched_by: "server",
      failure: "unreachable",
    });
    const { result, onSaved } = render(signedIn());
    act(() => result.current.form.setAddress(MOVED));

    await save(result);

    expect(result.current.form.failure).toBe("unreachable");
    expect(api.apply).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });
});
