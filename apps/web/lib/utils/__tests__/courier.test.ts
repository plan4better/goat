import { readFileSync } from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { boundsWithCourier, fetchDocuments, inspectWithCourier, probe } from "@/lib/utils/courier";
import { inspectResultSchema } from "@/lib/validations/connection";

const { inspectMock, boundsMock } = vi.hoisted(() => ({ inspectMock: vi.fn(), boundsMock: vi.fn() }));
vi.mock("@/lib/api/connections", () => ({ inspectService: inspectMock, getLayerBounds: boundsMock }));

const CAPS = "https://geo.example.org/wms?SERVICE=WMS&REQUEST=GetCapabilities";
const WFS_CAPS = "https://geo.example.org/wms?SERVICE=WFS&REQUEST=GetCapabilities";
const ACCEPT = "application/xml, text/xml, application/json, */*";
// A byte at or above 0x80 in the middle: reading the body as text would change it.
const BYTES = new Uint8Array([0x3c, 0x3f, 0x78, 0xe4, 0xff, 0x00, 0x80, 0x3e]);

const fetchMock = vi.fn();

const decode = (base64: string) => new Uint8Array(Buffer.from(base64, "base64"));

const needDocuments = (need: string[]) => ({ state: "need_documents", need, fetched_by: null });
const described = { state: "described", need: [], fetched_by: "browser", description: null };

beforeEach(() => {
  inspectMock.mockReset();
  boundsMock.mockReset();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

describe("fetchDocuments", () => {
  it("fetches each address plainly and keeps the raw bytes in base64", async () => {
    fetchMock.mockResolvedValue(
      new Response(BYTES, { status: 200, headers: { "Content-Type": "text/xml" } })
    );
    const [document] = await fetchDocuments([CAPS]);
    expect(fetchMock).toHaveBeenCalledWith(CAPS, { headers: { Accept: ACCEPT }, credentials: "omit" });
    expect(document).toMatchObject({ url: CAPS, status: 200, content_type: "text/xml" });
    expect(decode(document.body_base64 as string)).toEqual(BYTES);
  });

  it("keeps a body larger than one encoding chunk intact", async () => {
    const large = new Uint8Array(100_003).map((_, index) => (index * 7) % 256);
    fetchMock.mockResolvedValue(new Response(large, { status: 200 }));
    const [document] = await fetchDocuments([CAPS]);
    expect(document.body_base64).toBe(Buffer.from(large).toString("base64"));
  });

  it("posts at most 256 characters of a content type, as the gateway takes", async () => {
    const contentType = `text/xml; charset=utf-8; ${"x".repeat(300)}`;
    fetchMock.mockResolvedValue(
      new Response(BYTES, { status: 200, headers: { "Content-Type": contentType } })
    );
    const [document] = await fetchDocuments([CAPS]);
    expect(document.content_type).toBe(contentType.slice(0, 256));
  });

  it("posts a refusal by the service with its status and body", async () => {
    fetchMock.mockResolvedValue(new Response("<ServiceException/>", { status: 500 }));
    const [document] = await fetchDocuments([CAPS]);
    expect(document).toMatchObject({ url: CAPS, status: 500 });
    expect(Buffer.from(document.body_base64 as string, "base64").toString()).toBe("<ServiceException/>");
    expect(document.failure).toBeUndefined();
  });

  it("says a request the browser could not make failed on the network", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    expect(await fetchDocuments([CAPS])).toEqual([{ url: CAPS, failure: "network" }]);
  });
});

describe("inspectWithCourier", () => {
  it("carries the documents the gateway names and returns its next answer", async () => {
    inspectMock.mockResolvedValueOnce(needDocuments([CAPS])).mockResolvedValueOnce(described);
    fetchMock.mockResolvedValue(
      new Response(BYTES, { status: 200, headers: { "Content-Type": "text/xml" } })
    );
    const body = { url: "https://geo.example.org/wms", kind: "wms" as const };

    const result = await inspectWithCourier(body);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(CAPS);
    expect(inspectMock).toHaveBeenCalledTimes(2);
    const second = inspectMock.mock.calls[1][0];
    // Exactly the caller's body and the documents: no auth_kind or anything else added.
    expect(inspectMock.mock.calls[0][0]).toEqual({ ...body, documents: [] });
    expect(second).toEqual({ ...body, documents: expect.any(Array) });
    expect(second.documents).toHaveLength(1);
    expect(second.documents[0]).toMatchObject({ url: CAPS, status: 200, content_type: "text/xml" });
    expect(decode(second.documents[0].body_base64)).toEqual(BYTES);
    expect(result).toBe(described);
    // The caller's body is left as it was.
    expect(body).toEqual({ url: "https://geo.example.org/wms", kind: "wms" });
  });

  it("fetches nothing when the server read the service", async () => {
    inspectMock.mockResolvedValue({ ...described, fetched_by: "server" });
    await inspectWithCourier({ url: "https://geo.example.org/wms" });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(inspectMock).toHaveBeenCalledTimes(1);
  });

  it("asks for a refresh in every round", async () => {
    inspectMock.mockResolvedValueOnce(needDocuments([CAPS])).mockResolvedValueOnce(described);
    fetchMock.mockResolvedValue(new Response(BYTES, { status: 200 }));
    await inspectWithCourier({ url: "https://geo.example.org/wms", connection_id: "c-1", refresh: true });
    expect(inspectMock.mock.calls.map(([sent]) => sent.refresh)).toEqual([true, true]);
  });

  it("posts a request the browser could not make as a network failure", async () => {
    inspectMock.mockResolvedValueOnce(needDocuments([CAPS])).mockResolvedValueOnce(described);
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    await inspectWithCourier({ url: "https://geo.example.org/wms" });
    expect(inspectMock.mock.calls[1][0].documents).toEqual([{ url: CAPS, failure: "network" }]);
  });

  it("keeps the documents of earlier rounds", async () => {
    inspectMock
      .mockResolvedValueOnce(needDocuments([CAPS]))
      .mockResolvedValueOnce(needDocuments([WFS_CAPS]))
      .mockResolvedValueOnce(described);
    fetchMock.mockImplementation(async () => new Response(BYTES, { status: 200 }));
    await inspectWithCourier({ url: "https://geo.example.org/wms" });
    expect(inspectMock.mock.calls[2][0].documents.map((document: { url: string }) => document.url)).toEqual([
      CAPS,
      WFS_CAPS,
    ]);
  });

  it("stops after three rounds with the last answer", async () => {
    const third = needDocuments([WFS_CAPS]);
    inspectMock
      .mockResolvedValueOnce(needDocuments([CAPS]))
      .mockResolvedValueOnce(needDocuments([WFS_CAPS]))
      .mockResolvedValueOnce(third);
    fetchMock.mockImplementation(async () => new Response(BYTES, { status: 200 }));
    const result = await inspectWithCourier({ url: "https://geo.example.org/wms" });
    expect(inspectMock).toHaveBeenCalledTimes(3);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(result).toBe(third);
  });
});

describe("inspectResultSchema", () => {
  it("keeps the service's own error text of a failed answer", () => {
    const parsed = inspectResultSchema.parse({
      state: "failed",
      need: [],
      description: null,
      fetched_by: null,
      described_at: null,
      probe_url: null,
      failure: "unrecognised",
      upstream_status: 400,
      detail: "Layer x unknown",
    });
    expect(parsed).toMatchObject({ state: "failed", failure: "unrecognised", detail: "Layer x unknown" });
  });

  it("reads an answer from the stored description with its time", () => {
    const parsed = inspectResultSchema.parse({
      state: "described",
      description: {
        kind: "xyz",
        address: "https://tiles.example.org/{z}/{x}/{y}.png",
        title: "Tiles",
        multiple: false,
        mode: "live",
        direct: true,
      },
      fetched_by: "stored",
      described_at: "2026-11-15T09:00:00Z",
    });
    expect(parsed).toMatchObject({ fetched_by: "stored", described_at: "2026-11-15T09:00:00Z", need: [] });
    expect(parsed.description?.layers).toEqual([]);
  });
});

describe("boundsWithCourier", () => {
  it("answers the box the gateway reads from the browser's documents", async () => {
    boundsMock
      .mockResolvedValueOnce({ state: "need_documents", bbox: null, need: [CAPS] })
      .mockResolvedValueOnce({ state: "described", bbox: [5, 47, 15, 55], need: [] });
    fetchMock.mockResolvedValue(new Response(BYTES, { status: 200 }));

    expect(await boundsWithCourier("layer-1")).toEqual([5, 47, 15, 55]);
    expect(boundsMock.mock.calls[0][0]).toBe("layer-1");
    const [layerId, documents] = boundsMock.mock.calls[1];
    expect(layerId).toBe("layer-1");
    expect(documents).toHaveLength(1);
    expect(documents[0]).toMatchObject({ url: CAPS, status: 200 });
  });

  it("answers nothing for a failed answer or one without a box", async () => {
    boundsMock.mockResolvedValueOnce({ state: "failed", bbox: null, need: [] });
    expect(await boundsWithCourier("layer-1")).toBeUndefined();
    boundsMock.mockResolvedValueOnce({ state: "described", bbox: null, need: [] });
    expect(await boundsWithCourier("layer-1")).toBeUndefined();
  });

  it("answers nothing when the gateway refuses (the layer has an extent)", async () => {
    boundsMock.mockRejectedValue(Object.assign(new Error("The layer has an extent"), { status: 404 }));
    expect(await boundsWithCourier("layer-1")).toBeUndefined();
  });

  it("stops after three rounds", async () => {
    boundsMock.mockResolvedValue({ state: "need_documents", bbox: null, need: [CAPS] });
    fetchMock.mockImplementation(async () => new Response(BYTES, { status: 200 }));
    expect(await boundsWithCourier("layer-1")).toBeUndefined();
    expect(boundsMock).toHaveBeenCalledTimes(3);
  });
});

describe("probe", () => {
  it("is true when the browser loads the address", async () => {
    fetchMock.mockResolvedValue(new Response("<WMS_Capabilities/>", { status: 200 }));
    expect(await probe(CAPS)).toBe(true);
    // A plain request: no header of its own, and no cookies for the service's host.
    expect(fetchMock).toHaveBeenCalledWith(CAPS, { credentials: "omit" });
  });

  it("is true for an error answer the browser can read", async () => {
    // A regional tile set has no tile 0/0/0, yet the answer proves the browser reaches and reads the host.
    fetchMock.mockResolvedValue(new Response("", { status: 404 }));
    expect(await probe("https://tiles.example.org/0/0/0.png")).toBe(true);
    expect(fetchMock).toHaveBeenCalledWith("https://tiles.example.org/0/0/0.png", { credentials: "omit" });
  });

  it("is false when the browser may not load it", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    expect(await probe(CAPS)).toBe(false);
    expect(fetchMock).toHaveBeenCalledWith(CAPS, { credentials: "omit" });
  });
});

describe("the courier parses nothing", () => {
  it("imports no parser", () => {
    const source = readFileSync(path.join(__dirname, "..", "courier.ts"), "utf8");
    expect(source).not.toMatch(/DOMParser/);
    expect(source).not.toMatch(/["']ol\//);
    expect(source).not.toMatch(/XMLParser/);
  });
});
