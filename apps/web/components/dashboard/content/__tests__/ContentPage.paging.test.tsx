import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ContentItem } from "@/lib/validations/content";

import ContentPage from "@/components/dashboard/content/ContentPage";

// The feed's "Load more" used to grow the request `size` (50 × pages), which
// the content endpoint caps at 100 — so the third click asked for 150, 422'd,
// and every further click re-fired the same failing request, leaving the rest
// of a space with more than 100 rows unreachable. It now advances `page` at a
// fixed size and accumulates the pages here. Everything the page pulls in
// besides the feed is stubbed, as in the job-status test beside this one.

const {
  useContentMock,
  refreshContentFeedMock,
  useConnectionMock,
  dragState,
  setDropTargetMock,
  moveContentItemsMock,
  toastInfoMock,
} = vi.hoisted(() => ({
  useContentMock: vi.fn(),
  refreshContentFeedMock: vi.fn(),
  useConnectionMock: vi.fn((_id?: string) => ({ connection: undefined }) as Record<string, unknown>),
  /** The ids a test's drag holds; none by default. */
  dragState: { dragIds: [] as string[] },
  setDropTargetMock: vi.fn(),
  moveContentItemsMock: vi.fn(),
  toastInfoMock: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
  Trans: () => null,
}));
vi.mock("react-toastify", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: toastInfoMock } }));

vi.mock("@/lib/api/assets", () => ({ useDocuments: () => ({ documents: [] }) }));
vi.mock("@/lib/api/content", () => ({
  refreshContentFeed: refreshContentFeedMock,
  useContent: (params: unknown) => useContentMock(params),
  useSharedWithSpace: () => ({ page: undefined }),
  useSpaces: () => ({
    spaces: [
      {
        id: "space-1",
        kind: "personal",
        name: "My Content",
        default_role: "owner",
        my_role: "owner",
        team_id: null,
        organization_id: null,
      },
    ],
    isLoading: false,
  }),
}));
vi.mock("@/lib/api/folders", () => ({ useFolders: () => ({ folders: [] }) }));
vi.mock("@/lib/api/templates", () => ({ useTemplate: () => ({ template: undefined }) }));
vi.mock("@/lib/providers/ContentUiStateProvider", () => ({
  useContentUiState: () => ({
    openSections: {
      folders: true,
      shortcuts: true,
      projects: true,
      templates: true,
      datasets: true,
      connections: true,
      documents: true,
    },
    toggleSection: vi.fn(),
    detailsOpen: false,
    setDetailsOpen: vi.fn(),
    toggleDetails: vi.fn(),
  }),
}));

vi.mock("@/hooks/dashboard/content/useContentActions", () => ({
  canActOn: () => true,
  canMoveAll: (items: unknown[]) => items.length > 0,
  // A connection row offers the actions its tests pick; the paging rows none.
  useContentActions: () => ({
    getMenuItems: (item: ContentItem) =>
      item.type === "connection" ? ["rename", "share", "delete"].map((id) => ({ id, label: id })) : [],
  }),
}));
vi.mock("@/hooks/dashboard/content/useContentDrag", () => ({
  useContentDrag: () => ({
    dragIds: dragState.dragIds,
    dropTarget: null,
    startDrag: vi.fn(),
    endDrag: vi.fn(),
    setDropTarget: setDropTargetMock,
    canDropOnSpace: vi.fn(),
  }),
}));
vi.mock("@/hooks/dashboard/content/useContentPageState", () => ({
  readStoredPersonalSpaceId: () => null,
  writeStoredPersonalSpaceId: vi.fn(),
  useContentPageState: () => ({
    active: { kind: "space", spaceId: "space-1" },
    folderId: null,
    search: "",
    setSearch: vi.fn(),
    types: [],
    setTypes: vi.fn(),
    orderBy: "updated_at",
    order: "descendent",
    setSort: vi.fn(),
    layout: "grid",
    setLayout: vi.fn(),
    goSpace: vi.fn(),
    goView: vi.fn(),
    goFolder: vi.fn(),
    goFolderIn: vi.fn(),
    // What the page state hands over: the collection, with its own default
    // page size, which the page replaces with the one it pages at.
    feedParams: {
      view: "space",
      space_id: "space-1",
      order_by: "updated_at",
      order: "descendent",
      size: 50,
    },
    ALL_TYPES: [],
  }),
}));
vi.mock("@/hooks/dashboard/content/useContentSelection", () => ({
  useContentSelection: () => ({
    selected: new Set(),
    selectedItems: [],
    anySelected: false,
    toggle: vi.fn(),
    selectOnly: vi.fn(),
    clear: vi.fn(),
  }),
}));
vi.mock("@/hooks/jobs/JobStatus", () => ({ useJobStatus: vi.fn() }));

vi.mock("@/components/dashboard/common/DocumentCard", () => ({ default: () => null }));
vi.mock("@/components/dashboard/common/EmptyState", () => ({ default: () => <div>nothing_here_yet</div> }));
vi.mock("@/components/dashboard/content/ContentActionBar", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ContentActionDialogs", () => ({
  default: ({ action, item }: { action: string; item: ContentItem }) => (
    <div data-testid="content-action-dialog" data-action={action} data-item={item.id} />
  ),
}));
vi.mock("@/components/dashboard/content/ContentAddMenu", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ContentBreadcrumb", () => ({ default: () => null }));
// The one card that renders: the row's name is how the listed pages are read,
// and a click on it opens the row.
vi.mock("@/components/dashboard/content/ContentCard", () => ({
  default: ({
    item,
    onOpen,
    menuItems,
    onMenuSelect,
  }: {
    item: ContentItem;
    onOpen?: (item: ContentItem) => void;
    menuItems?: { id: string; label: string }[];
    onMenuSelect?: (menuItem: { id: string; label: string }) => void;
  }) => (
    <div>
      <div onClick={() => onOpen?.(item)}>{item.name}</div>
      {menuItems?.map((menuItem) => (
        <button key={menuItem.id} onClick={() => onMenuSelect?.(menuItem)}>
          {`menu-${menuItem.id}`}
        </button>
      ))}
    </div>
  ),
}));
vi.mock("@/components/dashboard/content/ContentDeleteDialog", () => ({
  default: () => <div data-testid="content-delete-dialog" />,
}));
vi.mock("@/components/dashboard/content/ContentDetailsPanel", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ContentFeedSkeleton", () => ({
  default: () => <div data-testid="feed-skeleton" />,
}));
// A folder card is a drop target: its drag handlers are what the drag tests fire.
vi.mock("@/components/dashboard/content/ContentFolderCard", () => ({
  default: ({
    item,
    onDragOverFolder,
    onDropFolder,
  }: {
    item: ContentItem;
    onDragOverFolder?: (event: unknown) => void;
    onDropFolder?: (event: unknown) => void;
  }) => (
    <div data-testid={`folder-${item.id}`} onDragOver={onDragOverFolder} onDrop={onDropFolder}>
      {item.name}
    </div>
  ),
}));
vi.mock("@/components/dashboard/content/ContentKebab", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ContentPreviewDialog", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ContentRow", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ContentSection", () => ({
  default: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/dashboard/content/ContentSpacesPanel", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ContentToolbar", () => ({ default: () => null }));
vi.mock("@/components/dashboard/content/ShortcutTile", () => ({ default: () => null }));
vi.mock("@/components/modals/content/ShareDialog", () => ({
  default: ({ item, notice }: { item: ContentItem; notice?: string }) => (
    <div data-testid="share-dialog" data-item={item.id} data-notice={notice ?? ""} />
  ),
}));
vi.mock("@/components/modals/content/SpaceSettingsDialog", () => ({ default: () => null }));
vi.mock("@/components/modals/content/TrashDialog", () => ({ default: () => null }));
vi.mock("@/components/modals/content/TransferDialog", () => ({ default: () => null }));
vi.mock("@/components/templates/TemplatePreviewDialog", () => ({ default: () => null }));
vi.mock("@/components/templates/UseTemplateFlow", () => ({ default: () => null }));
vi.mock("@/lib/api/connections", () => ({
  refreshConnections: vi.fn(),
  useConnection: (id?: string) => useConnectionMock(id),
}));
vi.mock("@/components/addLayer/ConnectionDeleteDialog", () => ({
  default: ({ connection }: { connection: { id: string } }) => (
    <div data-testid="connection-delete-dialog" data-connection={connection.id} />
  ),
}));
// What the Connect data dialog was opened on, read off the stand-in.
vi.mock("@/components/addLayer/AddLayerDialog", () => ({
  default: (props: {
    source: string | null;
    connectionId?: string;
    readOnly?: boolean;
    onClose: () => void;
  }) => (
    <div
      data-testid="add-layer-dialog"
      data-source={props.source ?? ""}
      data-connection={props.connectionId ?? ""}
      data-read-only={String(!!props.readOnly)}>
      <button onClick={props.onClose}>close-connect</button>
    </div>
  ),
}));
vi.mock("@/components/modals/content/MoveDialog", () => ({
  default: () => null,
  folderDepthViolation: () => false,
  moveContentItems: (...args: unknown[]) => moveContentItemsMock(...args),
  withDescendants: () => [],
}));
vi.mock("@/lib/utils/content", () => ({
  homeFolderOf: () => undefined,
  iconFor: () => "folder",
  lastRoleSegment: () => undefined,
  sectionOf: () => "datasets",
  spaceDisplayName: () => "My Content",
  spaceIconFor: () => "folder",
}));

/** One row of the requested page, named after it. */
const rowsFor = (page: number): ContentItem[] => [
  {
    type: "layer",
    id: `l-${page}`,
    name: `dataset-page-${page}`,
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
  } as ContentItem,
];

const requestedSizes = () =>
  useContentMock.mock.calls
    .map(([params]) => (params as { size?: number } | null)?.size)
    .filter((size): size is number => typeof size === "number");

const requestedPages = () =>
  useContentMock.mock.calls
    .map(([params]) => (params as { page?: number } | null)?.page)
    .filter((page): page is number => typeof page === "number");

describe("ContentPage feed paging", () => {
  beforeEach(() => {
    useContentMock.mockReset();
    // The feed answers with the page it was asked for, as the API does. The
    // collection holds far more rows than one page, so "Load more" stays.
    useContentMock.mockImplementation((params?: { page?: number; size?: number }) => {
      const page = params?.page ?? 1;
      return { page: { items: rowsFor(page), total: 150, page, size: params?.size ?? 50 }, isLoading: false };
    });
    refreshContentFeedMock.mockReset();
    window.matchMedia =
      window.matchMedia ??
      ((query: string) =>
        ({
          matches: false,
          media: query,
          onchange: null,
          addListener: vi.fn(),
          removeListener: vi.fn(),
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          dispatchEvent: vi.fn(),
        }) as unknown as MediaQueryList);
  });

  it("keeps the request size fixed as further pages are asked for", () => {
    render(<ContentPage />);

    expect(requestedPages()).toContain(1);

    fireEvent.click(screen.getByText("load_more"));
    expect(requestedPages()).toContain(2);

    // The third click is where the old growing `size` (50 × 3 = 150) went
    // past the endpoint's cap of 100 and 422'd.
    fireEvent.click(screen.getByText("load_more"));
    expect(requestedPages()).toContain(3);

    expect(Math.max(...requestedSizes())).toBeLessThanOrEqual(100);
    expect(new Set(requestedSizes())).toEqual(new Set([50]));
  });

  it("lists the pages already loaded along with the newest one", () => {
    render(<ContentPage />);

    expect(screen.getByText("dataset-page-1")).toBeInTheDocument();

    fireEvent.click(screen.getByText("load_more"));
    fireEvent.click(screen.getByText("load_more"));

    // Each page carries only its own rows now, so the ones already listed
    // have to survive the next request rather than being re-read with it.
    expect(screen.getByText("dataset-page-1")).toBeInTheDocument();
    expect(screen.getByText("dataset-page-2")).toBeInTheDocument();
    expect(screen.getByText("dataset-page-3")).toBeInTheDocument();
  });

  it("keeps the rows on screen while a further page is in flight", () => {
    const { rerender } = render(<ContentPage />);
    expect(screen.getByText("dataset-page-1")).toBeInTheDocument();

    // A further page re-keys SWR, which reports no data while it is in
    // flight; blanking the feed for that would throw the reader back to the
    // top of the list.
    useContentMock.mockReturnValue({ page: undefined, isLoading: true });
    rerender(<ContentPage />);

    expect(screen.getByText("dataset-page-1")).toBeInTheDocument();
    expect(screen.queryByTestId("feed-skeleton")).not.toBeInTheDocument();
  });
});

describe("ContentPage opening a row", () => {
  beforeEach(() => {
    useContentMock.mockReset();
    useConnectionMock.mockReset().mockReturnValue({ connection: undefined });
  });

  it("opens a connection row on its view in the Connect data dialog, to look at only", () => {
    const connectionRow = {
      ...rowsFor(1)[0],
      type: "connection",
      id: "c-1",
      name: "Basemap",
      connection_kind: "wms",
      connection_status: "ok",
    } as ContentItem;
    useContentMock.mockReturnValue({
      page: { items: [connectionRow], total: 1, page: 1, size: 50 },
      isLoading: false,
    });
    const errors: unknown[] = [];
    const onError = (event: ErrorEvent) => {
      errors.push(event.error);
      event.preventDefault();
    };
    window.addEventListener("error", onError);
    try {
      render(<ContentPage />);
      expect(screen.queryByTestId("add-layer-dialog")).not.toBeInTheDocument();
      fireEvent.click(screen.getByText("Basemap"));
    } finally {
      window.removeEventListener("error", onError);
    }
    expect(errors).toEqual([]);
    // Read off the DOM: the repo's ESLint setup takes `toHaveAttribute` for Playwright's.
    const dialog = screen.getByTestId("add-layer-dialog");
    expect(dialog.getAttribute("data-source")).toBe("connect");
    expect(dialog.getAttribute("data-connection")).toBe("c-1");
    expect(dialog.getAttribute("data-read-only")).toBe("true");
  });
});

describe("ContentPage acting on a connection row", () => {
  const connectionRow = {
    ...rowsFor(1)[0],
    type: "connection",
    id: "c-1",
    name: "Basemap",
    connection_kind: "wms",
    connection_status: "ok",
  } as ContentItem;

  beforeEach(() => {
    useContentMock.mockReset().mockReturnValue({
      page: { items: [connectionRow], total: 1, page: 1, size: 50 },
      isLoading: false,
    });
    useConnectionMock.mockReset().mockReturnValue({ connection: undefined });
    refreshContentFeedMock.mockReset();
  });

  it("shares it in the Share dialog with the connection notice", () => {
    render(<ContentPage />);
    fireEvent.click(screen.getByText("menu-share"));

    const dialog = screen.getByTestId("share-dialog");
    expect(dialog.getAttribute("data-item")).toBe("c-1");
    expect(dialog.getAttribute("data-notice")).toBe("connection_share_notice");
  });

  it("renames it through the shared action dialogs, as a folder is renamed", () => {
    render(<ContentPage />);
    fireEvent.click(screen.getByText("menu-rename"));

    const dialog = screen.getByTestId("content-action-dialog");
    expect(dialog.getAttribute("data-action")).toBe("rename");
    expect(dialog.getAttribute("data-item")).toBe("c-1");
  });

  it("deletes it in its own dialog, which says first what stops loading", () => {
    useConnectionMock.mockImplementation((id?: string) => ({
      connection: id ? { id, name: "Basemap" } : undefined,
    }));
    render(<ContentPage />);
    fireEvent.click(screen.getByText("menu-delete"));

    expect(useConnectionMock).toHaveBeenLastCalledWith("c-1");
    expect(screen.getByTestId("connection-delete-dialog").getAttribute("data-connection")).toBe("c-1");
    expect(screen.queryByTestId("content-delete-dialog")).not.toBeInTheDocument();
  });

  it("reads the feed again when the Connect dialog opened from a row closes", () => {
    render(<ContentPage />);
    fireEvent.click(screen.getByText("Basemap"));
    refreshContentFeedMock.mockClear();

    fireEvent.click(screen.getByText("close-connect"));

    expect(screen.queryByTestId("add-layer-dialog")).not.toBeInTheDocument();
    expect(refreshContentFeedMock).toHaveBeenCalled();
  });

  it("shows the delete dialog loading while the connection is read", () => {
    useConnectionMock.mockImplementation((id?: string) => ({ connection: undefined, isLoading: !!id }));
    render(<ContentPage />);
    fireEvent.click(screen.getByText("menu-delete"));

    expect(screen.getByRole("dialog", { name: "connection_delete_title" })).toBeInTheDocument();
    expect(
      (screen.getByRole("button", { name: /connection_delete_confirm/ }) as HTMLButtonElement).disabled
    ).toBe(true);
    expect(screen.queryByTestId("connection-delete-dialog")).not.toBeInTheDocument();
    expect(screen.queryByTestId("content-delete-dialog")).not.toBeInTheDocument();
  });

  it("falls back to the shared delete dialog when the connection cannot be read", () => {
    useConnectionMock.mockImplementation((id?: string) => ({
      connection: undefined,
      isError: id ? new Error("404") : undefined,
    }));
    render(<ContentPage />);
    fireEvent.click(screen.getByText("menu-delete"));

    expect(screen.getByTestId("content-delete-dialog")).toBeInTheDocument();
    expect(screen.queryByTestId("connection-delete-dialog")).not.toBeInTheDocument();
  });
});

describe("ContentPage dragging connections", () => {
  const folderRow = { ...rowsFor(1)[0], type: "folder", id: "f-1", name: "Surveys" } as ContentItem;
  const layerRow = rowsFor(1)[0];
  const connectionRow = {
    ...rowsFor(1)[0],
    type: "connection",
    id: "c-1",
    name: "Basemap",
    connection_kind: "wms",
  } as ContentItem;

  beforeEach(() => {
    useContentMock.mockReset().mockReturnValue({
      page: { items: [folderRow, layerRow, connectionRow], total: 3, page: 1, size: 50 },
      isLoading: false,
    });
    setDropTargetMock.mockReset();
    moveContentItemsMock.mockReset().mockResolvedValue(undefined);
    toastInfoMock.mockReset();
  });

  afterEach(() => {
    dragState.dragIds = [];
  });

  it("offers no folder as a drop target to a drag of connections only", () => {
    dragState.dragIds = ["c-1"];
    render(<ContentPage />);

    // Not cancelled: the browser shows no drop here.
    expect(fireEvent.dragOver(screen.getByTestId("folder-f-1"))).toBe(true);
    expect(setDropTargetMock).not.toHaveBeenCalled();
  });

  it("still offers a folder to a drag that holds something it can move", () => {
    dragState.dragIds = ["l-1", "c-1"];
    render(<ContentPage />);

    expect(fireEvent.dragOver(screen.getByTestId("folder-f-1"))).toBe(false);
    expect(setDropTargetMock).toHaveBeenCalledWith("f-1");
  });

  it("moves the rest of a mixed drop and says the connections stay where they are", async () => {
    dragState.dragIds = ["l-1", "c-1"];
    render(<ContentPage />);

    fireEvent.drop(screen.getByTestId("folder-f-1"));

    await waitFor(() => expect(moveContentItemsMock).toHaveBeenCalledWith([layerRow], "f-1", undefined));
    expect(toastInfoMock).toHaveBeenCalledWith("drag_skips_ineligible_items");
  });
});
