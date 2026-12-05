import { act, renderHook, waitFor } from "@testing-library/react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/apiError";
import type { ConnectionKind } from "@/lib/validations/connection";

import { useNewConnectionFlow } from "@/hooks/addLayer/useNewConnectionFlow";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("react-toastify", () => ({ toast: { error: vi.fn() } }));

/** The gateway and core, as the connections module reaches them; the courier itself runs for real. */
const api = vi.hoisted(() => ({
  inspect: vi.fn(),
  create: vi.fn(),
  refresh: vi.fn(),
  /** What the duplicate lookup answers. */
  existing: [] as unknown[],
  /** Each lookup's params, null asking nothing. */
  asked: [] as unknown[],
}));
vi.mock("@/lib/api/connections", () => ({
  inspectService: api.inspect,
  getLayerBounds: vi.fn(),
  createConnection: api.create,
  refreshConnections: api.refresh,
  useConnections: (params?: unknown) => {
    api.asked.push(params);
    return {
      connections: params ? api.existing : [],
      failing: 0,
      isLoading: false,
      isError: undefined,
      mutate: vi.fn(),
    };
  },
}));

const features = vi.hoisted(() => ({ value: { connection_secrets: true } as unknown }));
vi.mock("@/lib/api/users", () => ({ useFeatures: () => ({ features: features.value, isLoading: false }) }));

const PERSONAL = "00000000-0000-4000-8000-0000000000a1";
const TEAM = "00000000-0000-4000-8000-0000000000a2";
const ORG = "00000000-0000-4000-8000-0000000000a3";
const SPACES = [
  { id: PERSONAL, kind: "personal", name: "u1", default_role: "editor" },
  { id: TEAM, kind: "team", name: "Team A", default_role: "editor" },
  { id: ORG, kind: "organization", name: "Plan Org", default_role: "viewer" },
];
const spaces = vi.hoisted(() => ({ loaded: true }));
vi.mock("@/lib/api/content", () => ({
  useSpaces: () => ({ spaces: spaces.loaded ? SPACES : [] }),
  refreshContentFeed: vi.fn(),
}));

const project = vi.hoisted(() => ({ value: undefined as { space_id?: string } | undefined }));
vi.mock("@/lib/api/projects", () => ({ useProject: () => ({ project: project.value }) }));

const WMS = "https://geo.example.org/wms";
const CAPS = "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities";
const WMS_FIXTURE = readFileSync(path.join(__dirname, "fixtures/wms-1.3.0.xml"), "utf8");

const description = (overrides: Record<string, unknown> = {}) => ({
  kind: "wms",
  address: WMS,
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

const described = (
  fetchedBy: string,
  overrides: Record<string, unknown> = {},
  probeUrl: string | null = CAPS
) => ({
  state: "described",
  need: [],
  description: description(overrides),
  fetched_by: fetchedBy,
  probe_url: probeUrl,
});

const failed = (failure: string, detail: string | null = null) => ({
  state: "failed",
  need: [],
  fetched_by: "server",
  failure,
  detail,
});

const fetchMock = vi.fn();

const render = (props: { projectId?: string; spaceId?: string | null } = {}) => {
  const onCreated = vi.fn();
  const hook = renderHook(() => useNewConnectionFlow({ spaceId: PERSONAL, ...props, onCreated }));
  return { ...hook, onCreated };
};

type Hook = ReturnType<typeof render>["result"];

/** The form filled for one kind, as a tile pick and typing leave it. */
const fill = (
  result: Hook,
  {
    address = WMS,
    kind = "wms",
    name = "Musterstadt",
  }: { address?: string; kind?: ConnectionKind; name?: string } = {}
) => {
  act(() => result.current.form.setAddress(address));
  act(() => result.current.form.setKind(kind));
  act(() => result.current.form.setName(name));
};

const connect = async (result: Hook) => {
  await act(async () => {
    await result.current.action.run();
  });
};

const createdBody = () => api.create.mock.calls[0][0];

beforeEach(() => {
  api.inspect.mockReset();
  api.create.mockReset().mockResolvedValue({ id: "00000000-0000-4000-8000-0000000000c1" });
  api.refresh.mockReset();
  api.existing = [];
  api.asked = [];
  features.value = { connection_secrets: true };
  project.value = undefined;
  spaces.loaded = true;
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

describe("useNewConnectionFlow", () => {
  it("lets the server read the service and keeps browser delivery when the probe loads", async () => {
    api.inspect.mockResolvedValue(described("server"));
    fetchMock.mockResolvedValue(new Response("", { status: 200 }));
    const { result, onCreated } = render();
    fill(result);

    await connect(result);

    expect(fetchMock).toHaveBeenCalledWith(CAPS, { credentials: "omit" });
    expect(createdBody()).toMatchObject({
      name: "Musterstadt",
      kind: "wms",
      url: WMS,
      space_id: PERSONAL,
      delivery: "browser",
      auth_kind: "none",
      config: { version: "1.3.0", title: "Geoportal Musterstadt", layer_count: 2 },
    });
    expect(createdBody().secret).toBeUndefined();
    expect(api.refresh).toHaveBeenCalled();
    expect(onCreated).toHaveBeenCalledWith("00000000-0000-4000-8000-0000000000c1");
    expect(result.current.form.viaGateway).toBe(false);
  });

  it("falls back to the gateway when the browser is blocked", async () => {
    api.inspect.mockResolvedValue(described("server"));
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const { result, onCreated } = render();
    fill(result);

    await connect(result);

    expect(createdBody().delivery).toBe("server");
    expect(result.current.form.viaGateway).toBe(true);
    expect(onCreated).toHaveBeenCalled();
  });

  it("does not fall back without a secrets key", async () => {
    features.value = { connection_secrets: false };
    api.inspect.mockResolvedValue(described("server"));
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const { result, onCreated } = render();
    fill(result);

    await connect(result);

    expect(api.create).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
    expect(result.current.form.failure).toBe("browser_blocked");
    expect(result.current.form.address).toBe(WMS);
    expect(result.current.form.name).toBe("Musterstadt");
  });

  it("carries documents for a service only the browser reaches", async () => {
    api.inspect
      .mockResolvedValueOnce({ state: "need_documents", need: [CAPS], fetched_by: null, probe_url: CAPS })
      .mockResolvedValueOnce(described("browser"));
    fetchMock.mockResolvedValue(
      new Response(WMS_FIXTURE, { status: 200, headers: { "Content-Type": "text/xml" } })
    );
    const { result } = render();
    fill(result);

    await connect(result);

    // One fetch: the document the gateway asked for, and no probe after it.
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, second] = api.inspect.mock.calls;
    expect(second[0].documents).toEqual([
      expect.objectContaining({
        url: CAPS,
        status: 200,
        body_base64: Buffer.from(WMS_FIXTURE).toString("base64"),
      }),
    ]);
    expect(createdBody().delivery).toBe("browser");
  });

  it("reads a sign-in only through the server", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render();
    fill(result);
    act(() => result.current.form.setAuthKind("basic"));
    act(() => result.current.form.setUsername("planner"));
    act(() => result.current.form.setPassword("s3cret"));

    await connect(result);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(api.inspect).toHaveBeenCalledTimes(1);
    expect(api.inspect.mock.calls[0][0]).toMatchObject({
      url: WMS,
      kind: "wms",
      auth_kind: "basic",
      username: "planner",
      password: "s3cret",
    });
    expect(createdBody()).toMatchObject({
      delivery: "server",
      auth_kind: "basic",
      secret: { username: "planner", password: "s3cret" },
    });
  });

  it("never lets the browser fetch for a sign-in, even when documents are asked for", async () => {
    api.inspect.mockResolvedValue({
      state: "need_documents",
      need: [CAPS],
      fetched_by: null,
      probe_url: CAPS,
    });
    const { result, onCreated } = render();
    fill(result);
    act(() => result.current.form.setAuthKind("basic"));
    act(() => result.current.form.setUsername("planner"));
    act(() => result.current.form.setPassword("s3cret"));

    await connect(result);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(api.inspect).toHaveBeenCalledTimes(1);
    expect(result.current.form.failure).toBe("unreachable");
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("sends an API key with where it goes", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render();
    fill(result);
    act(() => result.current.form.setAuthKind("api_key"));
    act(() => result.current.form.setApiKey("k-123"));
    act(() => result.current.form.setApiKeyIn("header"));
    act(() => result.current.form.setApiKeyName("X-Key"));

    await connect(result);

    expect(api.inspect.mock.calls[0][0]).toMatchObject({
      auth_kind: "api_key",
      key: "k-123",
      api_key_in: "header",
      api_key_name: "X-Key",
    });
    expect(createdBody()).toMatchObject({
      delivery: "server",
      auth_kind: "api_key",
      secret: { key: "k-123" },
      config: { api_key_in: "header", api_key_name: "X-Key" },
    });
  });

  it("names the query parameter apikey unless told otherwise", () => {
    const { result } = render();
    expect(result.current.form.apiKeyIn).toBe("query");
    expect(result.current.form.apiKeyName).toBe("apikey");
  });

  it("says the service refused the sign-in", async () => {
    api.inspect.mockResolvedValue(failed("refused_sign_in"));
    const { result, onCreated } = render();
    fill(result);
    act(() => result.current.form.setAuthKind("basic"));
    act(() => result.current.form.setUsername("planner"));
    act(() => result.current.form.setPassword("wrong"));

    await connect(result);

    expect(result.current.form.failure).toBe("refused_sign_in");
    expect(api.create).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
    expect(result.current.form).toMatchObject({
      address: WMS,
      kind: "wms",
      name: "Musterstadt",
      authKind: "basic",
      username: "planner",
      password: "wrong",
    });
  });

  it("shows the service's own error text", async () => {
    api.inspect.mockResolvedValue(failed("unrecognised", "Layer x unknown"));
    const { result } = render();
    fill(result);

    await connect(result);

    expect(result.current.form.failure).toBe("unrecognised");
    expect(result.current.form.failureDetail).toBe("Layer x unknown");
  });

  it("says the address is unreachable when the gateway refuses the request", async () => {
    api.inspect.mockRejectedValue(new ApiError(503, "The gateway is not ready"));
    const { result } = render();
    fill(result);

    await connect(result);

    expect(result.current.form.failure).toBe("unreachable");
    expect(api.create).not.toHaveBeenCalled();
  });

  it("says a sign-in needs https when core refuses it for that reason", async () => {
    api.inspect.mockResolvedValue(described("server"));
    api.create.mockRejectedValue(new ApiError(400, "A sign-in needs an https address"));
    const { result, onCreated } = render();
    fill(result, { address: "http://geo.example.org/wms" });
    act(() => result.current.form.setAuthKind("basic"));
    act(() => result.current.form.setUsername("planner"));
    act(() => result.current.form.setPassword("s3cret"));

    await connect(result);

    expect(result.current.form.failure).toBe("needs_https");
    expect(onCreated).not.toHaveBeenCalled();
    expect(result.current.form.password).toBe("s3cret");
  });

  it("warns that a sign-in needs https before connecting, without blocking it", () => {
    const { result } = render();
    fill(result, { address: "http://geo.example.org/wms" });
    expect(result.current.form.needsHttps).toBe(false);
    act(() => result.current.form.setAuthKind("basic"));
    expect(result.current.form.needsHttps).toBe(true);
  });

  it("detects the kind from the address and names the connection after the service", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render();
    act(() => result.current.form.setAddress(WMS));

    await act(async () => {
      await result.current.form.detect();
    });

    expect(api.inspect.mock.calls[0][0]).toEqual({ url: WMS, documents: [] });
    expect(result.current.form.kind).toBe("wms");
    expect(result.current.form.detected).toEqual({
      kind: "wms",
      version: "1.3.0",
      title: "Geoportal Musterstadt",
      layerCount: 2,
    });
    expect(result.current.form.name).toBe("Geoportal Musterstadt");
    expect(result.current.form.modeChoice).toBe(false);
  });

  it("cuts a long service title to the 255 characters a connection's name holds", async () => {
    // Characters as core counts them: one outside the BMP is one character, never half of one.
    const title = "a".repeat(254) + "𝔊".repeat(10);
    const cut = "a".repeat(254) + "𝔊";
    api.inspect.mockResolvedValue(described("server", { title }));
    fetchMock.mockResolvedValue(new Response("", { status: 200 }));
    const { result } = render();
    act(() => result.current.form.setAddress(WMS));
    await act(async () => {
      await result.current.form.detect();
    });
    expect(result.current.form.name).toBe(cut);

    await connect(result);

    expect(createdBody().name).toBe(cut);
    expect(createdBody().config.title).toBe(cut);
  });

  it("offers the mode choice when the address also offers WFS", async () => {
    api.inspect
      .mockResolvedValueOnce(described("server", { also_wfs: { version: "2.0.0", count: 9 } }))
      .mockResolvedValueOnce(
        described("server", {
          kind: "wfs",
          mode: "copy",
          version: "2.0.0",
          layers: new Array(9).fill({ name: "t" }),
        })
      );
    const { result } = render();
    act(() => result.current.form.setAddress(WMS));
    await act(async () => {
      await result.current.form.detect();
    });
    expect(result.current.form.modeChoice).toBe(true);
    expect(result.current.form.detected?.alsoWfs).toEqual({ version: "2.0.0", count: 9 });

    act(() => result.current.form.setKind("wfs"));

    expect(result.current.form.kind).toBe("wfs");
    await waitFor(() => expect(api.inspect).toHaveBeenCalledTimes(2));
    expect(api.inspect.mock.calls[1][0]).toMatchObject({ url: WMS, kind: "wfs" });
    await waitFor(() => expect(result.current.form.detected?.kind).toBe("wfs"));
    // The choice stays, so the live view can be chosen again.
    expect(result.current.form.modeChoice).toBe(true);
    expect(result.current.form.detected?.alsoWfs).toEqual({ version: "2.0.0", count: 9 });
  });

  it("drops the mode choice when the address changes", async () => {
    api.inspect.mockResolvedValue(described("server", { also_wfs: { version: "2.0.0", count: 9 } }));
    const { result } = render();
    act(() => result.current.form.setAddress(WMS));
    await act(async () => {
      await result.current.form.detect();
    });

    act(() => result.current.form.setAddress("https://other.example.org/wms"));

    expect(result.current.form.modeChoice).toBe(false);
    expect(result.current.form.detected).toBeUndefined();
  });

  it("ignores an answer for an address that has changed since", async () => {
    let answer: (value: unknown) => void = () => undefined;
    api.inspect.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const { result } = render();
    act(() => result.current.form.setAddress(WMS));
    let detecting: Promise<void> = Promise.resolve();
    act(() => {
      detecting = result.current.form.detect();
    });
    act(() => result.current.form.setAddress("https://other.example.org/wms"));

    await act(async () => {
      answer(described("server"));
      await detecting;
    });

    expect(result.current.form.detected).toBeUndefined();
    expect(result.current.form.kind).toBeUndefined();
  });

  it("connects while a detection still runs, and drops the detection's answer", async () => {
    let answerDetection: (value: unknown) => void = () => undefined;
    api.inspect
      .mockReturnValueOnce(new Promise((resolve) => (answerDetection = resolve)))
      .mockResolvedValueOnce(described("server"));
    fetchMock.mockResolvedValue(new Response("", { status: 200 }));
    const { result, onCreated } = render();
    fill(result);
    act(() => {
      void result.current.form.detect();
    });
    expect(result.current.form.detecting).toBe(true);
    expect(result.current.action.disabled).toBe(false);

    await connect(result);
    await act(async () => {
      answerDetection(failed("unreachable"));
    });

    expect(onCreated).toHaveBeenCalledTimes(1);
    expect(result.current.form.detecting).toBe(false);
    expect(result.current.form.failure).toBeUndefined();
  });

  it("hints at a key in the address and keeps it", async () => {
    const address = "https://t.example.org/{z}/{x}/{y}.png?apikey=abc";
    api.inspect.mockResolvedValue(
      described(
        "server",
        { kind: "xyz", address, direct: true, multiple: false, version: null, layers: [{ name: "t" }] },
        "https://t.example.org/0/0/0.png?apikey=abc"
      )
    );
    fetchMock.mockResolvedValue(new Response("", { status: 200 }));
    const { result } = render();
    fill(result, { address, kind: "xyz" });

    expect(result.current.form.keyInAddress).toBe(true);
    await connect(result);

    expect(createdBody().url).toBe(address);
    expect(createdBody().delivery).toBe("browser");
    // The duplicate lookup never sends the key.
    expect(api.asked).toContainEqual({ url: "https://t.example.org/{z}/{x}/{y}.png", kind: "xyz" });
    expect(JSON.stringify(api.asked)).not.toContain("abc");
  });

  it("raises no key hint for registry-only names", () => {
    const { result } = render();
    fill(result, { address: "https://data.example.org/a.tif?sr=b&sig=c&st=1", kind: "cog" });
    expect(result.current.form.keyInAddress).toBe(false);
  });

  it("raises no key hint once the key is a sign-in", () => {
    const { result } = render();
    fill(result, { address: "https://t.example.org/{z}/{x}/{y}.png?token=abc", kind: "xyz" });
    expect(result.current.form.keyInAddress).toBe(true);
    act(() => result.current.form.setAuthKind("api_key"));
    expect(result.current.form.keyInAddress).toBe(false);
  });

  it("offers the existing connection", async () => {
    const existing = {
      id: "00000000-0000-4000-8000-0000000000e1",
      name: "Musterstadt",
      kind: "wms",
      space_id: TEAM,
    };
    api.existing = [existing];
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render();
    act(() => result.current.form.setAddress(`${WMS}?token=abc`));
    // Nothing is looked up while the address is typed.
    expect(api.asked.every((params) => params === null)).toBe(true);

    await act(async () => {
      await result.current.form.detect();
    });

    expect(api.asked).toContainEqual({ url: WMS, kind: "wms" });
    expect(result.current.form.duplicate).toEqual(existing);
    expect(result.current.form.sharedDuplicate).toBeUndefined();
    expect(result.current.action.disabled).toBe(false);
  });

  it("points to a connection with the address that is only shared with the user, and still connects", async () => {
    const shared = {
      id: "00000000-0000-4000-8000-0000000000e2",
      name: "Musterstadt",
      kind: "wms",
      space_id: "00000000-0000-4000-8000-0000000000a9",
    };
    api.existing = [shared];
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render();
    act(() => result.current.form.setAddress(WMS));

    await act(async () => {
      await result.current.form.detect();
    });

    expect(api.asked).toContainEqual({ url: WMS, kind: "wms" });
    expect(result.current.form.duplicate).toBeUndefined();
    expect(result.current.form.sharedDuplicate).toEqual(shared);
    expect(result.current.action.disabled).toBe(false);
  });

  it("names the user's own match over one shared with them", async () => {
    const shared = {
      id: "00000000-0000-4000-8000-0000000000e2",
      name: "A shared",
      kind: "wms",
      space_id: "00000000-0000-4000-8000-0000000000a9",
    };
    const own = {
      id: "00000000-0000-4000-8000-0000000000e1",
      name: "B mine",
      kind: "wms",
      space_id: PERSONAL,
    };
    api.existing = [shared, own];
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render();
    act(() => result.current.form.setAddress(WMS));

    await act(async () => {
      await result.current.form.detect();
    });

    expect(result.current.form.duplicate).toEqual(own);
    expect(result.current.form.sharedDuplicate).toBeUndefined();
  });

  it("offers the existing connection, but never asks about an address with a user name or password", async () => {
    api.existing = [{ id: "00000000-0000-4000-8000-0000000000e1", name: "Musterstadt", kind: "wms" }];
    api.inspect.mockResolvedValue(failed("invalid"));
    const { result } = render();
    fill(result, { address: "https://planner:s3cret@geo.example.org/wms" });

    await act(async () => {
      await result.current.form.detect();
    });

    expect(api.inspect).toHaveBeenCalled();
    expect(api.asked.every((params) => params === null)).toBe(true);
    expect(JSON.stringify(api.asked)).not.toContain("s3cret");
    expect(result.current.form.duplicate).toBeUndefined();
  });

  it("offers the existing connection, asking without the API key's own query parameter", async () => {
    api.inspect.mockResolvedValue(described("server"));
    const { result } = render();
    fill(result, { address: `${WMS}?myKey=k-123&map=a` });
    act(() => result.current.form.setAuthKind("api_key"));
    act(() => result.current.form.setApiKeyName("myKey"));

    await act(async () => {
      await result.current.form.detect();
    });

    expect(api.asked).toContainEqual({ url: `${WMS}?map=a`, kind: "wms" });
    expect(JSON.stringify(api.asked)).not.toContain("k-123");
  });

  it("hides sign-in without a secrets key", () => {
    features.value = { connection_secrets: false };
    const { result } = render();
    fill(result);
    expect(result.current.form.signInAvailable).toBe(false);
    expect(result.current.form.signInNeedsKey).toBe(true);
    // A COG takes no sign-in at all, so there is no key to need.
    act(() => result.current.form.setKind("cog"));
    expect(result.current.form.signInNeedsKey).toBe(false);
  });

  it("offers no sign-in while the features load, and waits for them to connect", () => {
    features.value = undefined;
    const { result } = render();
    fill(result);
    expect(result.current.form.signInAvailable).toBe(false);
    // Not known yet: nothing is said about a secrets key.
    expect(result.current.form.signInNeedsKey).toBe(false);
    expect(result.current.action.disabled).toBe(true);
  });

  it("offers no sign-in for COG", async () => {
    const address = "https://data.example.org/dgm1.tif";
    api.inspect.mockResolvedValue(
      described("server", { kind: "cog", address, direct: true, multiple: false, version: null }, null)
    );
    fetchMock.mockResolvedValue(new Response("", { status: 200 }));
    const { result } = render();
    fill(result, { address, kind: "cog" });
    act(() => result.current.form.setAuthKind("basic"));
    act(() => result.current.form.setUsername("planner"));
    act(() => result.current.form.setPassword("s3cret"));

    expect(result.current.form.signInAvailable).toBe(false);
    await connect(result);

    expect(api.inspect.mock.calls[0][0].auth_kind).toBeUndefined();
    expect(api.inspect.mock.calls[0][0].password).toBeUndefined();
    // The gateway names no probe for a COG, and the browser never fetches the file to find out.
    expect(fetchMock).not.toHaveBeenCalled();
    expect(createdBody()).toMatchObject({ kind: "cog", delivery: "browser", auth_kind: "none" });
    expect(createdBody().secret).toBeUndefined();
  });

  it("refuses a COG the browser cannot load where the gateway names a probe, with no gateway to fall back on", async () => {
    const address = "https://data.example.org/dgm1.tif";
    api.inspect.mockResolvedValue(
      described("server", { kind: "cog", address, direct: true, multiple: false, version: null }, address)
    );
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const { result } = render();
    fill(result, { address, kind: "cog" });

    await connect(result);

    expect(result.current.form.failure).toBe("unreachable");
    expect(api.create).not.toHaveBeenCalled();
  });

  it("says where it is saved", () => {
    project.value = { space_id: TEAM };
    const { result } = render({ projectId: "p1", spaceId: undefined });
    expect(result.current.form.savedIn).toEqual({ spaceName: "Team A", shared: true });
  });

  it("saves outside a project in the space it was opened from, else in the personal space", () => {
    const fromSpace = render({ spaceId: ORG });
    expect(fromSpace.result.current.form.savedIn).toEqual({ spaceName: "Plan Org", shared: true });

    const anywhere = render({ spaceId: undefined });
    expect(anywhere.result.current.form.savedIn).toEqual({ spaceName: "my_content", shared: false });
  });

  it("says nothing of where it is saved, and waits, until the space is known", () => {
    const folderLoading = render({ spaceId: null });
    fill(folderLoading.result);
    expect(folderLoading.result.current.form.savedIn).toBeUndefined();
    expect(folderLoading.result.current.action.disabled).toBe(true);

    spaces.loaded = false;
    const spacesLoading = render({ spaceId: TEAM });
    fill(spacesLoading.result);
    expect(spacesLoading.result.current.form.savedIn).toBeUndefined();
    expect(spacesLoading.result.current.action.disabled).toBe(true);
  });

  it("creates the connection in the project's space", async () => {
    project.value = { space_id: TEAM };
    api.inspect.mockResolvedValue(described("server"));
    fetchMock.mockResolvedValue(new Response("", { status: 200 }));
    const { result } = render({ projectId: "p1", spaceId: PERSONAL });
    fill(result);

    await connect(result);

    expect(createdBody().space_id).toBe(TEAM);
  });

  it("forgets everything, the sign-in included, on reset", () => {
    const { result } = render();
    fill(result);
    act(() => result.current.form.setAuthKind("basic"));
    act(() => result.current.form.setPassword("s3cret"));

    act(() => result.current.reset());

    expect(result.current.form).toMatchObject({ address: "", password: "", authKind: "none", name: "" });
    expect(result.current.form.kind).toBeUndefined();
  });
});
