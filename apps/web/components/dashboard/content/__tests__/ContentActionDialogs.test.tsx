import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ContentItem } from "@/lib/validations/content";

import { ContentActions } from "@/types/common";

import ContentActionDialogs from "@/components/dashboard/content/ContentActionDialogs";

const { updateConnectionMock, refreshConnectionsMock, refreshContentFeedMock, toastErrorMock } = vi.hoisted(
  () => ({
    updateConnectionMock: vi.fn(),
    refreshConnectionsMock: vi.fn(),
    refreshContentFeedMock: vi.fn(),
    toastErrorMock: vi.fn(),
  })
);

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("react-toastify", () => ({ toast: { success: vi.fn(), error: toastErrorMock, info: vi.fn() } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/lib/api/connections", () => ({
  updateConnection: updateConnectionMock,
  refreshConnections: refreshConnectionsMock,
}));
vi.mock("@/lib/api/content", () => ({ refreshContentFeed: refreshContentFeedMock }));
vi.mock("@/lib/api/bundles", () => ({ useBundle: () => ({ bundle: undefined }) }));
vi.mock("@/lib/api/layers", () => ({ useDataset: () => ({ dataset: undefined }) }));
vi.mock("@/lib/api/processes", () => ({ executeProcessAsync: vi.fn() }));
vi.mock("@/lib/api/projects", () => ({ copyProject: vi.fn(), useProject: () => ({ project: undefined }) }));
vi.mock("@/hooks/store/ContextHooks", () => ({
  useAppDispatch: () => vi.fn(),
  useAppSelector: () => [],
}));
vi.mock("@/components/modals/ContentDialogWrapper", () => ({ default: () => null }));
vi.mock("@/components/modals/Metadata", () => ({ default: () => null }));
vi.mock("@/components/modals/Folder", () => ({ default: () => <div data-testid="folder-modal" /> }));

const connection: ContentItem = {
  type: "connection",
  id: "c-1",
  name: "Basemap",
  space_id: "space-1",
  folder_id: null,
  updated_at: "2026-01-01T00:00:00Z",
  created_at: "2026-01-01T00:00:00Z",
  my_role: "owner",
  shared_with: null,
  is_shortcut: false,
  is_public: false,
  restricted: false,
  restricted_inherited: false,
  connection_kind: "wms",
  connection_status: "ok",
};

describe("ContentActionDialogs rename", () => {
  beforeEach(() => {
    updateConnectionMock.mockReset().mockResolvedValue({});
    refreshConnectionsMock.mockReset().mockResolvedValue(undefined);
    refreshContentFeedMock.mockReset();
    toastErrorMock.mockReset();
  });

  it("renames a connection through its own route, trimmed, and refreshes both lists", async () => {
    const onClose = vi.fn();
    render(<ContentActionDialogs action={ContentActions.RENAME} item={connection} onClose={onClose} />);

    expect(screen.queryByTestId("folder-modal")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "name" }), { target: { value: "  City basemap " } });
    fireEvent.click(screen.getByRole("button", { name: "rename" }));

    await waitFor(() => expect(updateConnectionMock).toHaveBeenCalledWith("c-1", { name: "City basemap" }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(refreshConnectionsMock).toHaveBeenCalled();
    expect(refreshContentFeedMock).toHaveBeenCalled();
  });

  it("closes without a request when the name is unchanged", () => {
    const onClose = vi.fn();
    render(<ContentActionDialogs action={ContentActions.RENAME} item={connection} onClose={onClose} />);

    fireEvent.click(screen.getByRole("button", { name: "rename" }));

    expect(onClose).toHaveBeenCalled();
    expect(updateConnectionMock).not.toHaveBeenCalled();
  });

  it("keeps the dialog open and says why when the rename is refused", async () => {
    updateConnectionMock.mockRejectedValue({ detail: "A name is required" });
    const onClose = vi.fn();
    render(<ContentActionDialogs action={ContentActions.RENAME} item={connection} onClose={onClose} />);

    fireEvent.change(screen.getByRole("textbox", { name: "name" }), { target: { value: "Other" } });
    fireEvent.click(screen.getByRole("button", { name: "rename" }));

    await waitFor(() => expect(toastErrorMock).toHaveBeenCalledWith("A name is required"));
    expect(onClose).not.toHaveBeenCalled();
  });

  it("still renames a folder in the folder dialog", () => {
    render(
      <ContentActionDialogs
        action={ContentActions.RENAME}
        item={{ ...connection, type: "folder", id: "f-1" }}
        onClose={vi.fn()}
      />
    );

    expect(screen.getByTestId("folder-modal")).toBeInTheDocument();
  });
});
