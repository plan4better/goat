import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import type { Space, TrashItem } from "@/lib/validations/content";

const {
  useTrashMock,
  restoreContentMock,
  refreshContentFeedMock,
  refreshConnectionsMock,
  mutateMock,
  toastSuccessMock,
  toastErrorMock,
} = vi.hoisted(() => ({
  useTrashMock: vi.fn(),
  restoreContentMock: vi.fn(),
  refreshContentFeedMock: vi.fn(),
  refreshConnectionsMock: vi.fn(),
  mutateMock: vi.fn(),
  toastSuccessMock: vi.fn(),
  toastErrorMock: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, vars?: Record<string, unknown>) => (vars ? `${key}:${JSON.stringify(vars)}` : key),
    i18n: { language: "en" },
  }),
}));
vi.mock("react-toastify", () => ({ toast: { success: toastSuccessMock, error: toastErrorMock } }));
vi.mock("swr", () => ({ mutate: vi.fn() }));
vi.mock("@/lib/api/content", () => ({
  useTrash: useTrashMock,
  restoreContent: restoreContentMock,
  refreshContentFeed: refreshContentFeedMock,
}));
vi.mock("@/lib/api/connections", () => ({ refreshConnections: refreshConnectionsMock }));
// Each row's icon by name, so a test can tell which glyph a row draws.
vi.mock("@p4b/ui/components/Icon", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@p4b/ui/components/Icon")>()),
  Icon: ({ iconName }: { iconName: string }) => <span data-testid="row-icon" data-icon={iconName} />,
}));

import TrashDialog from "@/components/modals/content/TrashDialog";

const space: Space = {
  id: "space-1",
  kind: "personal",
  name: "My Content",
  default_role: "viewer",
  my_role: "owner",
  team_id: null,
  organization_id: null,
};

const items: TrashItem[] = [
  {
    type: "layer",
    id: "layer-1",
    name: "Layer One",
    deleted_at: "2026-08-01T00:00:00Z",
    purge_after: "2026-08-31T00:00:00Z",
  },
  {
    type: "project",
    id: "project-1",
    name: "Project One",
    deleted_at: "2026-08-05T00:00:00Z",
    purge_after: "2026-09-04T00:00:00Z",
  },
];

const connectionItem: TrashItem = {
  type: "connection",
  id: "conn-1",
  name: "City WMS",
  deleted_at: "2026-08-06T00:00:00Z",
  purge_after: "2026-09-05T00:00:00Z",
};

const noop = () => {};

describe("TrashDialog", () => {
  beforeEach(() => {
    useTrashMock.mockReset();
    restoreContentMock.mockReset();
    refreshContentFeedMock.mockReset();
    refreshConnectionsMock.mockReset();
    mutateMock.mockReset();
    toastSuccessMock.mockReset();
    toastErrorMock.mockReset();
  });

  it("lists both trashed items with a restore button each", () => {
    useTrashMock.mockReturnValue({ items, isLoading: false, mutate: mutateMock });

    render(<TrashDialog space={space} onClose={noop} />);

    expect(screen.getByText("Layer One")).toBeInTheDocument();
    expect(screen.getByText("Project One")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "restore" })).toHaveLength(2);
  });

  it("restores a single item and refreshes the trash list and feed", async () => {
    useTrashMock.mockReturnValue({ items, isLoading: false, mutate: mutateMock });
    restoreContentMock.mockResolvedValue(undefined);

    render(<TrashDialog space={space} onClose={noop} />);

    const restoreButtons = screen.getAllByRole("button", { name: "restore" });
    fireEvent.click(restoreButtons[0]);

    await waitFor(() =>
      expect(restoreContentMock).toHaveBeenCalledWith([{ type: "layer", id: "layer-1" }])
    );
    expect(mutateMock).toHaveBeenCalled();
    expect(refreshContentFeedMock).toHaveBeenCalled();
    expect(toastSuccessMock).toHaveBeenCalledWith("restore_success");
  });

  it("selects all via the header checkbox and restores the whole selection", async () => {
    useTrashMock.mockReturnValue({ items, isLoading: false, mutate: mutateMock });
    restoreContentMock.mockResolvedValue(undefined);

    render(<TrashDialog space={space} onClose={noop} />);

    fireEvent.click(screen.getByRole("checkbox", { name: "select_all" }));

    expect(screen.getByRole("button", { name: 'restore_selected:{"count":2}' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: 'restore_selected:{"count":2}' }));

    await waitFor(() =>
      expect(restoreContentMock).toHaveBeenCalledWith([
        { type: "layer", id: "layer-1" },
        { type: "project", id: "project-1" },
      ])
    );
  });

  it("shows the empty state when there is nothing in the trash", () => {
    useTrashMock.mockReturnValue({ items: [], isLoading: false, mutate: mutateMock });

    render(<TrashDialog space={space} onClose={noop} />);

    expect(screen.getByText("trash_empty")).toBeInTheDocument();
  });

  it("shows an error toast and keeps the dialog open when restore fails", async () => {
    useTrashMock.mockReturnValue({ items, isLoading: false, mutate: mutateMock });
    restoreContentMock.mockRejectedValue(new Error("boom"));
    const onClose = vi.fn();

    render(<TrashDialog space={space} onClose={onClose} />);

    fireEvent.click(screen.getAllByRole("button", { name: "restore" })[0]);

    await waitFor(() => expect(toastErrorMock).toHaveBeenCalledWith("restore_failed"));
    expect(onClose).not.toHaveBeenCalled();
  });

  it("lists a trashed connection by its name with the connection icon", () => {
    useTrashMock.mockReturnValue({ items: [...items, connectionItem], isLoading: false, mutate: mutateMock });

    render(<TrashDialog space={space} onClose={noop} />);

    expect(screen.getByText("City WMS")).toBeInTheDocument();
    const row = screen
      .getByRole("checkbox", { name: "City WMS" })
      .closest("div.MuiStack-root") as HTMLElement;
    // Read off the DOM: the repo's ESLint setup takes `toHaveAttribute` for Playwright's.
    expect(within(row).getByTestId("row-icon").getAttribute("data-icon")).toBe(ICON_NAME.LINK);
    expect(within(row).getByRole("button", { name: "restore" })).toBeInTheDocument();
  });

  it("refreshes the connection lists after restoring a connection, and only then", async () => {
    useTrashMock.mockReturnValue({ items: [...items, connectionItem], isLoading: false, mutate: mutateMock });
    restoreContentMock.mockResolvedValue(undefined);

    render(<TrashDialog space={space} onClose={noop} />);

    fireEvent.click(screen.getAllByRole("button", { name: "restore" })[0]);
    await waitFor(() => expect(toastSuccessMock).toHaveBeenCalledTimes(1));
    expect(refreshConnectionsMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getAllByRole("button", { name: "restore" })[2]);
    await waitFor(() =>
      expect(restoreContentMock).toHaveBeenLastCalledWith([{ type: "connection", id: "conn-1" }])
    );
    await waitFor(() => expect(refreshConnectionsMock).toHaveBeenCalled());
  });

  it("refreshes the connection lists after restoring a folder, which brings back the connections inside it", async () => {
    const folderItem: TrashItem = {
      type: "folder",
      id: "folder-1",
      name: "Field surveys",
      deleted_at: "2026-08-07T00:00:00Z",
      purge_after: "2026-09-06T00:00:00Z",
    };
    useTrashMock.mockReturnValue({ items: [folderItem], isLoading: false, mutate: mutateMock });
    restoreContentMock.mockResolvedValue(undefined);

    render(<TrashDialog space={space} onClose={noop} />);
    fireEvent.click(screen.getByRole("button", { name: "restore" }));

    await waitFor(() =>
      expect(restoreContentMock).toHaveBeenCalledWith([{ type: "folder", id: "folder-1" }])
    );
    await waitFor(() => expect(refreshConnectionsMock).toHaveBeenCalled());
  });
});
