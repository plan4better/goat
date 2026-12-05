import { act, renderHook, waitFor } from "@testing-library/react";
import { toast } from "react-toastify";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/apiError";
import { serviceDescriptionSchema } from "@/lib/validations/connection";

import { useConnectionView } from "@/hooks/addLayer/useConnectionView";

/** Keys as text, with the count a plural key takes. */
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: { count?: number }) =>
      values?.count === undefined ? key : `${key}:${values.count}`,
  }),
}));
vi.mock("react-toastify", () => ({ toast: { success: vi.fn(), info: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/processes", () => ({ useJobs: () => ({ mutate: vi.fn() }) }));
vi.mock("@/lib/api/content", () => ({ refreshContentFeed: vi.fn() }));
vi.mock("@/hooks/addLayer/useShareNotice", () => ({ useShareNotice: () => undefined }));

const FOLDER = { id: "3fa85f64-5717-4562-b3fc-2c963f66afa6", name: "Stadtklima", is_owned: true };
vi.mock("@/lib/api/folders", () => ({
  useFolders: () => ({ folders: [FOLDER] }),
  getWritableFolders: (folders: unknown[]) => folders,
}));

const addedToProject: unknown[] = [];
vi.mock("@/lib/api/projects", () => ({
  useProject: () => ({ project: { folder_id: FOLDER.id }, isLoading: false, mutate: vi.fn() }),
  useProjectLayers: () => ({ mutate: vi.fn() }),
  addProjectLayers: (projectId: string, ids: string[]) => {
    addedToProject.push({ projectId, ids });
    return Promise.resolve();
  },
}));

const dispatched: unknown[] = [];
vi.mock("@/hooks/store/ContextHooks", () => ({
  useAppDispatch: () => (action: unknown) => dispatched.push(action),
}));

const layers = vi.hoisted(() => ({ raster: vi.fn(), imported: vi.fn() }));
vi.mock("@/lib/api/layers", () => ({ createRasterLayer: layers.raster, createLayer: layers.imported }));

/** The connection core reads, and the gateway and core calls; the courier runs for real. */
const api = vi.hoisted(() => ({
  connection: undefined as unknown,
  connectionError: undefined as unknown,
  usage: { layer_count: 3, project_count: 2 },
  inspect: vi.fn(),
  resolve: vi.fn(),
  preview: vi.fn(),
  used: vi.fn(),
  report: vi.fn(),
}));
vi.mock("@/lib/api/connections", () => ({
  useConnection: () => ({
    connection: api.connection,
    isLoading: false,
    isError: api.connectionError,
    mutate: vi.fn(),
  }),
  useConnectionUsage: () => ({ usage: api.usage, isLoading: false, isError: undefined, mutate: vi.fn() }),
  inspectService: api.inspect,
  getLayerBounds: vi.fn(),
  resolveLayers: api.resolve,
  getConnectionPreviewAccess: api.preview,
  markConnectionUsed: api.used,
  reportConnectionStatus: api.report,
  updateConnection: vi.fn(),
  setConnectionPinned: vi.fn(),
  refreshConnections: vi.fn(),
  gatewayUrl: (path: string) => `https://geoapi.example.org${path}`,
}));

const ID = "00000000-0000-4000-8000-0000000000c1";
const WMS = "https://geo.example.org/wms";
const CAPS = "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities";
const TEMPLATE_A = "https://geo.example.org/wms?LAYERS=a&STYLES=&BBOX={bbox-epsg-3857}";
const TEMPLATE_B = "https://geo.example.org/wms?LAYERS=b&STYLES=&BBOX={bbox-epsg-3857}";
const TEMPLATE_AB = "https://geo.example.org/wms?LAYERS=a,b&STYLES=,&BBOX={bbox-epsg-3857}";

const connection = (overrides: Record<string, unknown> = {}) => ({
  id: ID,
  name: "Musterstadt",
  kind: "wms",
  url: WMS,
  config: {},
  delivery: "browser",
  auth_kind: "none",
  allow_public: false,
  restricted: false,
  status: "ok",
  described_at: null,
  shared_with: { users: [], teams: [], organizations: [] },
  pinned: false,
  last_used_at: null,
  host: "geo.example.org",
  my_role: "owner",
  ...overrides,
});

/** A browser delivered WMS as the inspect route answers it: every layer with what the map loads. */
const wms = (overrides: Record<string, unknown> = {}) =>
  serviceDescriptionSchema.parse({
    kind: "wms",
    address: WMS,
    title: "Geoportal Musterstadt",
    multiple: true,
    mode: "live",
    direct: false,
    version: "1.3.0",
    layers: [
      {
        name: "a",
        title: "A",
        bbox: [5.8, 50.3, 9.5, 52.6],
        styles: [
          { name: "default", title: "Colors", legend_url: "https://geo.example.org/legend-a.png" },
          { name: "grey", title: "Grey", legend_url: "https://geo.example.org/legend-a-grey.png" },
        ],
        browser: { template: TEMPLATE_A, legend_urls: ["https://geo.example.org/legend-a.png"] },
      },
      { name: "b", title: "B", browser: { template: TEMPLATE_B, legend_urls: [] } },
      { name: "c", title: "C", refusal: { reason: "projection", crs: ["EPSG:25832"] } },
    ],
    ...overrides,
  });

/** The same service as a server delivered connection gets it: no upstream address. */
const serverWms = () =>
  serviceDescriptionSchema.parse({
    ...wms(),
    layers: wms().layers.map(({ browser: _browser, ...layer }) => ({
      ...layer,
      styles: layer.styles.map((style) => ({ ...style, legend_url: null })),
    })),
  });

const wfs = () =>
  serviceDescriptionSchema.parse({
    kind: "wfs",
    address: "https://geo.example.org/wfs",
    title: "ALKIS",
    multiple: false,
    mode: "copy",
    direct: false,
    version: "2.0.0",
    layers: [
      { name: "ave:Flurstueck", title: "Flurstück", default_crs: "urn:ogc:def:crs:EPSG::25832" },
      { name: "ave:Gebaeude", title: "Gebäude" },
    ],
  });

const described = (
  description: unknown,
  fetchedBy = "server",
  describedAt: string | null = "2026-11-05T10:00:00Z"
) => ({ state: "described", need: [], description, fetched_by: fetchedBy, described_at: describedAt });

const resolved = (url: string, overrides: Record<string, unknown> = {}) => ({
  offered: true,
  url,
  legend_urls: [],
  resource: { layers: ["a"], styles: [""] },
  styles: [],
  ...overrides,
});

const fetchMock = vi.fn();

const render = (props: { readOnly?: boolean; projectId?: string } = {}) => {
  const onDone = vi.fn();
  const hook = renderHook(() => useConnectionView({ connectionId: ID, projectId: "p1", ...props, onDone }));
  return { ...hook, onDone };
};

type Hook = ReturnType<typeof render>["result"];

const loaded = async (result: Hook) => {
  await waitFor(() => expect(result.current.view.status).toBe("ready"));
  await waitFor(() => expect(result.current.view.selectedFolder?.id).toBe(FOLDER.id));
};

const add = async (result: Hook) => {
  await waitFor(() => expect(result.current.action.disabled).toBe(false));
  await act(async () => {
    await result.current.action.run();
  });
};

/** A promise and the function that settles it, for an answer still on its way. */
const deferred = <T>() => {
  let settle: (value: T) => void = () => undefined;
  const promise = new Promise<T>((resolve) => (settle = resolve));
  return { promise, settle };
};

beforeEach(() => {
  api.connection = connection();
  api.connectionError = undefined;
  api.inspect.mockReset();
  api.resolve.mockReset();
  api.preview.mockReset();
  api.used.mockReset().mockResolvedValue(undefined);
  api.report.mockReset().mockResolvedValue(undefined);
  layers.raster.mockReset().mockResolvedValue({ id: "layer-1" });
  layers.imported.mockReset().mockResolvedValue({ jobID: "job-1" });
  addedToProject.length = 0;
  dispatched.length = 0;
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useConnectionView", () => {
  it("reads the service through the inspect route", async () => {
    api.inspect.mockResolvedValue(described(wms()));
    const { result } = render();
    await loaded(result);

    expect(api.inspect).toHaveBeenCalledTimes(1);
    // No sign-in kind: the gateway takes the stored one.
    expect(api.inspect.mock.calls[0][0]).toEqual({
      url: WMS,
      kind: "wms",
      connection_id: ID,
      refresh: false,
      documents: [],
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(result.current.view.description?.layers.map((layer) => layer.name)).toEqual(["a", "b", "c"]);
    expect(api.report).not.toHaveBeenCalled();
  });

  it("carries documents when the server cannot reach it and reports ok", async () => {
    api.inspect
      .mockResolvedValueOnce({ state: "need_documents", need: [CAPS], fetched_by: null })
      .mockResolvedValueOnce(described(wms(), "browser"));
    fetchMock.mockResolvedValue(new Response("<WMS_Capabilities/>", { status: 200 }));
    const { result } = render();
    await loaded(result);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(CAPS);
    expect(api.inspect.mock.calls[1][0].documents).toHaveLength(1);
    await waitFor(() => expect(api.report).toHaveBeenCalledTimes(1));
    expect(api.report).toHaveBeenCalledWith(ID, "ok");
  });

  it("reports a failure the browser saw with a neutral detail", async () => {
    api.inspect
      .mockResolvedValueOnce({ state: "need_documents", need: [CAPS], fetched_by: null })
      .mockResolvedValueOnce({
        state: "failed",
        need: [],
        fetched_by: "browser",
        failure: "unreachable",
        upstream_status: 503,
        detail: "Service <b>down</b> at https://geo.example.org/internal",
      });
    fetchMock.mockResolvedValue(new Response("down", { status: 503 }));
    const { result } = render();

    await waitFor(() => expect(result.current.view.status).toBe("failed"));
    expect(result.current.view.failure).toBe("unreachable");
    expect(result.current.view.failureDetail).toBe("Service <b>down</b> at https://geo.example.org/internal");
    await waitFor(() => expect(api.report).toHaveBeenCalledTimes(1));
    // Never the service's own words: they are shown to whoever opens the connection.
    expect(api.report).toHaveBeenCalledWith(ID, "failed", "The server answers 503");
  });

  it("adds one WMS layer with the template from the description", async () => {
    api.inspect.mockResolvedValue(described(wms()));
    api.resolve.mockResolvedValue([resolved(TEMPLATE_A)]);
    const { result, onDone } = render();
    await loaded(result);

    act(() => result.current.view.toggleLayer("a"));
    expect(result.current.view.preview).toEqual({ tiles: [TEMPLATE_A] });
    // One layer draws from its own template: nothing is asked for the preview.
    expect(api.resolve).not.toHaveBeenCalled();
    expect(result.current.view.name).toBe("A");

    await add(result);
    expect(api.resolve).toHaveBeenCalledWith(result.current.view.description, [{ layers: ["a"] }]);
    expect(layers.raster).toHaveBeenCalledTimes(1);
    const [payload, projectId] = layers.raster.mock.calls[0];
    expect(projectId).toBe("p1");
    expect(payload).toMatchObject({
      name: "A",
      folder_id: FOLDER.id,
      type: "raster",
      data_type: "wms",
      connection_id: ID,
      url: TEMPLATE_A,
      resource: { layers: ["a"], styles: [""] },
      extent: "MULTIPOLYGON(((5.8 50.3, 5.8 52.6, 9.5 52.6, 9.5 50.3, 5.8 50.3)))",
    });
    expect(addedToProject).toEqual([{ projectId: "p1", ids: ["layer-1"] }]);
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("adds one WMS layer with its offered styles", async () => {
    const styles = [
      { name: "default", title: "Colors", legend_url: "https://geo.example.org/legend-a.png" },
      { name: "grey", title: "Grey", legend_url: "https://geo.example.org/legend-a-grey.png" },
    ];
    api.inspect.mockResolvedValue(described(wms()));
    api.resolve.mockResolvedValue([
      resolved(TEMPLATE_A, { legend_urls: ["https://geo.example.org/legend-a.png"], styles }),
    ]);
    const { result } = render();
    await loaded(result);

    act(() => result.current.view.toggleLayer("a"));
    await add(result);

    const [payload] = layers.raster.mock.calls[0];
    expect(payload.styles).toEqual(styles);
    expect(payload.legend_urls).toEqual(["https://geo.example.org/legend-a.png"]);
    expect(payload.other_properties).not.toHaveProperty("service_styles");
  });

  it("adds two WMS layers with the template resolveLayers builds", async () => {
    api.inspect.mockResolvedValue(described(wms()));
    api.resolve.mockResolvedValue([
      resolved(TEMPLATE_AB, { resource: { layers: ["a", "b"], styles: ["", ""] } }),
    ]);
    const { result } = render();
    await loaded(result);

    act(() => result.current.view.toggleLayer("a"));
    act(() => result.current.view.toggleLayer("b"));
    expect(result.current.view.selected).toEqual(["a", "b"]);
    expect(result.current.action.label).toBe("connection_add_layers:2");
    await waitFor(() => expect(result.current.view.preview).toEqual({ tiles: [TEMPLATE_AB] }));
    expect(api.resolve).toHaveBeenCalledWith(expect.anything(), [{ layers: ["a", "b"] }]);
    expect(result.current.view.name).toBe("A + B");

    await add(result);
    const [payload] = layers.raster.mock.calls[0];
    expect(payload).toMatchObject({
      url: TEMPLATE_AB,
      resource: { layers: ["a", "b"], styles: ["", ""] },
      connection_id: ID,
    });
    // Two service layers offer no style choice.
    expect(payload).not.toHaveProperty("styles");
  });

  it("adds a server layer with its resource and no url", async () => {
    api.connection = connection({ delivery: "server", auth_kind: "basic" });
    api.inspect.mockResolvedValue(described(serverWms()));
    api.preview.mockResolvedValue({
      tiles: "/connections/x/preview/tiles/{z}/{x}/{y}?sig=1",
      legends: [],
      expires_at: 1,
    });
    const { result } = render();
    await loaded(result);

    act(() => result.current.view.toggleLayer("a"));
    await add(result);

    expect(api.resolve).not.toHaveBeenCalled();
    const [payload] = layers.raster.mock.calls[0];
    expect(payload).toMatchObject({
      connection_id: ID,
      data_type: "wms",
      resource: { layers: ["a"] },
      // Names and titles only: the gateway serves a server layer's legends.
      styles: [
        { name: "default", title: "Colors" },
        { name: "grey", title: "Grey" },
      ],
    });
    expect(payload).not.toHaveProperty("url");
    expect(payload).not.toHaveProperty("legend_urls");
  });

  it("imports WFS by connection_id and type_name without url", async () => {
    api.connection = connection({ kind: "wfs", url: "https://geo.example.org/wfs" });
    api.inspect.mockResolvedValue(described(wfs()));
    const { result } = render();
    await loaded(result);

    act(() => result.current.view.toggleLayer("ave:Flurstueck"));
    act(() => result.current.view.toggleLayer("ave:Gebaeude"));
    // One feature type at a time.
    expect(result.current.view.selected).toEqual(["ave:Gebaeude"]);
    expect(result.current.view.preview).toBeUndefined();
    // A copy is added like any other layer.
    expect(result.current.action.label).toBe("connection_add_layers:1");

    await add(result);
    expect(layers.raster).not.toHaveBeenCalled();
    expect(layers.imported).toHaveBeenCalledTimes(1);
    const [payload, projectId] = layers.imported.mock.calls[0];
    expect(projectId).toBe("p1");
    // The import job takes neither of these from it: no `wfs_url`, no service keys.
    expect(payload).toEqual({
      name: "Gebäude",
      folder_id: FOLDER.id,
      public_read: false,
      connection_id: ID,
      type_name: "ave:Gebaeude",
    });
    expect(dispatched).toHaveLength(1);
  });

  it("previews at the tile size each answer names", async () => {
    // The preview draws each image at the size the template or the signed path asks the service for.
    const sized = (template: string) => ({ template, legend_urls: [], tile_size: 512 });
    const description = wms({
      layers: [
        { name: "a", title: "A", browser: sized(TEMPLATE_A) },
        { name: "b", title: "B", browser: sized(TEMPLATE_B) },
      ],
    });
    api.inspect.mockResolvedValue(described(description));
    api.resolve.mockResolvedValue([resolved(TEMPLATE_AB, { tile_size: 256 })]);
    const { result } = render();
    await loaded(result);
    // One layer: its own template's size, from the description.
    act(() => result.current.view.toggleLayer("a"));
    expect(result.current.view.preview).toEqual({ tiles: [TEMPLATE_A], tileSize: 512 });
    // Several: the size of the template the gateway built for them.
    act(() => result.current.view.toggleLayer("b"));
    await waitFor(() => expect(result.current.view.preview).toEqual({ tiles: [TEMPLATE_AB], tileSize: 256 }));
  });

  it("previews a server layer at the size its signed path names", async () => {
    api.connection = connection({ delivery: "server" });
    api.inspect.mockResolvedValue(described(serverWms()));
    api.preview.mockResolvedValue({
      tiles: `/connections/${ID}/preview/tiles/{z}/{x}/{y}?layers=a&sig=1`,
      legends: [],
      expires_at: 2_000_000_000,
      tile_size: 512,
    });
    const { result } = render();
    await loaded(result);
    act(() => result.current.view.toggleLayer("a"));
    await waitFor(() =>
      expect(result.current.view.preview).toEqual({
        tiles: [`https://geoapi.example.org/connections/${ID}/preview/tiles/{z}/{x}/{y}?layers=a&sig=1`],
        tileSize: 512,
      })
    );
  });

  it("previews a server layer through the signed preview route", async () => {
    api.connection = connection({ delivery: "server" });
    api.inspect.mockResolvedValue(described(serverWms()));
    api.preview.mockResolvedValue({
      tiles: `/connections/${ID}/preview/tiles/{z}/{x}/{y}?layers=a&sig=1`,
      legends: [],
      expires_at: 2_000_000_000,
    });
    const { result } = render();
    await loaded(result);

    act(() => result.current.view.toggleLayer("a"));
    await waitFor(() =>
      expect(result.current.view.preview).toEqual({
        tiles: [`https://geoapi.example.org/connections/${ID}/preview/tiles/{z}/{x}/{y}?layers=a&sig=1`],
      })
    );
    expect(api.preview).toHaveBeenCalledWith(ID, { layers: ["a"] });
    expect(api.resolve).not.toHaveBeenCalled();
  });

  it("asks for a new preview path before the signed one expires, and stops when refused", async () => {
    api.connection = connection({ delivery: "server" });
    api.inspect.mockResolvedValue(described(serverWms()));
    api.preview
      .mockResolvedValueOnce({ tiles: "/p/{z}/{x}/{y}?sig=1", legends: [], expires_at: 1 })
      .mockResolvedValueOnce({ tiles: "/p/{z}/{x}/{y}?sig=2", legends: [], expires_at: 2 })
      .mockRejectedValue(new ApiError(403, "not_shared_for_public_use"));
    const { result } = render();
    await loaded(result);

    vi.useFakeTimers();
    act(() => result.current.view.toggleLayer("a"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.view.preview).toEqual({
      tiles: ["https://geoapi.example.org/p/{z}/{x}/{y}?sig=1"],
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(720_000);
    });
    expect(api.preview).toHaveBeenCalledTimes(2);
    expect(result.current.view.preview).toEqual({
      tiles: ["https://geoapi.example.org/p/{z}/{x}/{y}?sig=2"],
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(720_000);
    });
    expect(api.preview).toHaveBeenCalledTimes(3);
    expect(result.current.view.preview).toBeUndefined();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(7_200_000);
    });
    expect(api.preview).toHaveBeenCalledTimes(3);
  });

  it("a preview whose refresh fails for a moment is asked again, and stays while its path works", async () => {
    api.connection = connection({ delivery: "server" });
    api.inspect.mockResolvedValue(described(serverWms()));
    api.preview
      .mockResolvedValueOnce({ tiles: "/p/{z}/{x}/{y}?sig=1", legends: [], expires_at: 1 })
      .mockRejectedValueOnce(new ApiError(502))
      .mockRejectedValueOnce(new Error("Failed to fetch"))
      .mockResolvedValueOnce({ tiles: "/p/{z}/{x}/{y}?sig=4", legends: [], expires_at: 4 });
    const { result } = render();
    await loaded(result);

    vi.useFakeTimers();
    act(() => result.current.view.toggleLayer("a"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(720_000);
    });
    expect(api.preview).toHaveBeenCalledTimes(2);
    expect(result.current.view.preview).toEqual({
      tiles: ["https://geoapi.example.org/p/{z}/{x}/{y}?sig=1"],
    });
    // Asked again after 15 s, then 30 s.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000);
    });
    expect(api.preview).toHaveBeenCalledTimes(3);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(api.preview).toHaveBeenCalledTimes(4);
    expect(result.current.view.preview).toEqual({
      tiles: ["https://geoapi.example.org/p/{z}/{x}/{y}?sig=4"],
    });
  });

  it("marks the connection used", async () => {
    api.inspect.mockResolvedValue(described(wms()));
    const { result, rerender } = render();
    await loaded(result);
    rerender();

    expect(api.used).toHaveBeenCalledTimes(1);
    expect(api.used).toHaveBeenCalledWith(ID);
  });

  it("shows the copy footer for WFS", async () => {
    api.connection = connection({ kind: "wfs", url: "https://geo.example.org/wfs" });
    api.inspect.mockResolvedValue(described(wfs()));
    const { result, unmount } = render();
    await loaded(result);
    expect(result.current.view.footerKey).toBe("connection_footer_copy");
    unmount();

    api.connection = connection({ delivery: "server" });
    api.inspect.mockResolvedValue(described(serverWms()));
    const server = render();
    await loaded(server.result);
    expect(server.result.current.view.footerKey).toBe("connection_footer_server");
    server.unmount();

    api.connection = connection();
    api.inspect.mockResolvedValue(described(wms()));
    const browser = render();
    await loaded(browser.result);
    expect(browser.result.current.view.footerKey).toBe("connection_footer_browser");
    expect(browser.result.current.view.usage).toEqual({ layer_count: 3, project_count: 2 });
  });

  it("read-only hides the action", async () => {
    api.inspect.mockResolvedValue(described(wms()));
    const { result } = render({ readOnly: true });
    await loaded(result);

    act(() => result.current.view.toggleLayer("a"));
    expect(result.current.view.preview).toEqual({ tiles: [TEMPLATE_A] });
    expect(result.current.action.disabled).toBe(true);
    await act(async () => {
      await result.current.action.run();
    });
    expect(layers.raster).not.toHaveBeenCalled();
  });

  it("ignores a layer GOAT cannot draw", async () => {
    api.inspect.mockResolvedValue(described(wms()));
    const { result } = render();
    await loaded(result);

    // "c" is offered only in another projection.
    act(() => result.current.view.toggleLayer("c"));
    expect(result.current.view.selected).toEqual([]);
    expect(result.current.view.focusedId).toBeNull();
    expect(result.current.view.preview).toBeUndefined();
    expect(result.current.action.disabled).toBe(true);
  });

  it("keeps a user's own name over the suggested one", async () => {
    api.inspect.mockResolvedValue(described(wms()));
    const { result } = render();
    await loaded(result);

    act(() => result.current.view.setName("Luftbild"));
    act(() => result.current.view.toggleLayer("a"));
    expect(result.current.view.name).toBe("Luftbild");
    act(() => result.current.view.toggleLayer("b"));
    expect(result.current.view.name).toBe("Luftbild");
  });

  it("says why when the connection itself cannot be read", async () => {
    api.connection = undefined;
    api.connectionError = { status: 404 };
    const { result, unmount } = render();
    expect(result.current.view.unavailable).toBe(true);
    expect(api.inspect).not.toHaveBeenCalled();
    expect(api.used).not.toHaveBeenCalled();
    unmount();

    // Not for a failure that says nothing about the connection: the list answers again.
    api.connectionError = { status: 503 };
    expect(render().result.current.view.unavailable).toBe(false);
  });

  it("ticks the preselected layers", async () => {
    api.inspect.mockResolvedValue(described(wms({ preselect: ["a"] })));
    const { result } = render();
    await loaded(result);

    expect(result.current.view.selected).toEqual(["a"]);
    expect(result.current.view.focusedId).toBe("a");
  });

  it("a viewer browses with the stored url", async () => {
    // As stored: spaces, case and the server's own parameters exactly as saved.
    const stored = "https://Geo.example.org/wms?map=/srv/a%20b.map&Lang=de ";
    api.connection = connection({ url: stored, my_role: "viewer" });
    api.inspect.mockResolvedValue(described(wms()));
    const { result } = render();
    await loaded(result);

    expect(api.inspect.mock.calls[0][0].url).toBe(stored);
    expect(api.inspect.mock.calls[0][0]).not.toHaveProperty("auth_kind");
  });

  it("shows the stored layer list at once and refreshes on demand", async () => {
    api.connection = connection({ described_at: "2026-11-05T10:00:00Z" });
    const first = deferred<unknown>();
    api.inspect.mockReturnValueOnce(first.promise);
    const { result } = render();

    await waitFor(() => expect(api.inspect).toHaveBeenCalledTimes(1));
    expect(result.current.view.status).toBe("loading");
    expect(result.current.view.reading).toBe(false);
    expect(api.inspect.mock.calls[0][0].refresh).toBe(false);

    await act(async () => first.settle(described(wms(), "stored", "2026-11-05T10:00:00Z")));
    await loaded(result);
    expect(result.current.view.describedAt).toBe("2026-11-05T10:00:00Z");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(api.report).not.toHaveBeenCalled();

    act(() => result.current.view.toggleLayer("a"));
    const second = deferred<unknown>();
    api.inspect.mockReturnValueOnce(second.promise);
    act(() => result.current.view.refreshLayers());

    await waitFor(() => expect(api.inspect).toHaveBeenCalledTimes(2));
    expect(api.inspect.mock.calls[1][0]).toMatchObject({ url: WMS, connection_id: ID, refresh: true });
    expect(result.current.view.refreshing).toBe(true);
    expect(result.current.view.reading).toBe(true);

    const fresh = wms({
      layers: [
        { name: "a", title: "A", browser: { template: TEMPLATE_A, legend_urls: [] } },
        { name: "d", title: "D", browser: { template: TEMPLATE_B, legend_urls: [] } },
      ],
    });
    await act(async () => second.settle(described(fresh, "server", "2026-11-06T09:00:00Z")));

    await waitFor(() => expect(result.current.view.refreshing).toBe(false));
    expect(result.current.view.description?.layers.map((layer) => layer.name)).toEqual(["a", "d"]);
    expect(result.current.view.describedAt).toBe("2026-11-06T09:00:00Z");
    expect(result.current.view.selected).toEqual(["a"]);
    expect(result.current.view.reading).toBe(false);
  });

  it("drops a ticked layer the refreshed list no longer offers", async () => {
    api.inspect.mockResolvedValueOnce(described(wms()));
    const { result } = render();
    await loaded(result);
    act(() => result.current.view.toggleLayer("a"));
    act(() => result.current.view.toggleLayer("b"));

    api.inspect.mockResolvedValueOnce(
      described(
        wms({ layers: [{ name: "b", title: "B", browser: { template: TEMPLATE_B, legend_urls: [] } }] })
      )
    );
    act(() => result.current.view.refreshLayers());
    await waitFor(() => expect(result.current.view.description?.layers).toHaveLength(1));
    expect(result.current.view.selected).toEqual(["b"]);
  });

  it("shows the spinner on the first read", async () => {
    const first = deferred<unknown>();
    api.inspect.mockReturnValueOnce(first.promise);
    const { result } = render();

    await waitFor(() => expect(api.inspect).toHaveBeenCalledTimes(1));
    expect(result.current.view.reading).toBe(true);

    await act(async () => first.settle(described(wms())));
    await loaded(result);
    expect(result.current.view.reading).toBe(false);
  });

  it("previews a tile template from what resolveLayers builds for it", async () => {
    const template = "https://tiles.example.org/{z}/{x}/{y}.png";
    api.connection = connection({ kind: "xyz", url: template });
    api.inspect.mockResolvedValue(
      described(
        serviceDescriptionSchema.parse({
          kind: "xyz",
          address: template,
          title: "tiles.example.org",
          multiple: false,
          mode: "live",
          direct: true,
        })
      )
    );
    api.resolve.mockResolvedValue([resolved(template, { resource: {} })]);
    const { result } = render();
    await loaded(result);

    await waitFor(() => expect(result.current.view.preview).toEqual({ tiles: [template] }));
    expect(api.resolve).toHaveBeenCalledWith(expect.anything(), [{}]);
    expect(result.current.view.name).toBe("tiles.example.org");

    await add(result);
    expect(layers.raster.mock.calls[0][0]).toMatchObject({ url: template, resource: {}, data_type: "xyz" });
  });

  it("previews a template with a subdomain list as the map draws it: every subdomain, TMS rows", async () => {
    const template = "https://tiles{switch:0,1}.example.org/{z}/{x}/{-y}.png";
    api.connection = connection({ kind: "xyz", url: template });
    api.inspect.mockResolvedValue(
      described(
        serviceDescriptionSchema.parse({
          kind: "xyz",
          address: template,
          title: "tiles0.example.org",
          multiple: false,
          mode: "live",
          direct: true,
        })
      )
    );
    api.resolve.mockResolvedValue([resolved(template, { resource: {} })]);
    const { result } = render();
    await loaded(result);

    await waitFor(() =>
      expect(result.current.view.preview).toEqual({
        tiles: ["https://tiles0.example.org/{z}/{x}/{y}.png", "https://tiles1.example.org/{z}/{x}/{y}.png"],
        scheme: "tms",
      })
    );
  });

  it.each([
    ["a 400", new ApiError(400, "The service address holds a backslash, a space or a control character")],
    [
      "a 422",
      new ApiError(422, undefined, ["The service address holds a backslash, a space or a control character"]),
    ],
  ])("says an address with characters it may not hold is refused, for %s alike", async (_name, refusal) => {
    const template = "https://tiles.example.org/{z}/{x}/{y}.png";
    api.connection = connection({ kind: "xyz", url: template });
    api.inspect.mockResolvedValue(
      described(
        serviceDescriptionSchema.parse({
          kind: "xyz",
          address: template,
          title: "tiles.example.org",
          multiple: false,
          mode: "live",
          direct: true,
        })
      )
    );
    api.resolve.mockResolvedValue([resolved(template, { resource: {} })]);
    layers.raster.mockRejectedValueOnce(refusal);
    vi.mocked(toast.error).mockClear();
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const { result } = render();
    await loaded(result);

    await add(result);
    expect(toast.error).toHaveBeenCalledWith("address_characters_not_allowed");
    quiet.mockRestore();
  });

  it("previews a COG through the cog protocol's address", async () => {
    const file = "https://data.example.org/dgm1.tif";
    api.connection = connection({ kind: "cog", url: file });
    api.inspect.mockResolvedValue(
      described(
        serviceDescriptionSchema.parse({
          kind: "cog",
          address: file,
          title: "dgm1",
          multiple: false,
          mode: "live",
          direct: true,
        })
      )
    );
    api.resolve.mockResolvedValue([resolved(file, { resource: {} })]);
    const { result } = render();
    await loaded(result);

    await waitFor(() => expect(result.current.view.preview).toEqual({ cog: file }));
  });
});
