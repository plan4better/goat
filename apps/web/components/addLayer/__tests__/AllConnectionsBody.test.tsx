import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Connection } from "@/lib/validations/connection";

import AllConnectionsBody from "@/components/addLayer/AllConnectionsBody";

/** Keys as text, with their values after a colon, so what goes into a sentence is checked too. */
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) => {
      const shown = Object.entries(values ?? {})
        .filter(([name]) => name !== "interpolation")
        .map(([name, value]) => `${name}=${String(value)}`);
      return shown.length ? `${key}:${shown.join(",")}` : key;
    },
    i18n: { language: "en" },
  }),
}));
vi.mock("react-toastify", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock("@/hooks/dashboard/home/useDebouncedValue", () => ({ useDebouncedValue: <T,>(value: T) => value }));
/** The user's personal space; a connection elsewhere names its owner under its host. */
const PERSONAL = "00000000-0000-4000-8000-0000000000a1";
vi.mock("@/lib/api/content", () => ({
  refreshContentFeed: vi.fn(),
  useSpaces: () => ({ spaces: [{ id: PERSONAL, kind: "personal", name: "u1", default_role: "editor" }] }),
}));

/** The list route's answer, every list request's params, and the calls the table makes. */
const api = vi.hoisted(() => ({
  items: [] as unknown[],
  failing: 0,
  asked: [] as unknown[],
  update: vi.fn(),
  remove: vi.fn(),
  pin: vi.fn(),
  refresh: vi.fn(),
}));
vi.mock("@/lib/api/connections", () => ({
  useConnections: (params?: unknown) => {
    api.asked.push(params);
    return {
      connections: api.items,
      failing: api.failing,
      isLoading: false,
      isError: undefined,
      mutate: vi.fn(),
    };
  },
  useConnectionUsage: () => ({ usage: { layer_count: 3, project_count: 2 }, isLoading: false }),
  updateConnection: api.update,
  deleteConnection: api.remove,
  setConnectionPinned: api.pin,
  refreshConnections: api.refresh,
}));

const connection = (id: string, name: string, overrides: Partial<Connection> = {}): Connection => ({
  id,
  name,
  kind: "wms",
  url: `https://${name.toLowerCase()}.example.org/wms`,
  config: {},
  delivery: "browser",
  auth_kind: "none",
  allow_public: false,
  restricted: false,
  status: "ok",
  described_at: null,
  shared_with: { users: [], teams: [], organizations: [] },
  pinned: false,
  host: `${name.toLowerCase()}.example.org`,
  my_role: "owner",
  ...overrides,
});

const ZONING = connection("00000000-0000-4000-8000-0000000000c1", "Zoning", {
  last_used_at: new Date(Date.now() - 2 * 86_400_000).toISOString(),
  shared_with: {
    users: [],
    teams: [{ id: "00000000-0000-4000-8000-000000000002", role: "connection-viewer", name: "Planning" }],
    organizations: [],
  },
});
const RIVERS = connection("00000000-0000-4000-8000-0000000000c2", "Rivers", {
  kind: "wmts",
  status: "needs_sign_in",
  my_role: "connection-editor",
});
const PARCELS = connection("00000000-0000-4000-8000-0000000000c3", "Parcels", {
  kind: "wfs",
  status: "failed",
  my_role: "connection-viewer",
});

const lastAsked = () => api.asked[api.asked.length - 1];

const row = (name: string) => screen.getByRole("button", { name }).closest("tr") as HTMLElement;

const openMenu = async (name: string) => {
  await userEvent.click(within(row(name)).getByRole("button", { name: "more" }));
};

const show = (props: Partial<Parameters<typeof AllConnectionsBody>[0]> = {}) => {
  const handlers = { onOpen: vi.fn(), onEdit: vi.fn(), ...props };
  const { unmount } = render(<AllConnectionsBody {...handlers} />);
  return { ...handlers, unmount };
};

beforeEach(() => {
  api.items = [ZONING, RIVERS, PARCELS];
  api.failing = 0;
  api.asked = [];
  api.update.mockReset().mockResolvedValue(ZONING);
  api.remove.mockReset().mockResolvedValue(undefined);
  api.pin.mockReset().mockResolvedValue(undefined);
  api.refresh.mockReset().mockResolvedValue(undefined);
});

describe("AllConnectionsBody", () => {
  it("lists each connection with its host, type, audience, status and last use", () => {
    show();

    const zoning = within(row("Zoning"));
    expect(zoning.getByText("zoning.example.org")).toBeInTheDocument();
    expect(zoning.getByText("WMS")).toBeInTheDocument();
    expect(zoning.getByText("Planning")).toBeInTheDocument();
    expect(zoning.getByText("connection_status_ok")).toBeInTheDocument();
    expect(zoning.getByText(/2 days ago/)).toBeInTheDocument();

    expect(within(row("Rivers")).getByText("connection_status_needs_sign_in")).toBeInTheDocument();
    expect(within(row("Rivers")).getByText("never")).toBeInTheDocument();
    expect(within(row("Parcels")).getByText("WFS")).toBeInTheDocument();
    expect(within(row("Parcels")).getByText("connection_status_failed")).toBeInTheDocument();
  });

  it("names the owner of a connection that is not the user's own under its host", () => {
    api.items = [
      { ...ZONING, space_id: PERSONAL, space_kind: "personal", space_name: "Ana Roth" },
      {
        ...RIVERS,
        space_id: "00000000-0000-4000-8000-0000000000a9",
        space_kind: "personal",
        space_name: "Lena Schmidt",
      },
      {
        ...PARCELS,
        space_id: "00000000-0000-4000-8000-0000000000a2",
        space_kind: "team",
        space_name: "Planning",
      },
    ];
    show();

    // The user's own says nothing more.
    expect(within(row("Zoning")).getByText("zoning.example.org")).toBeInTheDocument();
    expect(within(row("Zoning")).queryByText(/owned_by/)).not.toBeInTheDocument();
    expect(
      within(row("Rivers")).getByText("rivers.example.org · owned_by:name=Lena Schmidt")
    ).toBeInTheDocument();
    expect(
      within(row("Parcels")).getByText("parcels.example.org · owned_by:name=Planning")
    ).toBeInTheDocument();
  });

  it("filters mine and shared", async () => {
    show();
    // All, without a search, asks what the rail asks: one request for both.
    expect(lastAsked()).toEqual({});

    await userEvent.click(screen.getByRole("button", { name: "filter" }));
    await userEvent.click(screen.getByRole("radio", { name: "connection_filter_mine" }));
    expect(lastAsked()).toEqual({ scope: "mine" });

    await userEvent.click(screen.getByRole("radio", { name: "connection_filter_shared" }));
    expect(lastAsked()).toEqual({ scope: "shared" });

    await userEvent.type(screen.getByPlaceholderText("connection_search"), "wms");
    expect(lastAsked()).toEqual({ scope: "shared", search: "wms" });

    await userEvent.click(screen.getByRole("button", { name: "filter" }));
    await userEvent.click(screen.getByRole("radio", { name: "connection_filter_all" }));
    expect(lastAsked()).toEqual({ search: "wms" });
  });

  it("narrows the list by type and status, without asking the route again", async () => {
    show();
    const asked = api.asked.length;
    const names = () =>
      screen
        .getAllByRole("row")
        .slice(1)
        .map((tr) => within(tr).getAllByRole("button")[0].textContent);

    await userEvent.click(screen.getByRole("button", { name: "filter" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "WMS" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "WFS" }));
    expect(names()).toEqual(["Parcels", "Zoning"]);

    await userEvent.click(screen.getByRole("checkbox", { name: "connection_status_failed" }));
    expect(names()).toEqual(["Parcels"]);
    expect(lastAsked()).toEqual({});
    expect(api.asked.slice(asked).every((params) => JSON.stringify(params) === "{}")).toBe(true);

    // Each filter is a removable chip under the search.
    await userEvent.click(within(screen.getByTestId("filter-chip-status:failed")).getByTitle("clear_filter"));
    expect(names()).toEqual(["Parcels", "Zoning"]);
  });

  it("sorts by name, last use and type", async () => {
    api.items = [RIVERS, PARCELS, ZONING];
    show();
    const names = () =>
      screen
        .getAllByRole("row")
        .slice(1)
        .map((tr) => within(tr).getAllByRole("button")[0].textContent);
    expect(names()).toEqual(["Parcels", "Rivers", "Zoning"]);

    await userEvent.click(screen.getByRole("button", { name: "name" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "connection_col_last_used" }));
    // Zoning was used; the others never, and keep their names' order.
    expect(names()).toEqual(["Zoning", "Parcels", "Rivers"]);

    await userEvent.click(screen.getByRole("button", { name: "connection_col_last_used" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "connection_col_type" }));
    expect(names()).toEqual(["Parcels", "Zoning", "Rivers"]);
  });

  it("summarises failing connections", () => {
    api.failing = 2;
    show();

    expect(screen.getByText("connection_failing_summary:count=2")).toBeInTheDocument();
  });

  it("says nothing of failing connections when every one works", () => {
    show();

    expect(screen.queryByText(/connection_failing_summary/)).not.toBeInTheDocument();
  });

  it("opens a connection from its name and the edit form from its menu", async () => {
    const { onOpen, onEdit } = show();

    await userEvent.click(screen.getByRole("button", { name: "Zoning" }));
    expect(onOpen).toHaveBeenCalledWith(ZONING.id);

    await openMenu("Rivers");
    await userEvent.click(screen.getByText("connection_edit"));
    expect(onEdit).toHaveBeenCalledWith(RIVERS.id);
  });

  it("offers each row's actions by role", async () => {
    const onShare = vi.fn();
    const { unmount } = show({ onShare });

    await openMenu("Zoning");
    for (const item of ["rename", "share", "connection_edit", "delete"])
      expect(screen.getByText(item)).toBeInTheDocument();
    // A viewer has no actions at all.
    expect(within(row("Parcels")).queryByRole("button", { name: "more" })).not.toBeInTheDocument();
    unmount();

    // An editor may change it and share it, but only the owner deletes it.
    show({ onShare });
    await openMenu("Rivers");
    for (const item of ["rename", "share", "connection_edit"])
      expect(screen.getByText(item)).toBeInTheDocument();
    expect(screen.queryByText("delete")).not.toBeInTheDocument();
  });

  it("offers Share only when the host hands a handler", async () => {
    show();

    await openMenu("Zoning");

    expect(screen.getByText("rename")).toBeInTheDocument();
    expect(screen.queryByText("share")).not.toBeInTheDocument();
  });

  it("offers Share only for a connection the host can share, and hands it that connection", async () => {
    const onShare = vi.fn();
    show({ onShare, canShare: (item) => item.id === ZONING.id });

    await openMenu("Rivers");
    expect(screen.getByText("rename")).toBeInTheDocument();
    expect(screen.queryByText("share")).not.toBeInTheDocument();
    await userEvent.keyboard("{Escape}");

    await openMenu("Zoning");
    await userEvent.click(screen.getByText("share"));
    expect(onShare).toHaveBeenCalledWith(ZONING);
  });

  it("renames a connection in its row", async () => {
    show();

    await openMenu("Zoning");
    await userEvent.click(screen.getByText("rename"));
    const field = screen.getByRole("textbox", { name: "rename" });
    await userEvent.clear(field);
    await userEvent.type(field, "Zoning plan{Enter}");

    expect(api.update).toHaveBeenCalledTimes(1);
    expect(api.update).toHaveBeenCalledWith(ZONING.id, { name: "Zoning plan" });
  });

  it("pins a connection", async () => {
    show();

    await userEvent.click(within(row("Zoning")).getByRole("button", { name: "connection_pin" }));

    expect(api.pin).toHaveBeenCalledWith(ZONING.id, true);
  });

  it("deletes a connection after saying what uses it and who loses it", async () => {
    show();

    await openMenu("Zoning");
    await userEvent.click(screen.getByText("delete"));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("connection_delete_title:name=Zoning")).toBeInTheDocument();
    expect(within(dialog).getByText("connection_delete_body:layers=3,projects=2")).toBeInTheDocument();
    expect(within(dialog).getByText("connection_delete_audience:audience=Planning")).toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole("button", { name: "connection_delete_confirm" }));

    expect(api.remove).toHaveBeenCalledWith(ZONING.id);
    expect(api.refresh).toHaveBeenCalled();
  });
});
