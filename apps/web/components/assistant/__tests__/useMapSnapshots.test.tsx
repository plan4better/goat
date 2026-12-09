import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type MapBridge, registerMapBridge } from "@/lib/assistant/mapBridge";
import type { AssistantMessage } from "@/lib/assistant/types";

import { resetAnsweredSnapshots, useMapSnapshots } from "@/components/assistant/useMapSnapshots";

vi.mock("@/lib/assistant/http", () => ({
  assistantUrl: (path: string) => `https://assistant.test${path}`,
  authHeaders: async () => ({ Authorization: "Bearer t" }),
}));

const PROJECT = "p1";
const ask = (requestId: string, projectId: string | null = PROJECT): AssistantMessage =>
  ({
    id: `m-${requestId}`,
    role: "assistant",
    parts: [
      { type: "data-map-snapshot", data: { request_id: requestId, run_id: "r1", project_id: projectId } },
    ],
  }) as unknown as AssistantMessage;

const unregister: Array<() => void> = [];
function openMap(picture: Blob | null) {
  const bridge = {
    projectId: PROJECT,
    isEditor: true,
    followStyles: vi.fn(async () => undefined),
    settle: vi.fn(async () => undefined),
    followMap: vi.fn(async () => undefined),
    applyView: vi.fn(() => undefined),
    snapshot: vi.fn(async () => picture),
  } satisfies MapBridge;
  unregister.push(registerMapBridge(bridge));
  return bridge;
}

const fetchMock = vi.fn(async () => new Response(null, { status: 202 }));
beforeEach(() => {
  resetAnsweredSnapshots();
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  unregister.splice(0).forEach((remove) => remove());
  vi.unstubAllGlobals();
});

describe("useMapSnapshots", () => {
  it("answers a running answer's ask with the map's picture, once", async () => {
    const picture = new Blob(["jpeg"], { type: "image/jpeg" });
    const map = openMap(picture);
    const hook = renderHook(({ list }) => useMapSnapshots(list, [], "c1"), {
      initialProps: { list: [ask("a1")] },
    });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("https://assistant.test/conversations/c1/runs/r1/snapshots/a1");
    expect(init.body).toBe(picture);
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("image/jpeg");
    hook.rerender({ list: [ask("a1")] });
    expect(map.snapshot).toHaveBeenCalledTimes(1);
  });

  it("says there is no picture when no map of the project is open, and leaves stored asks alone", async () => {
    openMap(null);
    renderHook(() => useMapSnapshots([ask("old"), ask("a2", "other")], [ask("old")], "c1"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("https://assistant.test/conversations/c1/runs/r1/snapshots/a2?unavailable=true");
    expect(init.body).toBeUndefined();
  });
});
