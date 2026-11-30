import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/apiError";
import type { ConnectionLayerState, ConnectionSummary } from "@/lib/validations/connection";

import {
  type GatewayLayer,
  allAnswered,
  gatewayLayerOf,
  refreshLayerAccess,
  resetGatewayAccess,
  useGatewayAccess,
  withGateway,
} from "@/hooks/map/useGatewayAccess";

const access = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/connections", () => ({
  getLayerAccess: access,
  gatewayUrl: (path: string) => `https://geoapi.example.org${path}`,
}));
/** The viewer's session token: none for an anonymous viewer of a published project. */
const session = vi.hoisted(() => ({ token: "token" as string | null }));
vi.mock("@/lib/api/fetcher", () => ({ getAccessToken: () => Promise.resolve(session.token) }));

const summary = (
  delivery: "server" | "browser",
  kind: ConnectionSummary["kind"] = "wms"
): ConnectionSummary => ({
  id: "00000000-0000-0000-0000-0000000000c1",
  name: "Aerial",
  kind,
  status: "ok",
  delivery,
  allow_public: false,
  trashed: false,
});

const layer = (extra: Partial<GatewayLayer> = {}): GatewayLayer => ({
  key: "7",
  layerId: "dataset-7",
  connection: summary("server"),
  connection_state: "ok",
  ...extra,
});

/** A layer whose read says its connection needs the sign-in. */
const hidden = (extra: Partial<GatewayLayer> = {}): GatewayLayer =>
  layer({
    connection: { ...summary("server"), status: "needs_sign_in" },
    connection_state: "needs_sign_in",
    ...extra,
  });

/** The same layer read again after its sign-in was fixed: core sets the connection's status to unknown. */
const fixed = (extra: Partial<GatewayLayer> = {}): GatewayLayer =>
  layer({ connection: { ...summary("server"), status: "unknown" }, ...extra });

/** What the gateway answers while the service refuses the sign-in it has. */
const unreachable = () => new ApiError(502);

/** An answer whose paths work for `ttl` seconds from when it arrives (answers are set up before the clock moves). */
const signed = (n: number, ttl = 900) => ({
  tiles: `/layers/dataset-7/proxy/tiles/{z}/{x}/{y}?v=1&exp=${n}&sig=s${n}`,
  legends: [`/layers/dataset-7/proxy/legend/0?v=1&exp=${n}&sig=s${n}`],
  get expires_at() {
    return Math.floor(Date.now() / 1000) + ttl;
  },
});

/** An answer without `expires_at`. */
const unexpiring = (n: number) => {
  const { tiles, legends } = signed(n);
  return { tiles, legends };
};

/** Lets the mocked answer arrive, then moves the clock on. */
const advance = async (ms: number) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

describe("useGatewayAccess", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    // On a whole second, as the gateway's expires_at is.
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    access.mockReset();
    session.token = "token";
    resetGatewayAccess();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks for access once and refreshes before expiry", async () => {
    access.mockResolvedValueOnce(signed(1)).mockResolvedValueOnce(signed(2));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    expect(result.current["7"].state).toBe("loading");
    await advance(0);
    expect(access).toHaveBeenCalledTimes(1);
    expect(result.current["7"]).toEqual({
      state: "ok",
      tiles: "https://geoapi.example.org/layers/dataset-7/proxy/tiles/{z}/{x}/{y}?v=1&exp=1&sig=s1",
      legends: ["https://geoapi.example.org/layers/dataset-7/proxy/legend/0?v=1&exp=1&sig=s1"],
    });

    await advance(719_000);
    expect(access).toHaveBeenCalledTimes(1);
    await advance(1_000);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current["7"].tiles).toContain("sig=s2");
  });

  it("a shorter lifetime from the gateway is asked for again sooner, and its paths expire by it", async () => {
    access.mockResolvedValueOnce(signed(1, 300)).mockResolvedValueOnce(signed(2, 300));
    const { result, unmount } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    await advance(239_000);
    expect(access).toHaveBeenCalledTimes(1);
    await advance(1_000);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current["7"].tiles).toContain("sig=s2");

    // The second answer, from 240 s, works until 540 s: a caller from then on is not handed it.
    unmount();
    await advance(300_000);
    access.mockResolvedValueOnce(signed(3, 300));
    const seen: string[] = [];
    renderHook(() => {
      const answer = useGatewayAccess([layer()]);
      seen.push(answer["7"].state);
      return answer;
    });
    expect(seen[0]).toBe("loading");
    await advance(0);
    expect(access).toHaveBeenCalledTimes(3);
  });

  it("an answer without expires_at is asked for again at the usual point", async () => {
    access.mockResolvedValueOnce(unexpiring(1)).mockResolvedValueOnce(unexpiring(2));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(result.current["7"].state).toBe("ok");
    await advance(719_000);
    expect(access).toHaveBeenCalledTimes(1);
    await advance(1_000);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current["7"].tiles).toContain("sig=s2");
  });

  it("an expires_at already past by this browser's clock falls back to the usual lifetime, not a loop", async () => {
    access.mockResolvedValueOnce(signed(1, -60)).mockResolvedValueOnce(signed(2, -60));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(result.current["7"].state).toBe("ok");
    await advance(719_000);
    expect(access).toHaveBeenCalledTimes(1);
    await advance(1_000);
    expect(access).toHaveBeenCalledTimes(2);
  });

  it("hands out the size the gateway names for its tiles, and none when it names none", async () => {
    // The map draws each image at this size; the tile path asks the service for images of it.
    access.mockResolvedValueOnce({ ...signed(1), tile_size: 512 });
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(result.current["7"]).toMatchObject({ state: "ok", tileSize: 512 });

    resetGatewayAccess();
    access.mockResolvedValueOnce({ ...signed(2), tile_size: null });
    const tiles = renderHook(() => useGatewayAccess([layer({ key: "8", layerId: "xyz" })]));
    await advance(0);
    expect(tiles.result.current["8"].state).toBe("ok");
    expect(tiles.result.current["8"]).not.toHaveProperty("tileSize");
  });

  it("an anonymous viewer refused stops at once", async () => {
    session.token = null;
    access.mockRejectedValue(new ApiError(403, "not_shared_for_public_use"));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(result.current["7"]).toEqual({ state: "not_public", legends: [] });
    await advance(7_200_000);
    expect(access).toHaveBeenCalledTimes(1);
  });

  it("a signed-in viewer refused with a 403 is asked once more after a minute, then stops", async () => {
    access.mockRejectedValue(new ApiError(403, "not_shared_for_public_use"));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    // The state shows at once.
    expect(result.current["7"]).toEqual({ state: "not_public", legends: [] });
    await advance(59_000);
    expect(access).toHaveBeenCalledTimes(1);
    await advance(1_000);
    expect(access).toHaveBeenCalledTimes(2);
    await advance(7_200_000);
    expect(access).toHaveBeenCalledTimes(2);
  });

  it("the second ask draws when the session was only missing for a moment", async () => {
    access.mockRejectedValueOnce(new ApiError(403, "not_shared_for_public_use")).mockResolvedValue(signed(2));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(result.current["7"].state).toBe("not_public");
    await advance(60_000);
    expect(result.current["7"].tiles).toContain("sig=s2");
  });

  it.each([
    // The connection is trashed while the map is open: no second ask.
    [404, "Layer not found", "source_missing", 2],
    // The connection's share is revoked: one second ask for a signed-in viewer, never a loop.
    [403, "not_shared_for_public_use", "not_public", 3],
  ] as const)(
    "a refused refresh (%i) replaces the tiles, so the layer stops drawing",
    async (status, detail, state, calls) => {
      access.mockResolvedValueOnce(signed(1)).mockRejectedValue(new ApiError(status, detail));
      const { result } = renderHook(() => useGatewayAccess([layer()]));
      await advance(0);
      expect(result.current["7"].state).toBe("ok");
      await advance(720_000);
      expect(result.current["7"]).toEqual({ state, legends: [] });
      await advance(7_200_000);
      expect(result.current["7"]).toEqual({ state, legends: [] });
      expect(access).toHaveBeenCalledTimes(calls);
    }
  );

  it("maps 404 no_longer_offered and other 404s", async () => {
    access.mockImplementation((id: string) =>
      Promise.reject(new ApiError(404, id === "gone" ? "no_longer_offered" : "Layer not found"))
    );
    const { result } = renderHook(() =>
      useGatewayAccess([layer({ key: "1", layerId: "gone" }), layer({ key: "2", layerId: "trashed" })])
    );
    await advance(0);
    expect(result.current["1"].state).toBe("no_longer_offered");
    expect(result.current["2"].state).toBe("source_missing");
    await advance(7_200_000);
    expect(access).toHaveBeenCalledTimes(2);
  });

  it("a server error is asked again later, keeping what was there", async () => {
    access
      .mockResolvedValueOnce(signed(1))
      .mockRejectedValueOnce(new ApiError(502))
      .mockResolvedValueOnce(signed(3));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    await advance(720_000);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current["7"].tiles).toContain("sig=s1");
    await advance(60_000);
    expect(access).toHaveBeenCalledTimes(3);
    expect(result.current["7"].tiles).toContain("sig=s3");
  });

  it("browser layers never call the gateway", async () => {
    const { result } = renderHook(() =>
      useGatewayAccess([
        layer({ connection: summary("browser") }),
        layer({ key: "8", connection: null }),
        layer({ key: "9", connection_state: "source_missing" }),
        layer({ key: "10", connection_state: "no_longer_offered" }),
      ])
    );
    await advance(7_200_000);
    expect(access).not.toHaveBeenCalled();
    expect(result.current).toEqual({});
  });

  it("a layer whose read asks for the sign-in is still asked, so a service that answers again clears it", async () => {
    access.mockResolvedValue(signed(1));
    const { result } = renderHook(() => useGatewayAccess([layer({ connection_state: "needs_sign_in" })]));
    await advance(0);
    expect(access).toHaveBeenCalledTimes(1);
    expect(access).toHaveBeenCalledWith("dataset-7", { style: undefined });
    // It is not drawn while its read says so: nothing is handed out for it.
    expect(result.current).toEqual({});
  });

  it("a print never waits for a layer that asks for the sign-in while the gateway fails it", async () => {
    access.mockImplementation((layerId: string) =>
      layerId === "dataset-7" ? Promise.reject(new ApiError(502)) : Promise.resolve(signed(1))
    );
    const { result } = renderHook(() =>
      useGatewayAccess([
        layer({ connection_state: "needs_sign_in" }),
        layer({ key: "8", layerId: "dataset-8" }),
      ])
    );
    await advance(0);
    expect(access).toHaveBeenCalledWith("dataset-7", { style: undefined });
    expect(Object.keys(result.current)).toEqual(["8"]);
    expect(allAnswered(result.current)).toBe(true);
  });

  it("layers the gateway does not draw are not asked: a WFS copy, a COG", async () => {
    const { result } = renderHook(() =>
      useGatewayAccess([
        layer({ key: "1", connection: summary("server", "wfs") }),
        layer({ key: "2", connection: summary("server", "cog") }),
      ])
    );
    await advance(7_200_000);
    expect(access).not.toHaveBeenCalled();
    expect(result.current).toEqual({});
  });

  it("a second caller with the same layer and style makes no request", async () => {
    access.mockResolvedValue(signed(1));
    const map = renderHook(() => useGatewayAccess([layer()]));
    const legend = renderHook(() => useGatewayAccess([layer({ key: "legend" })]));
    await advance(0);
    expect(access).toHaveBeenCalledTimes(1);
    expect(legend.result.current.legend.legends).toEqual(map.result.current["7"].legends);
    // The legend goes away: the map still refreshes, once.
    legend.unmount();
    await advance(720_000);
    expect(access).toHaveBeenCalledTimes(2);
  });

  it("asks again with the chosen service style", async () => {
    access.mockResolvedValue(signed(1));
    const { rerender } = renderHook(({ style }) => useGatewayAccess([layer({ serviceStyle: style })]), {
      initialProps: { style: undefined as string | undefined },
    });
    await advance(0);
    expect(access).toHaveBeenLastCalledWith("dataset-7", { style: undefined });
    rerender({ style: "night" });
    await advance(0);
    expect(access).toHaveBeenCalledTimes(2);
    expect(access).toHaveBeenLastCalledWith("dataset-7", { style: "night" });
    rerender({ style: "night" });
    await advance(0);
    expect(access).toHaveBeenCalledTimes(2);
  });

  it("a layer no longer shown stops refreshing", async () => {
    access.mockResolvedValue(signed(1));
    const { unmount } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    unmount();
    await advance(7_200_000);
    expect(access).toHaveBeenCalledTimes(1);
  });

  it("a refusal is forgotten with its last caller: the next one asks once", async () => {
    access.mockRejectedValueOnce(new ApiError(404, "Layer not found")).mockResolvedValueOnce(signed(1));
    const first = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(first.result.current["7"].state).toBe("source_missing");
    first.unmount();
    const again = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(access).toHaveBeenCalledTimes(2);
    expect(again.result.current["7"].state).toBe("ok");
  });

  it("a refused layer asks again when the layer read's connection changes, once", async () => {
    session.token = null;
    access.mockRejectedValueOnce(new ApiError(403, "not_shared_for_public_use")).mockResolvedValue(signed(1));
    const { result, rerender } = renderHook(
      ({ allowPublic }) =>
        useGatewayAccess([layer({ connection: { ...summary("server"), allow_public: allowPublic } })]),
      { initialProps: { allowPublic: false } }
    );
    await advance(0);
    expect(result.current["7"].state).toBe("not_public");
    rerender({ allowPublic: true });
    await advance(0);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current["7"].state).toBe("ok");
    rerender({ allowPublic: true });
    await advance(0);
    expect(access).toHaveBeenCalledTimes(2);
  });

  it("another layer coming or going leaves a refused layer alone", async () => {
    access.mockImplementation((id: string) =>
      id === "dataset-7" ? Promise.reject(new ApiError(404, "Layer not found")) : Promise.resolve(signed(1))
    );
    const { result, rerender } = renderHook(
      ({ more }) => useGatewayAccess(more ? [layer(), layer({ key: "8", layerId: "dataset-8" })] : [layer()]),
      { initialProps: { more: false } }
    );
    await advance(0);
    rerender({ more: true });
    await advance(0);
    rerender({ more: false });
    await advance(0);
    expect(access.mock.calls.map(([id]) => id)).toEqual(["dataset-7", "dataset-8"]);
    expect(result.current["7"].state).toBe("source_missing");
  });

  it("paths older than their lifetime are not handed out again", async () => {
    access.mockResolvedValueOnce(signed(1)).mockResolvedValueOnce(signed(2));
    const first = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    first.unmount();
    await advance(900_000);
    // Not even the first render hands out the old paths.
    const seen: string[] = [];
    const again = renderHook(() => {
      const answer = useGatewayAccess([layer()]);
      seen.push(answer["7"].state);
      return answer;
    });
    expect(seen[0]).toBe("loading");
    expect(again.result.current["7"].state).toBe("loading");
    await advance(0);
    expect(again.result.current["7"].tiles).toContain("sig=s2");
  });

  it("refreshLayerAccess asks a refused layer once more", async () => {
    access.mockRejectedValueOnce(new ApiError(404, "Layer not found")).mockResolvedValueOnce(signed(1));
    const { result } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    expect(result.current["7"].state).toBe("source_missing");
    act(() => refreshLayerAccess(["dataset-7"]));
    await advance(0);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current["7"].state).toBe("ok");
  });

  it("refreshLayerAccess asks a layer waiting after failures at once, and its wait starts over", async () => {
    access
      .mockRejectedValueOnce(unreachable())
      .mockRejectedValueOnce(unreachable())
      .mockRejectedValueOnce(unreachable())
      .mockResolvedValue(signed(1));
    const { result, rerender } = renderHook(({ shown }) => useGatewayAccess([shown]), {
      initialProps: { shown: hidden() },
    });
    await advance(0);
    await advance(15_000);
    // Two failures: the next ask would wait twice the first step.
    expect(access).toHaveBeenCalledTimes(2);

    // The sign-in was fixed from the tree, which asks once more while the layers are still read again.
    act(() => refreshLayerAccess(["dataset-7"]));
    await advance(0);
    expect(access).toHaveBeenCalledTimes(3);
    // That ask failed as well: the wait starts again from its first step, and nothing asks in between.
    await advance(14_999);
    expect(access).toHaveBeenCalledTimes(3);
    await advance(1);
    expect(access).toHaveBeenCalledTimes(4);

    // The layers read again: the answer is handed out, with no further ask.
    rerender({ shown: fixed() });
    await advance(0);
    expect(result.current["7"].tiles).toContain("sig=s1");
    expect(access).toHaveBeenCalledTimes(4);
  });

  it("refreshLayerAccess while an ask is on its way: a failure of that ask waits only the first step", async () => {
    let fail: (error: unknown) => void = () => undefined;
    access
      .mockRejectedValueOnce(unreachable())
      .mockRejectedValueOnce(unreachable())
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            fail = reject;
          })
      )
      .mockResolvedValue(signed(1));
    renderHook(() => useGatewayAccess([hidden()]));
    await advance(0);
    await advance(15_000);
    await advance(30_000);
    expect(access).toHaveBeenCalledTimes(3);

    act(() => refreshLayerAccess(["dataset-7"]));
    await advance(0);
    // No second request while one is on its way.
    expect(access).toHaveBeenCalledTimes(3);
    await act(async () => fail(unreachable()));
    await advance(14_999);
    expect(access).toHaveBeenCalledTimes(3);
    await advance(1);
    expect(access).toHaveBeenCalledTimes(4);
  });

  it("refreshLayerAccess leaves a layer alone whose answer drew", async () => {
    access.mockResolvedValue(signed(1));
    renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    act(() => refreshLayerAccess());
    await advance(0);
    expect(access).toHaveBeenCalledTimes(1);
  });

  it("a layer waiting after failures is asked at once when the read's connection changes", async () => {
    access
      .mockRejectedValueOnce(unreachable())
      .mockRejectedValueOnce(unreachable())
      .mockResolvedValue(signed(1));
    // Three refused tiles in a row mark the connection failed, which still draws the layer.
    const { result, rerender } = renderHook(
      ({ status }) => useGatewayAccess([layer({ connection: { ...summary("server"), status } })]),
      { initialProps: { status: "failed" as ConnectionSummary["status"] } }
    );
    await advance(0);
    await advance(15_000);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current["7"].state).toBe("loading");

    // The sign-in was fixed: core sets the status to unknown.
    rerender({ status: "unknown" });
    await advance(0);
    expect(access).toHaveBeenCalledTimes(3);
    expect(result.current["7"].tiles).toContain("sig=s1");
    rerender({ status: "unknown" });
    await advance(0);
    expect(access).toHaveBeenCalledTimes(3);
  });

  it("a layer handed out again is asked at once while it has nothing to show", async () => {
    access
      .mockRejectedValueOnce(unreachable())
      .mockRejectedValueOnce(unreachable())
      .mockResolvedValue(signed(1));
    // A read without the connection's status, as a published project's layers come.
    const connection = { delivery: "server", kind: "wms" } as const;
    const { result, rerender } = renderHook(
      ({ state }) => useGatewayAccess([layer({ connection, connection_state: state })]),
      { initialProps: { state: "needs_sign_in" as ConnectionLayerState } }
    );
    await advance(0);
    await advance(15_000);
    expect(access).toHaveBeenCalledTimes(2);
    expect(result.current).toEqual({});

    rerender({ state: "ok" });
    expect(result.current["7"].state).toBe("loading");
    await advance(0);
    expect(access).toHaveBeenCalledTimes(3);
    expect(result.current["7"].tiles).toContain("sig=s1");
  });

  it("a refused layer handed out again shows its refusal without asking", async () => {
    access.mockRejectedValue(new ApiError(404, "Layer not found"));
    const connection = { delivery: "server", kind: "wms" } as const;
    const { result, rerender } = renderHook(
      ({ state }) => useGatewayAccess([layer({ connection, connection_state: state })]),
      { initialProps: { state: "needs_sign_in" as ConnectionLayerState } }
    );
    await advance(0);
    rerender({ state: "ok" });
    await advance(7_200_000);
    expect(result.current["7"].state).toBe("source_missing");
    expect(access).toHaveBeenCalledTimes(1);
  });

  it("the map and the tree read the fixed sign-in together: one ask at once, then drawn", async () => {
    access
      .mockRejectedValueOnce(unreachable())
      .mockRejectedValueOnce(unreachable())
      .mockResolvedValue(signed(1));
    const map = renderHook(({ shown }) => useGatewayAccess([shown]), { initialProps: { shown: hidden() } });
    const tree = renderHook(({ shown }) => useGatewayAccess([shown]), {
      initialProps: { shown: hidden({ key: "tree" }) },
    });
    await advance(0);
    await advance(15_000);
    expect(access).toHaveBeenCalledTimes(2);

    map.rerender({ shown: fixed() });
    tree.rerender({ shown: fixed({ key: "tree" }) });
    await advance(0);
    expect(access).toHaveBeenCalledTimes(3);
    expect(map.result.current["7"].tiles).toContain("sig=s1");
    expect(tree.result.current.tree.tiles).toContain("sig=s1");
    await advance(60_000);
    expect(access).toHaveBeenCalledTimes(3);
  });

  it("the answer keeps its identity while nothing changes", async () => {
    access.mockResolvedValue(signed(1));
    const { result, rerender } = renderHook(() => useGatewayAccess([layer()]));
    await advance(0);
    const first = result.current;
    rerender();
    expect(result.current).toBe(first);
  });
});

describe("view layers and their access", () => {
  it("a view layer asks with its dataset and its style's service style", () => {
    expect(
      gatewayLayerOf({
        id: 7,
        layer_id: "dataset-7",
        connection: summary("server"),
        connection_state: "ok",
        style: { document: { version: "1.0.0", kind: "raster", render: { service_style: "night" } } },
      })
    ).toEqual({
      key: "7",
      layerId: "dataset-7",
      connection: summary("server"),
      connection_state: "ok",
      serviceStyle: "night",
    });
  });

  it("only layers with an answer get their access", () => {
    const layers = [{ id: 7 }, { id: 8 }];
    const ok = { state: "ok" as const, tiles: "t", legends: [] };
    expect(withGateway(layers, { "7": ok })).toEqual([{ id: 7, gateway: ok }, { id: 8 }]);
    expect(withGateway(layers, {})).toBe(layers);
  });
});
