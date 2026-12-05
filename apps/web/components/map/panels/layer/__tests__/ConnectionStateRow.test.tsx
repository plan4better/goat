import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/apiError";
import type { ConnectionLayerState, ConnectionSummary } from "@/lib/validations/connection";

import { MapLayerActions } from "@/types/common";

import { gatewayLayerOf, resetGatewayAccess, useGatewayAccess } from "@/hooks/map/useGatewayAccess";

import {
  ConnectionStateRow,
  connectionRowState,
  connectionTreeItem,
  withoutStyleWhenBroken,
} from "@/components/map/panels/layer/ConnectionStateRow";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const access = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/connections", () => ({
  getLayerAccess: access,
  gatewayUrl: (path: string) => `https://geoapi.example.org${path}`,
}));
// A signed-in viewer: a 403 is asked once more after a minute.
vi.mock("@/lib/api/fetcher", () => ({ getAccessToken: () => Promise.resolve("token") }));

const CONNECTION: ConnectionSummary = {
  id: "00000000-0000-0000-0000-0000000000c1",
  name: "Aerial",
  kind: "wms",
  status: "ok",
  delivery: "server",
  allow_public: false,
  trashed: false,
};

describe("ConnectionStateRow", () => {
  it("one line per state", () => {
    const states = {
      source_missing: "layer_state_source_missing",
      needs_sign_in: "layer_state_needs_sign_in",
      no_longer_offered: "layer_state_no_longer_offered",
      not_public: "layer_state_not_public",
    } as const;
    for (const [state, label] of Object.entries(states)) {
      const { unmount } = render(
        <ConnectionStateRow name="Aerial 2024" state={state as keyof typeof states} />
      );
      expect(screen.getByText("Aerial 2024")).toBeInTheDocument();
      expect(screen.getByText(label)).toBeInTheDocument();
      expect(screen.queryByRole("button")).toBeNull();
      unmount();
    }
  });

  it("state row offers Open connection", async () => {
    const open = vi.fn();
    render(
      <ConnectionStateRow
        name="Aerial 2024"
        state="needs_sign_in"
        connectionId={CONNECTION.id}
        onOpenConnection={open}
      />
    );
    await userEvent.click(screen.getByRole("button", { name: "open_connection" }));
    expect(open).toHaveBeenCalledWith(CONNECTION.id);
  });

  it("the stored state wins, then the gateway's refusal; loading and ok show no row", () => {
    const ok = { state: "ok" as const, tiles: "t", legends: [] };
    const raster = (connection_state: ConnectionLayerState) => ({ type: "raster", connection_state });
    expect(connectionRowState(raster("needs_sign_in"), ok)).toBe("needs_sign_in");
    expect(connectionRowState(raster("ok"), { state: "not_public", legends: [] })).toBe("not_public");
    expect(connectionRowState(raster("ok"), { state: "loading", legends: [] })).toBeUndefined();
    expect(connectionRowState(raster("ok"), ok)).toBeUndefined();
    expect(connectionRowState({ type: "raster" })).toBeUndefined();
  });

  it("a WFS copy is GOAT's own data: no row, whatever its connection's state", () => {
    expect(connectionRowState({ type: "feature", connection_state: "source_missing" })).toBeUndefined();
  });
});

const treeLayer = (extra: object = {}) => ({
  id: 7,
  layer_id: "dataset-7",
  type: "raster",
  name: "Aerial 2024",
  connection: CONNECTION,
  connection_state: "ok" as ConnectionLayerState,
  style: null,
  ...extra,
});

describe("connectionTreeItem", () => {
  const refused = { state: "not_public" as const, legends: [] };
  const ok = { state: "ok" as const, tiles: "t", legends: [] };

  it("a layer that draws keeps its tree item", () => {
    const open = vi.fn();
    expect(connectionTreeItem(treeLayer(), ok, { isEditMode: true, onOpenConnection: open })).toBeUndefined();
    expect(
      connectionTreeItem(treeLayer(), undefined, { isEditMode: true, onOpenConnection: open })
    ).toBeUndefined();
    const copy = treeLayer({ type: "feature", connection_state: "source_missing" });
    expect(connectionTreeItem(copy, undefined, { isEditMode: true, onOpenConnection: open })).toBeUndefined();
  });

  it("a refused layer: its state in place of icon, legend and caption, not selectable", async () => {
    const open = vi.fn();
    const item = connectionTreeItem(treeLayer(), refused, { isEditMode: true, onOpenConnection: open });
    expect(item).toMatchObject({
      icon: undefined,
      legendContent: undefined,
      labelInfo: undefined,
      isSelectable: false,
    });
    render(<>{item?.contentOverride}</>);
    expect(screen.getByText("layer_state_not_public")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "open_connection" }));
    expect(open).toHaveBeenCalledWith(CONNECTION.id, "dataset-7");
  });

  it("Open connection only in edit mode and for a connection that is not trashed", () => {
    const open = vi.fn();
    const viewing = connectionTreeItem(treeLayer(), refused, { isEditMode: false, onOpenConnection: open });
    const { unmount } = render(<>{viewing?.contentOverride}</>);
    expect(screen.getByText("layer_state_not_public")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
    unmount();
    const trashed = treeLayer({
      connection: { ...CONNECTION, trashed: true },
      connection_state: "source_missing",
    });
    const item = connectionTreeItem(trashed, undefined, { isEditMode: true, onOpenConnection: open });
    render(<>{item?.contentOverride}</>);
    expect(screen.getByText("layer_state_source_missing")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("the row menu", () => {
  const options = [
    { id: MapLayerActions.ZOOM_TO },
    { id: MapLayerActions.STYLE },
    { id: MapLayerActions.RENAME },
  ];

  it("a layer its connection cannot draw offers no Style", () => {
    const refused = { state: "source_missing" as const, legends: [] };
    expect(withoutStyleWhenBroken(options, treeLayer(), refused).map((o) => o.id)).toEqual([
      MapLayerActions.ZOOM_TO,
      MapLayerActions.RENAME,
    ]);
    expect(
      withoutStyleWhenBroken(options, treeLayer({ connection_state: "needs_sign_in" }), undefined)
    ).toHaveLength(2);
  });

  it("a layer that draws keeps its menu", () => {
    expect(withoutStyleWhenBroken(options, treeLayer(), { state: "ok", tiles: "t", legends: [] })).toBe(
      options
    );
    expect(withoutStyleWhenBroken(options, undefined, undefined)).toBe(options);
  });
});

/** A layer row as the layer tree builds it: the access of the map's layers, the tree item from it. */
const TreeRow = ({ state }: { state: ConnectionLayerState }) => {
  const layer = treeLayer({ connection_state: state });
  const gateway = useGatewayAccess([gatewayLayerOf(layer)])["7"];
  const item = connectionTreeItem(layer, gateway, { isEditMode: false, onOpenConnection: () => undefined });
  return item ? <>{item.contentOverride}</> : <span>legend</span>;
};

describe("layer tree rows", () => {
  beforeEach(() => {
    access.mockReset();
    resetGatewayAccess();
  });

  it("a 404 no_longer_offered from the access route shows that state in the layer tree", async () => {
    access.mockRejectedValue(new ApiError(404, "no_longer_offered"));
    render(<TreeRow state="ok" />);
    expect(screen.getByText("legend")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("layer_state_no_longer_offered")).toBeInTheDocument());
    expect(access).toHaveBeenCalledWith("dataset-7", { style: undefined });
  });

  it("a revoked share shows Not shared for public use", async () => {
    access.mockRejectedValue(new ApiError(403, "not_shared_for_public_use"));
    render(<TreeRow state="ok" />);
    await waitFor(() => expect(screen.getByText("layer_state_not_public")).toBeInTheDocument());
  });

  it.each([
    [404, "Layer not found", "layer_state_source_missing", 2],
    // A signed-in viewer: one more ask after a minute, then no more.
    [403, "not_shared_for_public_use", "layer_state_not_public", 3],
  ] as const)(
    "a refusal on refresh (%i) turns the drawn row into its state",
    async (status, detail, label, calls) => {
      vi.useFakeTimers();
      try {
        access
          .mockResolvedValueOnce({ tiles: "/t/{z}/{x}/{y}?sig=1", legends: [], expires_at: 1 })
          .mockRejectedValue(new ApiError(status, detail));
        render(<TreeRow state="ok" />);
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });
        expect(screen.getByText("legend")).toBeInTheDocument();
        await act(async () => {
          await vi.advanceTimersByTimeAsync(720_000);
        });
        expect(screen.getByText(label)).toBeInTheDocument();
        await act(async () => {
          await vi.advanceTimersByTimeAsync(7_200_000);
        });
        expect(screen.getByText(label)).toBeInTheDocument();
        expect(access).toHaveBeenCalledTimes(calls);
      } finally {
        vi.useRealTimers();
      }
    }
  );

  it("a layer the read already marks missing asks the gateway nothing", () => {
    render(<TreeRow state="source_missing" />);
    expect(screen.getByText("layer_state_source_missing")).toBeInTheDocument();
    expect(access).not.toHaveBeenCalled();
  });
});
