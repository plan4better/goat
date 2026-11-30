import {
  type APIRequestContext,
  type BrowserContext,
  type Locator,
  type Page,
  type Request,
  type Response,
  expect,
  request,
  test,
} from "@playwright/test";
import { randomBytes } from "crypto";

import { GEOAPI_URL, PROCESSES_URL, waitForJob } from "../fixtures/datasets";
import { createProject, deleteProject } from "../fixtures/projects";
import {
  LAYER_COLOR,
  LAYER_NAME,
  LAYER_TITLE,
  type ProtectedWms,
  startProtectedWms,
} from "../fixtures/protectedWms";
import { API_URL, apiAs, needsAuth, storageStatePath, userOf } from "../fixtures/users";

/**
 * Saved connections against a protected WMS: a person signs in to a service
 * once, GOAT keeps the sign-in on the server and draws the layer through its
 * gateway, and nothing the browser sends or receives carries the password or
 * the key. The service is a local test double (`fixtures/protectedWms.ts`);
 * GOAT reaches it only on a stack that lists 127.0.0.1 in
 * CONNECTION_PRIVATE_HOSTS and has a CONNECTION_SECRETS_KEY, so the specs skip
 * themselves where the stack has no secrets key (CI).
 */
needsAuth(test);

const SIGN_IN = {
  username: "e2e-wms-reader",
  password: `pw${randomBytes(12).toString("hex")}`,
  apiKey: `key${randomBytes(12).toString("hex")}`,
};

/** Every form a secret could travel in: as typed, and inside a basic sign-in header. */
const SECRET_FORMS = [
  SIGN_IN.password,
  SIGN_IN.apiKey,
  Buffer.from(`${SIGN_IN.username}:${SIGN_IN.password}`).toString("base64"),
];

/** The gateway path of a tile of a server delivered layer. */
const LAYER_TILE = /\/layers\/([0-9a-f-]{36})\/proxy\/tiles\/\d+\/\d+\/\d+/;

const pathOf = (url: string): string => {
  try {
    return new URL(url).pathname;
  } catch {
    return url;
  }
};

const hidden = (text: string): string =>
  SECRET_FORMS.reduce((out, secret) => out.split(secret).join("<secret>"), text);

const carries = (text: string | null | undefined): boolean =>
  !!text && SECRET_FORMS.some((secret) => text.includes(secret));

/** The two requests that must carry the sign-in the person typed: reading the
 * service with it (geoapi) and saving the connection (core). */
const typedSignIn = (sent: Request): "inspect" | "create" | undefined => {
  if (sent.method() !== "POST") return undefined;
  const path = pathOf(sent.url());
  if (path.endsWith("/connections/inspect")) return "inspect";
  if (path.endsWith("/api/v2/connection")) return "create";
  return undefined;
};

type SecretWatch = {
  /** What carried a secret where it must not, without the secret. */
  findings: string[];
  /** Which of the two sign-in requests carried it, as they must. */
  carriedBy: Set<"inspect" | "create">;
  /** Requests the browser sent to the service itself. */
  direct: string[];
  /** Responses whose body could not be read, so the check above never saw it. */
  unreadable: string[];
  /** Waits for every body read so far. */
  settle: () => Promise<void>;
};

/** Statuses whose responses carry no body to read: redirects, 204 and 304. */
const NO_BODY = (status: number) => status === 204 || (status >= 300 && status < 400);

/**
 * Responses whose body may go unread. Playwright cannot read the body of a
 * response the page dropped on a navigation or a reload, so a few such
 * responses are expected; many would mean the watch saw too little to stand
 * for the run. Not yet calibrated against a run of the specs: raise it with a
 * reason if a spec legitimately drops more.
 */
const UNREADABLE_MAX = 5;

/** Watches every request and response of the browser context for the secrets. */
const watchSecrets = (context: BrowserContext, service: ProtectedWms): SecretWatch => {
  const findings: string[] = [];
  const carriedBy = new Set<"inspect" | "create">();
  const direct: string[] = [];
  const unreadable: string[] = [];
  const pending: Promise<unknown>[] = [];
  const serviceHost = new URL(service.url).host;

  const onRequest = (sent: Request) => {
    const url = sent.url();
    const label = `${sent.method()} ${pathOf(url)}`;
    if (new URL(url).host === serviceHost) direct.push(label);
    let decoded = url;
    try {
      decoded = decodeURIComponent(url);
    } catch {
      // A URL that does not decode is checked as it is.
    }
    if (carries(url) || carries(decoded)) findings.push(`request address: ${hidden(label)}`);
    pending.push(
      (async () => {
        const headers = await sent.allHeaders().catch(() => ({}) as Record<string, string>);
        for (const [name, value] of Object.entries(headers)) {
          if (carries(value)) findings.push(`request header ${name}: ${hidden(label)}`);
        }
        const body = sent.postData();
        if (!carries(body)) return;
        const allowed = typedSignIn(sent);
        if (allowed) carriedBy.add(allowed);
        else findings.push(`request body: ${hidden(label)}`);
      })()
    );
  };

  const onResponse = (response: Response) => {
    const label = `${response.request().method()} ${pathOf(response.url())} (${response.status()})`;
    pending.push(
      (async () => {
        const headers = await response.allHeaders().catch(() => ({}) as Record<string, string>);
        for (const [name, value] of Object.entries(headers)) {
          if (carries(value)) findings.push(`response header ${name}: ${hidden(label)}`);
        }
        if (NO_BODY(response.status())) return;
        const body = await response.body().catch(() => undefined);
        if (body === undefined) unreadable.push(label);
        else if (carries(body.toString("latin1"))) findings.push(`response body: ${hidden(label)}`);
      })()
    );
  };

  context.on("request", onRequest);
  context.on("response", onResponse);
  return {
    findings,
    carriedBy,
    direct,
    unreadable,
    settle: async () => {
      // Bodies read while waiting may add more reads.
      for (let done = 0; done < pending.length; ) {
        const batch = pending.slice(done);
        done = pending.length;
        await Promise.all(batch);
      }
    },
  };
};

const expectNoLeaks = async (watch: SecretWatch) => {
  await watch.settle();
  expect(watch.findings, "the password or the key reached the browser").toEqual([]);
  expect(watch.direct, "the browser asked the protected service itself").toEqual([]);
  expect(
    watch.unreadable.length,
    `responses whose body the watch could not read: ${watch.unreadable.map(hidden).join(", ")}`
  ).toBeLessThanOrEqual(UNREADABLE_MAX);
};

const json = async <T>(response: {
  ok: () => boolean;
  text: () => Promise<string>;
  json: () => Promise<unknown>;
}) => {
  expect(response.ok(), hidden(await response.text())).toBeTruthy();
  return (await response.json()) as T;
};

/** The id of the caller's personal space, where a connection made outside a project is saved. */
const personalSpace = async (api: APIRequestContext): Promise<string> => {
  const spaces = await json<{ id: string; kind: string }[]>(await api.get(`${API_URL}/api/v2/space`));
  const personal = spaces.find((space) => space.kind === "personal");
  expect(personal, "no personal space").toBeTruthy();
  return personal!.id;
};

/** A basic sign-in connection, saved through the API in the caller's personal space. */
const createBasicConnection = async (
  api: APIRequestContext,
  service: ProtectedWms,
  name: string
): Promise<string> => {
  const created = await api.post(`${API_URL}/api/v2/connection`, {
    data: {
      name,
      kind: "wms",
      url: service.url,
      space_id: await personalSpace(api),
      delivery: "server",
      auth_kind: "basic",
      secret: { username: SIGN_IN.username, password: SIGN_IN.password },
      config: { version: "1.3.0", title: name, layer_count: 1 },
    },
  });
  return (await json<{ id: string }>(created)).id;
};

/** The service's one layer from a connection, as a raster layer of the project. */
const addConnectionLayer = async (
  api: APIRequestContext,
  projectId: string,
  connectionId: string,
  name: string
): Promise<string> => {
  const folders = await json<{ id: string; name: string; is_owned: boolean }[]>(
    await api.get(`${API_URL}/api/v2/folder`)
  );
  const home = folders.find((folder) => folder.name === "home" && folder.is_owned)!;
  const layer = await json<{ id: string }>(
    await api.post(`${API_URL}/api/v2/layer/raster?project_id=${projectId}`, {
      data: {
        name,
        folder_id: home.id,
        type: "raster",
        data_type: "wms",
        other_properties: {},
        connection_id: connectionId,
        resource: {
          layers: [LAYER_NAME],
          styles: ["default"],
          version: "1.3.0",
          format: "image/png",
          crs: "EPSG:3857",
        },
      },
    })
  );
  await json(await api.post(`${API_URL}/api/v2/project/${projectId}/layer?layer_ids=${layer.id}`));
  return layer.id;
};

/** Waits for a tile of a server delivered layer that the gateway answers with an image. */
const waitForGatewayTile = (page: Page, layerId?: string) =>
  page.waitForResponse(
    (response) => {
      const match = LAYER_TILE.exec(pathOf(response.url()));
      return !!match && (!layerId || match[1] === layerId) && response.status() === 200;
    },
    { timeout: 60000 }
  );

const expectPngTile = async (tile: Response) => {
  expect(tile.status()).toBe(200);
  expect(tile.headers()["content-type"]).toContain("image/png");
  const body = await tile.body();
  expect(body.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a");
};

/** Opens the project's Add layer menu on Connect data. */
const openConnectData = async (page: Page, projectId: string): Promise<Locator> => {
  await page.goto(`/map/${projectId}`);
  await page.getByRole("button", { name: "Add layer" }).click({ timeout: 30000 });
  await page.getByRole("menuitem", { name: "Connect data" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "New connection" })).toBeVisible({ timeout: 30000 });
  return dialog;
};

/**
 * New connection to the WMS with a sign-in, through the form. Returns the new
 * connection's id once the connection's own view shows the service's layer.
 */
const connectWithSignIn = async (
  page: Page,
  dialog: Locator,
  service: ProtectedWms,
  name: string,
  signIn: "basic" | "api_key"
): Promise<string> => {
  await dialog.getByRole("button", { name: "New connection" }).click();
  await dialog.getByRole("button", { name: /^WMS\b/ }).click();
  await dialog.locator("#new-connection-address").fill(service.url);
  // Read without a sign-in on leaving the field: the service refuses it.
  await dialog.locator("#new-connection-name").click();
  await expect(dialog.getByText("The service refused the sign-in")).toBeVisible({ timeout: 30000 });
  await dialog.locator("#new-connection-name").fill(name);

  const signInGroup = dialog.getByRole("group", { name: "Sign-in" });
  if (signIn === "basic") {
    await signInGroup.getByRole("button", { name: "User and password" }).click();
    await dialog.locator("#new-connection-username").fill(SIGN_IN.username);
    await dialog.locator("#new-connection-password").fill(SIGN_IN.password);
  } else {
    await signInGroup.getByRole("button", { name: "API key" }).click();
    await dialog.locator("#new-connection-key").fill(SIGN_IN.apiKey);
  }

  const created = page.waitForResponse(
    (response) => typedSignIn(response.request()) === "create" && response.status() === 201
  );
  await dialog.getByRole("button", { name: "Connect", exact: true }).click();
  const connection = (await (await created).json()) as { id: string; delivery: string };
  // A sign-in is always read and drawn by the server.
  expect(connection.delivery).toBe("server");
  await expect(dialog.getByText(LAYER_TITLE)).toBeVisible({ timeout: 30000 });
  return connection.id;
};

/** Ticks the service's layer in the connection view and adds it to the project. */
const addTheLayer = async (page: Page, dialog: Locator): Promise<string> => {
  const row = dialog.getByRole("listitem").filter({ hasText: LAYER_TITLE }).getByRole("button");
  if ((await row.getAttribute("aria-pressed")) !== "true") await row.click();
  await expect(row).toHaveAttribute("aria-pressed", "true");
  const created = page.waitForResponse(
    (response) =>
      response.request().method() === "POST" &&
      pathOf(response.url()).endsWith("/api/v2/layer/raster") &&
      response.ok()
  );
  await dialog.getByRole("button", { name: /^Add 1 layers?$/ }).click();
  const layer = (await (await created).json()) as { id: string };
  await expect(dialog).toBeHidden({ timeout: 30000 });
  return layer.id;
};

/** An A4 portrait layout with one map over Munich, where the service's layer covers everything. */
const PRINT_LAYOUT = {
  page: {
    size: "A4",
    orientation: "portrait",
    margins: { top: 10, right: 10, bottom: 10, left: 10 },
    snapToGuides: true,
    showRulers: false,
  },
  layout: { type: "grid", columns: 12, rows: 12, gap: 5 },
  elements: [
    {
      id: "map-1",
      type: "map",
      position: { x: 10, y: 28, width: 190, height: 210, z_index: 1 },
      config: { viewState: { latitude: 48.13, longitude: 11.57, zoom: 11, bearing: 0, pitch: 0 } },
      style: { padding: 0, opacity: 1 },
    },
  ],
};

type Frame = { left: number; top: number; right: number; bottom: number };

/** Inside the layout's map frame, as fractions of the A4 page, kept clear of its edges. */
const MAP_FRAME: Frame = { left: 20 / 210, top: 40 / 297, right: 190 / 210, bottom: 225 / 297 };
/** The empty part of the page below the map. */
const BELOW_MAP: Frame = { left: 20 / 210, top: 250 / 297, right: 190 / 210, bottom: 280 / 297 };

/**
 * How much of a part of a printed page carries the layer's colour. The
 * layer is drawn over the grey basemap and under its labels, so a pixel counts
 * when its red and blue stand above its green by at least a third of the
 * layer colour's own margins, which no grey has.
 */
const layerShareOf = (page: Page, png: Buffer, frame: Frame) =>
  page.evaluate(
    async ({ data, color, frame }) => {
      const [red, green, blue] = color;
      const image = new Image();
      image.src = `data:image/png;base64,${data}`;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = image.width;
      canvas.height = image.height;
      const context = canvas.getContext("2d")!;
      context.drawImage(image, 0, 0);
      const x = Math.round(frame.left * image.width);
      const y = Math.round(frame.top * image.height);
      const width = Math.round((frame.right - frame.left) * image.width);
      const height = Math.round((frame.bottom - frame.top) * image.height);
      const pixels = context.getImageData(x, y, width, height).data;
      let hits = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        const tinted =
          pixels[i] - pixels[i + 1] >= (red - green) / 3 &&
          pixels[i + 2] - pixels[i + 1] >= (blue - green) / 3;
        if (tinted) hits += 1;
      }
      return hits / (width * height);
    },
    { data: png.toString("base64"), color: [...LAYER_COLOR], frame }
  );

test.describe("a protected WMS", () => {
  let wms: ProtectedWms;
  let projectId: string;
  const connections: string[] = [];
  const layers: string[] = [];

  test.beforeAll(async () => {
    const owner = await apiAs("owner");
    try {
      const features = await json<{ connection_secrets?: boolean }>(
        await owner.get(`${API_URL}/api/v2/users/me/features`)
      );
      test.skip(!features.connection_secrets, "the stack has no CONNECTION_SECRETS_KEY");
    } finally {
      await owner.dispose();
    }
  });

  test.beforeEach(async () => {
    wms = await startProtectedWms(SIGN_IN);
    const owner = await apiAs("owner");
    try {
      projectId = await createProject(owner, `E2E Connections ${Date.now()}`);
    } finally {
      await owner.dispose();
    }
  });

  test.afterEach(async () => {
    const owner = await apiAs("owner");
    try {
      await deleteProject(owner, projectId);
      for (const id of layers.splice(0)) await owner.delete(`${API_URL}/api/v2/layer/${id}`);
      for (const id of connections.splice(0)) await owner.delete(`${API_URL}/api/v2/connection/${id}`);
    } finally {
      await owner.dispose();
    }
    await wms?.close();
  });

  test("connects a basic-auth WMS and draws its tiles", async ({ page }) => {
    const watch = watchSecrets(page.context(), wms);
    const dialog = await openConnectData(page, projectId);
    connections.push(await connectWithSignIn(page, dialog, wms, `E2E Basic WMS ${Date.now()}`, "basic"));

    const tile = waitForGatewayTile(page);
    const layerId = await addTheLayer(page, dialog);
    layers.push(layerId);
    const answered = await tile;
    expect(LAYER_TILE.exec(pathOf(answered.url()))![1]).toBe(layerId);
    await expectPngTile(answered);
    expect(wms.getMapCount(), "the service drew no tile for GOAT").toBeGreaterThan(0);
    // The first read, without the sign-in, was refused by the service itself.
    expect(wms.refusedCount(), "the service refused nothing").toBeGreaterThan(0);

    await expectNoLeaks(watch);
    // The typed sign-in did travel, to the two requests that need it: the
    // check above saw it and would have caught it anywhere else.
    expect([...watch.carriedBy].sort()).toEqual(["create", "inspect"]);
  });

  test("API key connection: the description the browser receives and every legend path hold no key", async ({
    page,
  }) => {
    const watch = watchSecrets(page.context(), wms);
    // Every body read is kept, so the checks below wait for all of them.
    const reads: Promise<unknown>[] = [];
    const descriptions: string[] = [];
    page.on("response", (response) => {
      if (pathOf(response.url()).endsWith("/connections/inspect") && response.ok()) {
        reads.push(response.text().then((text) => descriptions.push(text)));
      }
    });
    const accesses: { path: string; legends: string[] }[] = [];
    page.on("response", (response) => {
      const path = pathOf(response.url());
      if (/\/(layers|connections)\/[0-9a-f-]{36}\/access$/.test(path) && response.ok()) {
        reads.push(
          response
            .json()
            .then((body: { legends?: string[] }) => accesses.push({ path, legends: body.legends ?? [] }))
        );
      }
    });

    const dialog = await openConnectData(page, projectId);
    const connectionId = await connectWithSignIn(page, dialog, wms, `E2E Key WMS ${Date.now()}`, "api_key");
    connections.push(connectionId);
    const tile = waitForGatewayTile(page);
    const layerId = await addTheLayer(page, dialog);
    layers.push(layerId);
    await expectPngTile(await tile);
    await expect
      .poll(() => accesses.some((access) => access.path.startsWith(`/layers/${layerId}`)), { timeout: 30000 })
      .toBe(true);
    // Settled, not all fulfilled: a body the page dropped is counted by the watch.
    await Promise.allSettled(reads);
    expect(wms.refusedCount(), "the service refused nothing").toBeGreaterThan(0);

    // The service echoes the key into its legend and GetMap addresses; the
    // descriptions the browser got carry neither the key nor those addresses.
    const described = descriptions.filter((text) => text.includes(LAYER_NAME));
    expect(described.length, "no description reached the browser").toBeGreaterThan(0);
    for (const text of described) {
      expect(text).not.toContain(SIGN_IN.apiKey);
      expect(text.toLowerCase()).not.toContain("apikey=");
      const { description } = JSON.parse(text) as {
        description?: { layers: { styles?: { legend_url?: string | null }[] }[] };
      };
      for (const style of description?.layers.flatMap((layer) => layer.styles ?? []) ?? []) {
        if (style.legend_url) expect(style.legend_url).not.toContain(new URL(wms.url).host);
      }
    }

    // Every legend path the gateway hands out is its own signed path, and it
    // draws the service's legend with the key added on the server.
    const legends = accesses.flatMap((access) => access.legends);
    expect(legends.length, "no legend path was handed out").toBeGreaterThan(0);
    for (const legend of legends) {
      expect(legend).not.toContain(SIGN_IN.apiKey);
      expect(legend.toLowerCase()).not.toContain("apikey");
      expect(legend).not.toContain(new URL(wms.url).host);
    }
    // The signed path alone opens it: no token goes with it.
    const plain = await request.newContext();
    try {
      const layerLegend = accesses.find((access) => access.path.startsWith(`/layers/${layerId}`))!.legends[0];
      const image = await plain.get(`${GEOAPI_URL}${layerLegend}`);
      expect(image.status()).toBe(200);
      expect(image.headers()["content-type"]).toContain("image/png");
    } finally {
      await plain.dispose();
    }
    expect(wms.legendCount(), "the gateway drew no legend").toBeGreaterThan(0);

    await expectNoLeaks(watch);
    expect([...watch.carriedBy].sort()).toEqual(["create", "inspect"]);
  });

  test.describe("shared with a second user", () => {
    test.use({ storageState: storageStatePath("editor") });
    let editorProjectId: string | undefined;
    let editorLayer: string | undefined;

    test.afterEach(async () => {
      const editor = await apiAs("editor");
      try {
        await deleteProject(editor, editorProjectId);
        if (editorLayer) await editor.delete(`${API_URL}/api/v2/layer/${editorLayer}`);
      } finally {
        await editor.dispose();
      }
      editorProjectId = editorLayer = undefined;
    });

    test("a second user with a share adds a layer", async ({ page }) => {
      const name = `E2E Shared WMS ${Date.now()}`;
      const owner = await apiAs("owner");
      const editor = await apiAs("editor");
      try {
        const connectionId = await createBasicConnection(owner, wms, name);
        connections.push(connectionId);
        const listed = async () =>
          (
            await json<{ items: { id: string }[] }>(
              await editor.get(`${API_URL}/api/v2/connection?scope=all`)
            )
          ).items.some((item) => item.id === connectionId);
        expect(await listed(), "the editor sees the connection before it is shared").toBe(false);
        await json(
          await owner.post(`${API_URL}/api/v2/connection/${connectionId}/share`, {
            data: { grantee_type: "user", grantee_id: userOf("editor").id, role: "connection-viewer" },
          })
        );
        expect(await listed(), "the share did not reach the editor").toBe(true);
        editorProjectId = await createProject(editor, `E2E Connections Editor ${Date.now()}`);
      } finally {
        await owner.dispose();
        await editor.dispose();
      }

      const watch = watchSecrets(page.context(), wms);
      const dialog = await openConnectData(page, editorProjectId!);
      await dialog.getByRole("button", { name: "All connections" }).click();
      await dialog.getByRole("button", { name, exact: true }).click();
      await expect(dialog.getByText(LAYER_TITLE)).toBeVisible({ timeout: 30000 });

      const tile = waitForGatewayTile(page);
      editorLayer = await addTheLayer(page, dialog);
      await expectPngTile(await tile);
      expect(wms.getMapCount()).toBeGreaterThan(0);
      await expectNoLeaks(watch);
      expect(watch.carriedBy.size, "the editor never typed the sign-in").toBe(0);
    });
  });

  test.describe("a project with the layer", () => {
    let connectionId: string;
    let layerId: string;

    test.beforeEach(async () => {
      const owner = await apiAs("owner");
      try {
        connectionId = await createBasicConnection(owner, wms, `E2E Project WMS ${Date.now()}`);
        connections.push(connectionId);
        layerId = await addConnectionLayer(owner, projectId, connectionId, "E2E Protected Layer");
        layers.push(layerId);
      } finally {
        await owner.dispose();
      }
    });

    test("published without allow_public shows Not shared for public use; with it, the public page draws the tiles", async ({
      page,
      browser,
    }) => {
      // The owner publishes and is told which layers stay hidden.
      await page.goto(`/map/${projectId}`);
      await page.getByRole("button", { name: "Share" }).click({ timeout: 30000 });
      const share = page.getByRole("dialog").filter({ hasText: "Share “" });
      await share.getByRole("tab", { name: "Public" }).click();
      await expect(
        share.getByText("1 layer comes from a connection that is not shared for public use.")
      ).toBeVisible();
      await share.getByRole("button", { name: "Publish to web" }).click();
      await expect(share.getByText("Published", { exact: true })).toBeVisible({ timeout: 30000 });

      const visitor = await browser.newContext({ storageState: { cookies: [], origins: [] } });
      try {
        const watch = watchSecrets(visitor, wms);
        const anonymous = await visitor.newPage();
        const refused = anonymous.waitForResponse((response) =>
          pathOf(response.url()).endsWith(`/layers/${layerId}/access`)
        );
        await anonymous.goto(`/map/public/${projectId}`);
        const answer = await refused;
        expect(answer.status()).toBe(403);
        expect(await answer.json()).toEqual({ detail: "not_shared_for_public_use" });
        await expect(anonymous.getByText("Not shared for public use")).toBeVisible({ timeout: 30000 });
        const drawnBefore = wms.getMapCount();

        // "Can be shown in published projects" on the connection.
        const owner = await apiAs("owner");
        try {
          await json(
            await owner.patch(`${API_URL}/api/v2/connection/${connectionId}`, {
              data: { allow_public: true },
            })
          );
        } finally {
          await owner.dispose();
        }

        const tile = waitForGatewayTile(anonymous, layerId);
        await anonymous.reload();
        await expectPngTile(await tile);
        expect(wms.getMapCount()).toBeGreaterThan(drawnBefore);
        await expect(anonymous.getByText("Not shared for public use")).toBeHidden();
        await expectNoLeaks(watch);
      } finally {
        await visitor.close();
      }
    });

    test("print draws the layer", async ({ page }) => {
      // The print job runs in Windmill and renders the layout in a browser of its own.
      test.setTimeout(360000);
      const owner = await apiAs("owner");
      let png: Buffer;
      try {
        const layout = await json<{ id: string }>(
          await owner.post(`${API_URL}/api/v2/project/${projectId}/report-layout`, {
            data: { name: "E2E Print", config: PRINT_LAYOUT },
          })
        );
        const submitted = await json<{ jobID: string }>(
          await owner.post(`${PROCESSES_URL}/processes/print_report/execution`, {
            data: {
              inputs: {
                project_id: projectId,
                layout_id: layout.id,
                layout_name: "E2E Print",
                format: "png",
                dpi: 72,
              },
            },
          })
        );
        const job = await waitForJob(owner, submitted.jobID, 300000);
        expect(job.status, job.message).toBe("successful");
        const results = await json<{ download_url?: string; result?: { download_url?: string } }>(
          await owner.get(`${PROCESSES_URL}/jobs/${submitted.jobID}/results`)
        );
        // The job's record names the layout, never the connection's sign-in.
        expect(carries(JSON.stringify([job, results])), "the print job carries a secret").toBe(false);
        const downloadUrl = results.download_url ?? results.result?.download_url;
        expect(downloadUrl, "the print job named no file").toBeTruthy();
        const plain = await request.newContext();
        try {
          const file = await plain.get(downloadUrl!);
          expect(file.status()).toBe(200);
          png = await file.body();
        } finally {
          await plain.dispose();
        }
      } finally {
        await owner.dispose();
      }
      await test.info().attach("print", { body: png, contentType: "image/png" });
      expect(png.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a");
      expect(wms.getMapCount(), "the print drew no tile of the service").toBeGreaterThan(0);
      // The layer covers the map frame, and only the map frame, in its colour.
      expect(await layerShareOf(page, png, MAP_FRAME)).toBeGreaterThan(0.5);
      expect(await layerShareOf(page, png, BELOW_MAP)).toBeLessThan(0.01);
    });
  });
});
