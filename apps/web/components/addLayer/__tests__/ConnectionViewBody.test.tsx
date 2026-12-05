import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { Connection } from "@/lib/validations/connection";
import { serviceDescriptionSchema } from "@/lib/validations/connection";

import type { ConnectionView, ConnectionViewState } from "@/hooks/addLayer/useConnectionView";

import ConnectionViewBody from "@/components/addLayer/ConnectionViewBody";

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
// The map and the folder picker are their own components' business.
/** The key the preview's source is kept under, as the body hands it over. */
vi.mock("@/components/addLayer/ConnectPreview", () => ({
  default: ({ sourceKey }: { sourceKey?: string }) => (
    <div data-testid="preview" data-source-key={sourceKey} />
  ),
}));
vi.mock("@/components/addLayer/UploadDestinationPill", () => ({
  default: () => <div data-testid="folder" />,
}));

const connection = (overrides: Partial<Connection> = {}): Connection => ({
  id: "00000000-0000-4000-8000-0000000000c1",
  name: "Musterstadt",
  kind: "wms",
  url: "https://geo.example.org/wms",
  config: {},
  delivery: "browser",
  auth_kind: "none",
  allow_public: false,
  restricted: false,
  status: "ok",
  described_at: "2026-11-05T10:00:00Z",
  shared_with: { users: [], teams: [], organizations: [] },
  pinned: false,
  host: "geo.example.org",
  my_role: "owner",
  ...overrides,
});

const DESCRIPTION = serviceDescriptionSchema.parse({
  kind: "wms",
  address: "https://geo.example.org/wms",
  title: "Geoportal Musterstadt",
  multiple: true,
  mode: "live",
  direct: false,
  layers: [{ name: "a", title: "Aerial photo" }],
});

const controller = (
  view: Partial<ConnectionViewState> = {},
  conn: Connection | undefined = connection()
): ConnectionView => ({
  action: { label: "connection_add_layers", disabled: true, run: vi.fn() },
  isBusy: false,
  reset: vi.fn(),
  view: {
    connection: conn,
    unavailable: false,
    description: DESCRIPTION,
    status: "ready",
    reading: false,
    footerKey: "connection_footer_browser",
    usage: { layer_count: 3, project_count: 2 },
    describedAt: "2026-11-05T10:00:00Z",
    refreshing: false,
    refreshLayers: vi.fn(),
    selected: [],
    toggleLayer: vi.fn(),
    focusedId: null,
    name: "",
    setName: vi.fn(),
    setSelectedFolder: vi.fn(),
    rename: vi.fn().mockResolvedValue(undefined),
    togglePinned: vi.fn().mockResolvedValue(undefined),
    ...view,
  },
});

describe("ConnectionViewBody", () => {
  it("notes that a server connection without a sign-in is shown through GOAT", () => {
    const { rerender } = render(
      <ConnectionViewBody
        controller={controller({ footerKey: "connection_footer_server" }, connection({ delivery: "server" }))}
      />
    );
    expect(screen.getByText("connection_via_gateway")).toBeInTheDocument();
    expect(screen.getByText("connection_footer_server")).toBeInTheDocument();

    // With a sign-in, GOAT draws it for the sign-in's sake, not for want of browser access.
    rerender(
      <ConnectionViewBody
        controller={controller(
          { footerKey: "connection_footer_server" },
          connection({ delivery: "server", auth_kind: "basic" })
        )}
      />
    );
    expect(screen.queryByText("connection_via_gateway")).not.toBeInTheDocument();

    rerender(<ConnectionViewBody controller={controller()} />);
    expect(screen.queryByText("connection_via_gateway")).not.toBeInTheDocument();
  });

  it("shows a failing connection's banner with the projects it affects and Edit address for editors", async () => {
    const onEdit = vi.fn();
    const failing = connection({
      status: "failed",
      status_detail: "The server answers 503",
      failing_since: new Date(Date.now() - 3 * 86_400_000).toISOString(),
    });
    const { rerender } = render(<ConnectionViewBody controller={controller({}, failing)} onEdit={onEdit} />);

    const banner = screen.getByRole("alert");
    expect(banner.textContent).toContain("connection_failing:count=3,days=3");
    expect(banner.textContent).toContain("detail=The server answers 503");
    expect(banner.textContent).toContain("projects=2");
    await userEvent.click(screen.getByRole("button", { name: "connection_edit_address" }));
    expect(onEdit).toHaveBeenCalledTimes(1);

    // A viewer is told, but cannot change the address.
    rerender(
      <ConnectionViewBody controller={controller({}, { ...failing, my_role: "viewer" })} onEdit={onEdit} />
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "connection_edit_address" })).not.toBeInTheDocument();
  });

  it("spins only while the service is read, not while a stored list arrives", () => {
    const { rerender } = render(
      <ConnectionViewBody
        controller={controller({ status: "loading", description: undefined, reading: false })}
      />
    );
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Musterstadt" })).toBeInTheDocument();
    expect(screen.getByText("connection_footer_browser")).toBeInTheDocument();

    rerender(
      <ConnectionViewBody
        controller={controller({ status: "loading", description: undefined, reading: true })}
      />
    );
    expect(screen.getByRole("progressbar")).toBeInTheDocument();
    expect(screen.getByText("connect_service_reading")).toBeInTheDocument();
  });

  it("names and files the layer, except when opened read only", () => {
    const { rerender } = render(<ConnectionViewBody controller={controller()} />);
    expect(screen.getByLabelText("layer_name")).toBeInTheDocument();
    expect(screen.getByTestId("folder")).toBeInTheDocument();

    rerender(<ConnectionViewBody controller={controller()} readOnly />);
    expect(screen.queryByLabelText("layer_name")).not.toBeInTheDocument();
    expect(screen.queryByTestId("folder")).not.toBeInTheDocument();
    expect(screen.getByText("connection_footer_browser")).toBeInTheDocument();
  });

  it("renames once on Enter, and Escape keeps the name without closing the dialog", async () => {
    const view = controller();
    const onDialogKey = vi.fn();
    render(
      <div onKeyDown={onDialogKey}>
        <ConnectionViewBody controller={view} />
      </div>
    );

    fireEvent.doubleClick(screen.getByRole("heading", { name: "Musterstadt" }));
    const field = screen.getByRole("textbox", { name: "rename" });
    await userEvent.clear(field);
    await userEvent.type(field, "Stadtplan{Enter}");
    expect(view.view.rename).toHaveBeenCalledTimes(1);
    expect(view.view.rename).toHaveBeenCalledWith("Stadtplan");
    expect(screen.queryByRole("textbox", { name: "rename" })).not.toBeInTheDocument();

    fireEvent.doubleClick(screen.getByRole("heading", { name: "Musterstadt" }));
    onDialogKey.mockClear();
    fireEvent.keyDown(screen.getByRole("textbox", { name: "rename" }), { key: "Escape" });
    expect(onDialogKey).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox", { name: "rename" })).not.toBeInTheDocument();
    expect(view.view.rename).toHaveBeenCalledTimes(1);
  });

  it("offers a viewer only Refresh layer list in the menu, and no rename", async () => {
    const view = controller({}, connection({ my_role: "viewer" }));
    render(<ConnectionViewBody controller={view} onEdit={vi.fn()} onDelete={vi.fn()} />);

    await userEvent.click(screen.getByRole("button", { name: "more" }));
    expect(screen.getByText("connection_refresh_layers")).toBeInTheDocument();
    expect(screen.queryByText("rename")).not.toBeInTheDocument();
    expect(screen.queryByText("connection_edit")).not.toBeInTheDocument();
    expect(screen.queryByText("delete")).not.toBeInTheDocument();
    await userEvent.click(screen.getByText("connection_refresh_layers"));
    expect(view.view.refreshLayers).toHaveBeenCalledTimes(1);

    fireEvent.doubleClick(screen.getByRole("heading", { name: "Musterstadt" }));
    expect(screen.queryByRole("textbox", { name: "rename" })).not.toBeInTheDocument();
  });

  it("offers Share to an editor and never to a viewer, whatever the host hands", async () => {
    const onShare = vi.fn();
    const { unmount } = render(
      <ConnectionViewBody controller={controller({}, connection({ my_role: "editor" }))} onShare={onShare} />
    );
    await userEvent.click(screen.getByRole("button", { name: "share" }));
    expect(onShare).toHaveBeenCalledTimes(1);
    unmount();

    render(
      <ConnectionViewBody controller={controller({}, connection({ my_role: "viewer" }))} onShare={onShare} />
    );
    expect(screen.queryByRole("button", { name: "share" })).not.toBeInTheDocument();
  });

  it("says why when the connection cannot be read", () => {
    render(<ConnectionViewBody controller={controller({ unavailable: true, connection: undefined })} />);
    expect(screen.getByRole("alert").textContent).toBe("connection_unavailable");
  });

  it("keeps the preview's source by the picked layers", () => {
    render(<ConnectionViewBody controller={controller({ selected: ["a", "b"] })} />);
    expect(screen.getByTestId("preview").getAttribute("data-source-key")).toBe("a\nb");
  });

  it("shows the meta line with the time the list was checked", () => {
    render(<ConnectionViewBody controller={controller()} />);
    expect(screen.getByText(/^connection_meta:type=WMS,host=geo\.example\.org,time=/)).toBeInTheDocument();
  });
});
