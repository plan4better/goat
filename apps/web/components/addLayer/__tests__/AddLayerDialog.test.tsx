import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { forwardRef, useImperativeHandle } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  executeProcessAsync,
  getMirrorColumns,
  getMirrorSample,
  getMirrorSize,
  getMirrorValues,
} from "@/lib/api/processes";
import type { DatasetConnection } from "@/lib/workflows/datasetConnection";

import AddLayerDialog from "@/components/addLayer/AddLayerDialog";

/** Keys as text, but for the two that name the layer Add layer suggests and the catalog's place headers. */
const names: Record<string, string> = {
  fetch_features_source_short_osm: "OSM",
  fetch_features_type_points: "Points",
  catalog_in_this_area: "In this area ({{count}})",
  catalog_elsewhere: "Elsewhere ({{count}})",
};
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      (names[key] ?? key).replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values?.[name])),
    i18n: { language: "en" },
  }),
  Trans: ({ i18nKey }: { i18nKey: string }) => i18nKey,
}));

/** The project's map, when a test puts one behind the dialog, and the dialog's own preview by its id. */
const mapState = vi.hoisted(() => ({ map: undefined as unknown }));
const mapProps = vi.hoisted(() => ({
  opened: [] as unknown[],
  fitBounds: vi.fn(),
  cursor: undefined as unknown,
  /** What each source of the preview draws. */
  sources: {} as Record<string, GeoJSON.FeatureCollection | undefined>,
}));
const preview = vi.hoisted(() => ({
  getBounds: () => ({
    toArray: () => [
      [0.2, 47.62],
      [3.8, 49.8],
    ],
  }),
  on: () => undefined,
  off: () => undefined,
}));
vi.mock("react-map-gl/maplibre", () => ({
  useMap: () => ({ map: mapState.map, "fetch-features-preview": preview }),
  MapProvider: ({ children }: { children?: React.ReactNode }) => children,
  Map: forwardRef(function MapMock(
    {
      onMoveEnd,
      initialViewState,
      cursor,
      children,
    }: {
      onMoveEnd?: (event: unknown) => void;
      initialViewState?: unknown;
      cursor?: string;
      children?: React.ReactNode;
    },
    ref
  ) {
    useImperativeHandle(ref, () => ({ fitBounds: mapProps.fitBounds }));
    mapProps.opened.push(initialViewState);
    mapProps.cursor = cursor;
    return (
      <>
        <button
          data-testid="pan"
          onClick={() =>
            onMoveEnd?.({
              originalEvent: {},
              target: {
                getContainer: () => ({ clientWidth: 400, clientHeight: 300 }),
                unproject: ([x, y]: number[]) => ({ lng: x / 100, lat: 50 - y / 100 }),
              },
            })
          }
        />
        {children}
      </>
    );
  }),
  Source: ({ id, data }: { id: string; data?: GeoJSON.FeatureCollection }) => {
    mapProps.sources[id] = data;
    return <i data-testid={`source-${id}`} />;
  },
  Layer: () => null,
}));
vi.mock("@/components/map/controls/Draw", () => ({ DrawControl: () => <i data-testid="draw-control" /> }));

/** The draw tool on the preview: what was started, and the shape the test finishes. */
const draw = vi.hoisted(() => ({
  target: undefined as unknown,
  start: vi.fn(),
  done: undefined as ((drawn: unknown) => void) | undefined,
  edit: vi.fn(),
  /** Finishes the edit with these polygons. */
  edited: undefined as ((polygons: unknown) => void) | undefined,
}));
vi.mock("@/components/map/panels/filter/area/useAreaDraw", async () => {
  const { useState } = await import("react");
  return {
    useAreaDraw: (target: unknown) => {
      draw.target = target;
      const [drawing, setDrawing] = useState<string | null>(null);
      const [editing, setEditing] = useState(false);
      return {
        available: true,
        drawing,
        editing,
        start: (shape: string, onDone: (drawn: unknown) => void) => {
          draw.start(shape);
          setDrawing(shape);
          draw.done = (drawn) => {
            setDrawing(null);
            onDone(drawn);
          };
        },
        edit: (polygons: unknown, onDone: (polygons: unknown) => void) => {
          draw.edit(polygons);
          setEditing(true);
          draw.edited = (next) => {
            setEditing(false);
            onDone(next);
          };
        },
        finish: vi.fn(),
        cancel: () => {
          setDrawing(null);
          setEditing(false);
        },
      };
    },
  };
});

const controller = { action: { label: "add", disabled: false, run: vi.fn() }, isBusy: false, reset: vi.fn() };
const selection = { selectedItems: [], toggle: vi.fn(), clear: vi.fn() };

vi.mock("@/hooks/addLayer/useDatasetPickerFlow", () => ({
  useDatasetPickerFlow: () => ({ ...controller, selection }),
}));
vi.mock("@/hooks/addLayer/useCatalogFlow", () => ({ useCatalogFlow: () => controller }));
vi.mock("@/hooks/addLayer/useCreateFlow", () => ({ useCreateFlow: () => controller }));
/** The new connection flow: the connectors still shown (no kind), and the callback the dialog hands it. */
const newConnection = vi.hoisted(() => ({
  args: [] as { projectId?: string; onCreated: (id: string) => void }[],
}));
vi.mock("@/hooks/addLayer/useNewConnectionFlow", () => ({
  useNewConnectionFlow: (args: { projectId?: string; onCreated: (id: string) => void }) => {
    newConnection.args.push(args);
    return { ...controller, form: { kind: undefined } };
  },
}));
vi.mock("@/hooks/addLayer/useUploadFlow", () => ({ useUploadFlow: () => controller }));
/** The edit form's flow: the connection the dialog hands it and the callback that leads back. */
const editConnection = vi.hoisted(() => ({
  args: [] as { connection: { id: string; name: string }; projectId?: string; onSaved: () => void }[],
}));
vi.mock("@/hooks/addLayer/useEditConnectionFlow", () => ({
  useEditConnectionFlow: (args: {
    connection: { id: string; name: string };
    projectId?: string;
    onSaved: () => void;
  }) => {
    editConnection.args.push(args);
    return { ...controller, action: { ...controller.action, label: "save" }, form: { kind: "wms" } };
  },
}));
/** The connection view's flow: what the dialog hands it, and the connection it shows. */
const connectionView = vi.hoisted(() => ({
  args: [] as { connectionId: string; projectId?: string; readOnly?: boolean }[],
}));
vi.mock("@/hooks/addLayer/useConnectionView", () => ({
  useConnectionView: (args: { connectionId: string; projectId?: string; readOnly?: boolean }) => {
    connectionView.args.push(args);
    return {
      ...controller,
      action: { ...controller.action, label: "connection_add_layers" },
      view: {
        connection: connectionsApi.connections.find((connection) => connection.id === args.connectionId),
      },
    };
  },
}));

/** The shelf as the frame renders it, reduced to the one prop under test. */
const shelfProps: { fullHeight?: boolean }[] = [];
vi.mock("@/components/addLayer/DatasetPickerBody", () => ({
  default: (props: { fullHeight?: boolean }) => {
    shelfProps.push(props);
    return <div data-testid="shelf">{String(props.fullHeight)}</div>;
  },
}));
vi.mock("@/components/addLayer/CatalogBody", () => ({ default: () => <div /> }));
// The catalog list is rendered for real in its own suite, around these.
vi.mock("@/components/addLayer/CatalogPickerCard", () => ({
  default: ({ collection }: { collection: { id: string } }) => <div>card {collection.id}</div>,
}));
vi.mock("@/components/dashboard/catalog/CatalogFilterPanel", () => ({ default: () => null }));
vi.mock("@/components/dashboard/catalog/CatalogActiveFilters", () => ({ default: () => null }));
const facets = vi.hoisted(() => ({ isError: undefined as unknown }));
vi.mock("@/hooks/catalog/useCatalogFacetSections", () => ({
  useCatalogFacetSections: () => ({
    sections: [],
    facetLabel: vi.fn(),
    optionLabel: vi.fn(),
    isError: facets.isError,
  }),
}));
vi.mock("@/components/addLayer/CreateBody", () => ({ default: () => <div /> }));
vi.mock("@/components/addLayer/NewConnectionBody", () => ({
  default: ({ edit }: { edit?: { connectionName: string; onBack: () => void } }) =>
    edit ? (
      <div data-testid="edit-body">
        <button onClick={edit.onBack}>{edit.connectionName}</button>
      </div>
    ) : (
      <div data-testid="connect-body" />
    ),
}));
vi.mock("@/components/addLayer/ConnectionViewBody", () => ({
  default: ({
    controller,
    onEdit,
    onDelete,
  }: {
    controller: { view: { connection?: { name: string } } };
    onEdit?: () => void;
    onDelete?: () => void;
  }) => (
    <>
      <h2 data-testid="connection-view">{controller.view.connection?.name}</h2>
      {onEdit && <button onClick={onEdit}>view-edit</button>}
      {onDelete && <button onClick={onDelete}>view-delete</button>}
    </>
  ),
  // The table's pin, shared with the view's header.
  PinButton: () => null,
}));
/** The delete dialog, reduced to its confirm: the dialog's own rules are tested with it. */
vi.mock("@/components/addLayer/ConnectionDeleteDialog", () => ({
  default: ({
    connection,
    onClose,
    onDeleted,
  }: {
    connection: { name: string };
    onClose: () => void;
    onDeleted?: () => void;
  }) => (
    <div role="alertdialog" aria-label={`delete ${connection.name}`}>
      <button
        onClick={() => {
          onDeleted?.();
          onClose();
        }}>
        confirm-delete
      </button>
    </div>
  ),
}));

/** The caller's connections, as the list route answers; each list request's params, null asking nothing. */
const connectionsApi = vi.hoisted(() => ({
  connections: [] as { id: string; name: string }[],
  isLoading: false,
  asked: [] as unknown[],
}));
vi.mock("@/lib/api/connections", () => ({
  useConnections: (params?: unknown) => {
    connectionsApi.asked.push(params);
    const answered = params !== null;
    return {
      connections: answered ? connectionsApi.connections : [],
      failing: 0,
      isLoading: answered && connectionsApi.isLoading,
      isError: undefined,
      mutate: vi.fn(),
    };
  },
  useConnection: (id?: string) => {
    const connection = connectionsApi.connections.find((entry) => entry.id === id);
    // One the list does not hold answers as core does for a missing connection.
    return {
      connection,
      isLoading: false,
      isError: connection ? undefined : { status: 404 },
      mutate: vi.fn(),
    };
  },
}));
vi.mock("@/components/addLayer/UploadBody", () => ({ default: () => <div /> }));
vi.mock("@/components/addLayer/ConnectPreview", () => ({ default: () => null }));
vi.mock("@/components/dashboard/common/DetailMapAttribution", () => ({ default: () => null }));

// The OpenStreetMap / Overture flow runs for real; only what they ask the server is answered here.
vi.mock("@/lib/api/processes", () => ({
  useJobs: () => ({ mutate: vi.fn() }),
  executeProcessAsync: vi.fn(),
  getMirrorSize: vi.fn(),
  getMirrorValues: vi.fn(),
  getMirrorColumns: vi.fn(),
  getMirrorSample: vi.fn(),
  usePtNetworkCoverageMask: () => ({ mask: undefined, isLoading: false }),
}));
/** The user's spaces; none unless a test gives some. */
const spacesApi = vi.hoisted(() => ({ spaces: [] as unknown[] }));
vi.mock("@/lib/api/content", () => ({
  refreshContentFeed: vi.fn(),
  useSpaces: () => ({ spaces: spacesApi.spaces }),
}));
/** The folders list, as the folder a dialog opened from is looked up in. */
const foldersApi = vi.hoisted(() => ({
  folders: undefined as { id: string; name: string; space_id?: string }[] | undefined,
  isLoading: false,
}));
vi.mock("@/lib/api/folders", () => ({
  useFolders: () => ({ folders: foldersApi.folders, isLoading: foldersApi.isLoading }),
  getWritableFolders: () => [],
  getWritableDestinations: () => [],
}));
vi.mock("@/lib/api/projects", () => ({
  useProject: () => ({ project: undefined, mutate: vi.fn() }),
  useProjectLayers: () => ({ mutate: vi.fn() }),
  addProjectLayers: vi.fn(),
}));
vi.mock("@/lib/api/users", () => ({ useUserProfile: () => ({ userProfile: { id: "u1" } }) }));
vi.mock("@/lib/api/layers", () => ({ createLayer: vi.fn(), createRasterLayer: vi.fn() }));
vi.mock("@/hooks/addLayer/useShareNotice", () => ({ useShareNotice: () => "shared" }));
vi.mock("@/hooks/catalog/useCatalogBasemapStyle", () => ({ useCatalogBasemapStyle: () => undefined }));
vi.mock("@/hooks/store/ContextHooks", () => ({ useAppDispatch: () => vi.fn() }));

const BAVARIA: GeoJSON.Polygon = {
  type: "Polygon",
  coordinates: [
    [
      [10, 48],
      [12, 48],
      [12, 49],
      [10, 49],
      [10, 48],
    ],
  ],
};
const SAXONY: GeoJSON.Polygon = {
  type: "Polygon",
  coordinates: [
    [
      [12, 50],
      [14, 50],
      [14, 51],
      [12, 51],
      [12, 50],
    ],
  ],
};
const outlines: Record<string, { geometry: GeoJSON.Polygon }> = {
  DE2: { geometry: BAVARIA },
  DED: { geometry: SAXONY },
};
vi.mock("@/hooks/catalog/useCatalogNutsGeometries", () => ({
  useCatalogNutsGeometries: (ids: string[]) => ({
    shapes: Object.fromEntries(ids.map((id) => [id, outlines[id] ?? {}])),
  }),
}));

/** The region search, answering with Bayern. */
vi.mock("@/lib/api/catalog", async (importOriginal) => ({
  catalogErrorMessage: (await importOriginal<typeof import("@/lib/api/catalog")>()).catalogErrorMessage,
  useCatalogNutsRegions: (query?: string) => ({
    regions: query && query.length >= 2 ? [{ nuts_id: "DE2", nuts_name: "Bayern", level: 1 }] : [],
    isLoading: false,
  }),
}));

/** jsdom has no matchMedia; the frame full-screens below `sm` and the shelf
 * reads the same split, so one answer drives both. */
const setViewport = (mobile: boolean) => {
  window.matchMedia = ((query: string) =>
    ({
      matches: mobile,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }) as unknown as MediaQueryList) as typeof window.matchMedia;
};

describe("AddLayerDialog — My datasets", () => {
  beforeEach(() => {
    shelfProps.length = 0;
  });

  it("fills a full-screen dialog with the shelf, so nothing is left empty above the footer", () => {
    setViewport(true);
    render(<AddLayerDialog source="explorer" projectId="p1" onClose={vi.fn()} />);

    expect(screen.getByTestId("shelf")).toBeInTheDocument();
    expect(shelfProps.at(-1)?.fullHeight).toBe(true);
  });

  it("leaves the shelf at its own height on a windowed dialog", () => {
    setViewport(false);
    render(<AddLayerDialog source="explorer" projectId="p1" onClose={vi.fn()} />);

    expect(shelfProps.at(-1)?.fullHeight).toBe(false);
  });
});

describe("AddLayerDialog — Catalog", () => {
  beforeEach(() => {
    facets.isError = undefined;
  });

  /** What the search hook hands the body: its rows (this search's pages only) and its error. */
  type Answer = { ids?: string[]; error?: unknown };

  const renderBody = async (inArea: number | undefined, first: Answer = {}) => {
    const { default: CatalogBody } = await vi.importActual<
      typeof import("@/components/addLayer/CatalogBody")
    >("@/components/addLayer/CatalogBody");
    const catalogOf = ({ ids = ["a", "b", "c"], error }: Answer) => ({
      aggregations: [],
      facetQueryParams: {},
      facetSelections: {},
      favouritesOnly: false,
      q: "",
      spatial: null,
      datasets: ids.map((id) => ({ id })),
      total: ids.length,
      inArea,
      elsewhere: inArea === undefined ? undefined : 3 - inArea,
      isLoading: false,
      error,
      hasMore: false,
      isLoadingMore: false,
      loadMore: vi.fn(),
      queryKey: "q",
      selection: { ids: [], toggle: vi.fn(), setMany: vi.fn(), clear: vi.fn() },
      starred: {},
      toggleStar: vi.fn(),
    });
    Element.prototype.scrollTo = vi.fn();
    const view = render(<CatalogBody controller={{ ...controller, catalog: catalogOf(first) } as never} />);
    return {
      listed: () => screen.queryAllByText(/^(In this area|Elsewhere|card)/).map((el) => el.textContent),
      /** The body after the search answers again. */
      rerender: (next: Answer) =>
        view.rerender(<CatalogBody controller={{ ...controller, catalog: catalogOf(next) } as never} />),
    };
  };
  const renderList = async (inArea: number | undefined) => (await renderBody(inArea)).listed();

  /** The fetcher's error for a refused request, with the catalog's `{code, description}` body. */
  const refused = (description?: string) =>
    Object.assign(new Error("x"), {
      status: 400,
      info: description ? { code: 400, description } : undefined,
    });
  const TOO_MANY = "A search takes at most 100 NUTS regions; this one has 101.";

  it("shows the server's message in place of the results when the search fails, and the rows once it answers", async () => {
    const body = await renderBody(undefined, { ids: [], error: refused(TOO_MANY) });
    expect(screen.getByText(TOO_MANY)).toBeInTheDocument();
    expect(body.listed()).toEqual([]);
    expect(screen.queryByText("n_datasets")).not.toBeInTheDocument();

    body.rerender({});
    expect(screen.queryByText(TOO_MANY)).not.toBeInTheDocument();
    expect(body.listed()).toEqual(["card a", "card b", "card c"]);
  });

  it("keeps the rows already on screen when a further page fails, with the message under them", async () => {
    const body = await renderBody(undefined, { error: refused(TOO_MANY) });
    expect(body.listed()).toEqual(["card a", "card b", "card c"]);
    const message = screen.getByText(TOO_MANY);
    const lastCard = screen.getByText("card c");
    expect(lastCard.compareDocumentPosition(message) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText("n_datasets")).toBeInTheDocument();
  });

  it("shows a generic line when the server gave no message", async () => {
    await renderBody(undefined, { ids: [], error: refused() });
    expect(screen.getByText("catalog_search_failed")).toBeInTheDocument();
  });

  it("keeps the results when only the facet counts fail, with their message above them", async () => {
    facets.isError = refused(TOO_MANY);
    expect(await renderList(undefined)).toEqual(["card a", "card b", "card c"]);
    const message = screen.getByText(TOO_MANY);
    expect(
      message.compareDocumentPosition(screen.getByText("card a")) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    cleanup();

    facets.isError = refused();
    await renderList(undefined);
    expect(screen.getByText("catalog_counts_failed")).toBeInTheDocument();
  });

  it("heads the datasets touching the map view, then the rest", async () => {
    expect(await renderList(2)).toEqual(["In this area (2)", "card a", "card b", "Elsewhere (1)", "card c"]);
  });

  it.each([undefined, 0, 3])("shows no headers when %s of 3 are in the area", async (inArea) => {
    expect(await renderList(inArea)).toEqual(["card a", "card b", "card c"]);
  });
});

describe("AddLayerDialog, Connect data rail", () => {
  const noGrants = { teams: [], organizations: [], users: [] };
  const connection = (id: string, name: string, overrides: Record<string, unknown> = {}) => ({
    id,
    name,
    kind: "wms",
    url: `https://${id}.example.org/wms`,
    config: {},
    delivery: "browser",
    auth_kind: "none",
    allow_public: false,
    restricted: false,
    status: "ok",
    described_at: null,
    shared_with: noGrants,
    pinned: false,
    last_used_at: null,
    host: `${id}.example.org`,
    ...overrides,
  });
  const ZONING = connection("c1", "Zoning", { last_used_at: "2026-11-05T10:00:00Z" });
  const RIVERS = connection("c2", "Rivers", { last_used_at: "2026-11-04T10:00:00Z" });

  const rail = () => within(screen.getByRole("navigation"));
  const railButton = (name: RegExp) => rail().getByRole("button", { name });
  // Read off the DOM rather than with `toHaveAttribute`, which the repo's ESLint setup reads as Playwright's.
  const current = (name: RegExp) => railButton(name).getAttribute("aria-current");

  const open = (props: { connectionId?: string; readOnly?: boolean } = {}) =>
    render(<AddLayerDialog source="connect" projectId="p1" onClose={vi.fn()} {...props} />);

  beforeEach(() => {
    setViewport(false);
    connectionsApi.connections = [];
    connectionsApi.isLoading = false;
    connectionsApi.asked = [];
    foldersApi.folders = undefined;
    foldersApi.isLoading = false;
    spacesApi.spaces = [];
  });

  it("opens on New connection when there is no connection yet", () => {
    open();

    expect(current(/^connections_new/)).toBe("true");
    expect(screen.getByTestId("connect-body")).toBeInTheDocument();
    expect(screen.queryByText("connections_pinned")).not.toBeInTheDocument();
    expect(screen.queryByText("connections_recent")).not.toBeInTheDocument();
  });

  it("opens on All connections when there are some, with their count", () => {
    connectionsApi.connections = [ZONING, RIVERS];
    open();

    expect(current(/^connections_all/)).toBe("true");
    expect(railButton(/^connections_all/).textContent).toContain("2");
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.queryByTestId("connect-body")).not.toBeInTheDocument();
  });

  it("waits for the list before it picks a view, and keeps that view when the list changes", () => {
    connectionsApi.isLoading = true;
    const { rerender } = open();

    expect(screen.getByRole("navigation")).toBeInTheDocument();
    expect(screen.queryByTestId("connect-body")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();

    connectionsApi.isLoading = false;
    connectionsApi.connections = [ZONING];
    rerender(<AddLayerDialog source="connect" projectId="p1" onClose={vi.fn()} />);
    expect(screen.getByRole("table")).toBeInTheDocument();

    // A later answer without connections leaves the open view alone.
    connectionsApi.connections = [];
    rerender(<AddLayerDialog source="connect" projectId="p1" onClose={vi.fn()} />);
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.queryByTestId("connect-body")).not.toBeInTheDocument();
  });

  it("shows Pinned only when a connection is pinned, and Recent without it", () => {
    connectionsApi.connections = [ZONING, RIVERS];
    const { unmount } = open();

    expect(screen.queryByText("connections_pinned")).not.toBeInTheDocument();
    expect(rail().getByText("connections_recent")).toBeInTheDocument();
    expect(rail().getAllByRole("button", { name: /^(Zoning|Rivers)/ })).toHaveLength(2);
    unmount();

    connectionsApi.connections = [{ ...ZONING, pinned: true }, RIVERS];
    open();

    expect(rail().getByText("connections_pinned")).toBeInTheDocument();
    // Pinned keeps it out of Recent: each connection has one row.
    expect(rail().getAllByRole("button", { name: /^Zoning/ })).toHaveLength(1);
    expect(rail().getAllByRole("button", { name: /^Rivers/ })).toHaveLength(1);
  });

  it("shows the table of every connection on All connections, and opens one from it", async () => {
    const user = userEvent.setup();
    connectionsApi.connections = [ZONING, RIVERS];
    open();

    await user.click(railButton(/^Rivers/));
    expect(current(/^Rivers/)).toBe("true");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();

    await user.click(railButton(/^connections_all/));
    const table = screen.getByRole("table");
    expect(within(table).getByText("Zoning")).toBeInTheDocument();
    expect(within(table).getByText("Rivers")).toBeInTheDocument();

    await user.click(within(table).getByRole("button", { name: "Zoning" }));
    expect(current(/^Zoning/)).toBe("true");
  });

  it("opens the connection connectionId names in the connection view, with its action", () => {
    connectionsApi.connections = [ZONING, RIVERS];
    connectionView.args = [];
    open({ connectionId: "c2" });

    expect(current(/^Rivers/)).toBe("true");
    expect(current(/^connections_all/)).toBe("false");
    expect(screen.getByTestId("connection-view").textContent).toBe("Rivers");
    expect(screen.queryByTestId("connect-body")).not.toBeInTheDocument();
    expect(connectionView.args[connectionView.args.length - 1]).toMatchObject({
      connectionId: "c2",
      projectId: "p1",
    });
    expect(screen.getByRole("button", { name: "connection_add_layers" })).toBeInTheDocument();
  });

  it("hides the action of a connection opened read only", () => {
    connectionsApi.connections = [ZONING, RIVERS];
    connectionView.args = [];
    open({ connectionId: "c2", readOnly: true });

    expect(screen.getByTestId("connection-view").textContent).toBe("Rivers");
    expect(connectionView.args[connectionView.args.length - 1]).toMatchObject({ readOnly: true });
    expect(screen.queryByRole("button", { name: "connection_add_layers" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "cancel" })).toBeInTheDocument();
  });

  it("names the owner of a connection that is not the user's own before its host", () => {
    const personal = "00000000-0000-4000-8000-0000000000a1";
    spacesApi.spaces = [{ id: personal, kind: "personal", name: "u1", default_role: "editor" }];
    connectionsApi.connections = [
      connection("c1", "Zoning", {
        last_used_at: "2026-11-05T10:00:00Z",
        space_id: personal,
        space_kind: "personal",
        space_name: "Ana Roth",
      }),
      connection("c2", "Rivers", {
        last_used_at: "2026-11-04T10:00:00Z",
        space_id: "00000000-0000-4000-8000-0000000000a9",
        space_kind: "personal",
        space_name: "Lena Schmidt",
      }),
    ];
    open();

    expect(within(railButton(/^Zoning/)).getByText("c1.example.org")).toBeInTheDocument();
    expect(within(railButton(/^Rivers/)).getByText("owned_by · c2.example.org")).toBeInTheDocument();
  });

  it("marks a shared connection with its audience", () => {
    connectionsApi.connections = [
      ZONING,
      connection("c3", "Parcels", {
        last_used_at: "2026-11-03T10:00:00Z",
        shared_with: {
          ...noGrants,
          teams: [
            { id: "00000000-0000-4000-8000-000000000002", role: "connection-viewer", name: "Planning" },
          ],
        },
      }),
    ];
    open();

    expect(
      within(railButton(/^Parcels/)).getByRole("img", { name: "connection_shared_with" })
    ).toBeInTheDocument();
    expect(within(railButton(/^Zoning/)).queryByRole("img")).not.toBeInTheDocument();
  });

  it("lists its sections in order: Pinned, Recent, All and New, then GOAT's sources", () => {
    connectionsApi.connections = [
      RIVERS,
      connection("c3", "Aerial", { pinned: true }),
      ZONING,
      // Never used: in neither Pinned nor Recent.
      connection("c4", "Parcels"),
    ];
    open();

    // Section labels, rows by title, and the divider, as the rail stacks them.
    const outline = Array.from(screen.getByRole("navigation").querySelectorAll("button, hr, span"))
      .filter((element) => element.tagName === "BUTTON" || !element.closest("button"))
      .map((element) =>
        element.tagName === "BUTTON"
          ? element.querySelector("p")?.textContent
          : element.tagName === "HR"
            ? "divider"
            : element.textContent
      );
    expect(outline).toEqual([
      "connections_pinned",
      "Aerial",
      "connections_recent",
      "Zoning",
      "Rivers",
      "connections_all",
      "connections_new",
      "divider",
      "connect_group_goat",
      "fetch_features_source_osm",
      "fetch_features_source_overture",
      "fetch_features_source_street_network",
      "fetch_features_source_pt_network",
    ]);
  });

  it("marks All connections for an open connection that has no row of its own", async () => {
    const user = userEvent.setup();
    connectionsApi.connections = [
      ZONING,
      RIVERS,
      connection("c4", "Parks", { last_used_at: "2026-11-03T10:00:00Z" }),
      // The oldest of four: Recent keeps three.
      connection("c5", "Roads", { last_used_at: "2026-11-01T10:00:00Z" }),
    ];
    open({ connectionId: "c5" });

    expect(screen.getByRole("heading", { name: "Roads" })).toBeInTheDocument();
    expect(rail().queryByRole("button", { name: /^Roads/ })).not.toBeInTheDocument();
    expect(current(/^connections_all/)).toBe("true");

    await user.click(railButton(/^Rivers/));
    expect(current(/^Rivers/)).toBe("true");
    expect(current(/^connections_all/)).toBe("false");
  });

  it("opens the edit form from the connection view, and its breadcrumb leads back", async () => {
    const user = userEvent.setup();
    connectionsApi.connections = [ZONING, RIVERS];
    editConnection.args = [];
    open({ connectionId: "c2" });

    await user.click(screen.getByRole("button", { name: "view-edit" }));

    const edit = within(screen.getByTestId("edit-body"));
    expect(screen.queryByTestId("connection-view")).not.toBeInTheDocument();
    expect(editConnection.args.at(-1)).toMatchObject({ connection: { id: "c2" }, projectId: "p1" });
    expect(screen.getByRole("button", { name: "save" })).toBeInTheDocument();
    // The rail keeps the connection marked while its form is open.
    expect(current(/^Rivers/)).toBe("true");

    await user.click(edit.getByRole("button", { name: "Rivers" }));
    expect(screen.getByTestId("connection-view").textContent).toBe("Rivers");
  });

  it("goes back to the connection view after a save", async () => {
    const user = userEvent.setup();
    connectionsApi.connections = [ZONING, RIVERS];
    editConnection.args = [];
    open({ connectionId: "c2" });
    await user.click(screen.getByRole("button", { name: "view-edit" }));

    act(() => editConnection.args.at(-1)?.onSaved());

    expect(screen.getByTestId("connection-view").textContent).toBe("Rivers");
    expect(screen.queryByTestId("edit-body")).not.toBeInTheDocument();
  });

  it("opens the edit form from the All connections menu", async () => {
    const user = userEvent.setup();
    const owned = { ...RIVERS, my_role: "owner" };
    connectionsApi.connections = [ZONING, owned];
    editConnection.args = [];
    open();

    const row = within(screen.getByRole("table"))
      .getByRole("button", { name: "Rivers" })
      .closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "more" }));
    await user.click(screen.getByText("connection_edit"));

    expect(screen.getByTestId("edit-body")).toBeInTheDocument();
    expect(editConnection.args.at(-1)).toMatchObject({ connection: { id: "c2" } });
  });

  it("leaves the edit form for All connections when the connection cannot be read", async () => {
    const user = userEvent.setup();
    connectionsApi.connections = [ZONING, RIVERS];
    open({ connectionId: "c2" });
    // Deleted by someone else while the view was open.
    connectionsApi.connections = [ZONING];

    await user.click(screen.getByRole("button", { name: "view-edit" }));

    expect(screen.queryByTestId("edit-body")).not.toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(current(/^connections_all/)).toBe("true");
  });

  it("deletes the open connection from its view and shows All connections", async () => {
    const user = userEvent.setup();
    connectionsApi.connections = [ZONING, RIVERS];
    open({ connectionId: "c2" });

    await user.click(screen.getByRole("button", { name: "view-delete" }));
    const dialog = screen.getByRole("alertdialog", { name: "delete Rivers" });
    await user.click(within(dialog).getByRole("button", { name: "confirm-delete" }));

    expect(screen.queryByTestId("connection-view")).not.toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(current(/^connections_all/)).toBe("true");
  });

  it("offers a workflow only the two GOAT sources and asks for no connection", () => {
    connectionsApi.connections = [{ ...ZONING, pinned: true }, RIVERS];
    render(<AddLayerDialog source="connect" workflow={{ onUse: vi.fn() }} onClose={vi.fn()} />);

    const names = rail()
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toEqual([
      "fetch_features_source_osmfetch_features_source_osm_hint",
      "fetch_features_source_overturefetch_features_source_overture_hint",
    ]);
    expect(connectionsApi.asked.every((params) => params === null)).toBe(true);
  });

  it("opens the connection a new one becomes once it is made", () => {
    newConnection.args = [];
    open();
    // The connectors lead to a form; nothing to run yet.
    expect(screen.queryByRole("button", { name: "add" })).not.toBeInTheDocument();
    const { projectId, onCreated } = newConnection.args[newConnection.args.length - 1];
    expect(projectId).toBe("p1");

    connectionsApi.connections = [ZONING];
    act(() => onCreated("c1"));

    expect(screen.queryByTestId("connect-body")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Zoning" })).toBeInTheDocument();
  });

  it("saves a new connection in the space of the folder it was opened from, once that is known", () => {
    const TEAM_SPACE = "00000000-0000-4000-8000-0000000000b2";
    newConnection.args = [];
    foldersApi.isLoading = true;
    const view = render(<AddLayerDialog source="connect" defaultFolderId="f1" onClose={vi.fn()} />);
    expect(newConnection.args[newConnection.args.length - 1]).toMatchObject({ spaceId: null });

    foldersApi.isLoading = false;
    foldersApi.folders = [{ id: "f1", name: "Planning", space_id: TEAM_SPACE }];
    view.rerender(<AddLayerDialog source="connect" defaultFolderId="f1" onClose={vi.fn()} />);
    expect(newConnection.args[newConnection.args.length - 1]).toMatchObject({ spaceId: TEAM_SPACE });
  });
});

describe("AddLayerDialog — Connect service in a workflow", () => {
  // Read off DOM properties rather than jest-dom matchers: the repo's ESLint setup reads
  // `toBeDisabled`/`toHaveAttribute` as Playwright's async matchers of the same name.
  const useButton = () =>
    screen.getByRole("button", { name: "connect_service_use_in_workflow" }) as HTMLButtonElement;
  const attribute = (role: string, name: string | RegExp, key: string) =>
    screen.getByRole(role, { name }).getAttribute(key);

  const openOsm = async (workflow: { initial?: DatasetConnection; onUse: () => void }) => {
    const user = userEvent.setup();
    render(<AddLayerDialog source="connect" projectId="p1" workflow={workflow} onClose={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: /^fetch_features_source_osm / }));
    return user;
  };

  /** One way of "Add to area", from the area's menu. */
  const addToArea = async (user: ReturnType<typeof userEvent.setup>, way: string) => {
    await user.click(screen.getByRole("button", { name: "filter_panel.area_add" }));
    await user.click(screen.getByRole("menuitem", { name: new RegExp(`filter_panel.area_add_${way}`) }));
  };

  // Through the picker: a key from the area's list, then its values, then Done.
  const addFilter = async (user: ReturnType<typeof userEvent.setup>, key: string, picked: string[]) => {
    await user.click(screen.getByRole("button", { name: "fetch_features_add_filter" }));
    await user.click(await screen.findByText(key));
    for (const value of picked)
      await user.click(await screen.findByRole("checkbox", { name: new RegExp(`^${value}`) }));
    await user.click(screen.getByRole("button", { name: "done" }));
  };

  // Picked from the regions' list, which opens under the area's pieces.
  const pickBayern = async (user: ReturnType<typeof userEvent.setup>) => {
    await addToArea(user, "regions");
    await user.type(screen.getByRole("textbox", { name: "filter_panel.area_search_regions" }), "Bay");
    await user.click(await screen.findByRole("option", { name: /Bayern/ }));
  };

  beforeEach(() => {
    setViewport(false);
    vi.mocked(getMirrorSize).mockResolvedValue({ estimate: 100, tooLarge: false } as never);
    vi.mocked(getMirrorValues).mockImplementation(((_area: unknown, _type: unknown, key?: string) =>
      Promise.resolve(
        key
          ? {
              values: [
                { value: "school", count: 37 },
                { value: "kindergarten", count: 52 },
              ],
              complete: true,
            }
          : {
              values: [
                { value: "amenity", count: 2280 },
                { value: "shop", count: 1104 },
              ],
              complete: true,
            }
      )) as never);
    vi.mocked(getMirrorColumns).mockResolvedValue({
      columns: [{ name: "amenity", type: "VARCHAR" }],
      geometryType: "point",
    });
  });

  afterEach(() => {
    mapState.map = undefined;
    mapProps.opened.length = 0;
    vi.clearAllMocks();
  });

  it("uses the choice in a workflow", async () => {
    const onUse = vi.fn();
    const user = await openOsm({ onUse });
    await pickBayern(user);
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Bayern" })).toBeInTheDocument();
    await addFilter(user, "amenity", ["school"]);

    expect(screen.queryByText("layer_name")).not.toBeInTheDocument();
    expect(screen.queryByText("connect_service_save_to")).not.toBeInTheDocument();
    expect(screen.queryByText("shared")).not.toBeInTheDocument();
    await waitFor(() => expect(useButton().disabled).toBe(false));
    await user.click(useButton());

    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    const connection = onUse.mock.calls[0][0] as DatasetConnection;
    expect(connection).toMatchObject({
      processId: "fetch_data",
      params: {
        source: "osm",
        feature_type: "points",
        tag_filters: [{ key: "amenity", values: ["school"] }],
      },
      geometryType: "point",
      fields: [{ name: "amenity", type: "VARCHAR" }],
      summary: "OSM Points",
    });
    for (const key of ["user_id", "project_id", "folder_id", "result_layer_name"])
      expect(connection.params).not.toHaveProperty(key);
    expect(connection.areaChoice).toEqual({ kind: "region", nutsIds: ["DE2"], names: { DE2: "Bayern" } });
    expect(executeProcessAsync).not.toHaveBeenCalled();
  });

  it("keeps the button disabled while the area is too large, unless counted values fit", async () => {
    vi.mocked(getMirrorSize).mockImplementation(((
      _a: unknown,
      _t: unknown,
      _s: unknown,
      filters?: unknown[]
    ) =>
      Promise.resolve(
        filters?.length
          ? { estimate: 9e9, tooLarge: false, matches: 16_851, matchesBound: true }
          : { estimate: 9e9, tooLarge: true, matchesBound: false, filtersCanFit: true }
      )) as never);
    const user = await openOsm({ onUse: vi.fn() });
    await pickBayern(user);

    await waitFor(() =>
      expect(screen.getAllByLabelText("fetch_features_area_too_large_filters")[0]).toContainElement(
        useButton()
      )
    );
    expect(useButton().disabled).toBe(true);
    // Only filters with values can help here: they stay open, SQL does not.
    expect(screen.getByText("fetch_features_filters_values_only")).toBeInTheDocument();
    expect(
      (screen.getByRole("button", { name: "fetch_features_add_filter" }) as HTMLButtonElement).disabled
    ).toBe(false);

    await user.click(screen.getByText("fetch_features_pick_supermarkets"));
    await waitFor(() => expect(useButton().disabled).toBe(false), { timeout: 3000 });
    expect(getMirrorSize).toHaveBeenLastCalledWith(
      expect.anything(),
      "points",
      "osm",
      [{ key: "shop", values: ["supermarket"], operator: "is" }],
      "all"
    );
    expect(screen.getByText(/fetch_features_matches_fit/)).toBeInTheDocument();
  });

  it("pauses the filters where no filter can make the area fit", async () => {
    vi.mocked(getMirrorSize).mockResolvedValue({
      estimate: 9e9,
      tooLarge: true,
      matchesBound: false,
      filtersCanFit: false,
    } as never);
    const user = await openOsm({ onUse: vi.fn() });
    await pickBayern(user);

    await waitFor(() => expect(screen.getByText("fetch_features_filters_paused")).toBeInTheDocument());
    expect(screen.getAllByLabelText("fetch_features_area_too_large")[0]).toContainElement(useButton());
    expect(
      (screen.getByRole("button", { name: "fetch_features_add_filter" }) as HTMLButtonElement).disabled
    ).toBe(true);
  });

  it("keeps filters open when only narrowing helps", async () => {
    vi.mocked(getMirrorSize).mockResolvedValue({ estimate: 9e9, tooLarge: false } as never);
    const user = await openOsm({ onUse: vi.fn() });
    await pickBayern(user);

    await waitFor(() => expect(useButton().disabled).toBe(true));
    expect(screen.queryByText("fetch_features_filters_paused")).not.toBeInTheDocument();
    expect(
      (screen.getByRole("button", { name: "fetch_features_add_filter" }) as HTMLButtonElement).disabled
    ).toBe(false);
  });

  it("reopens with the saved connection", async () => {
    const area: GeoJSON.MultiPolygon = {
      type: "MultiPolygon",
      coordinates: [BAVARIA.coordinates, SAXONY.coordinates],
    };
    const areaChoice = {
      kind: "region" as const,
      nutsIds: ["DE2", "DED"],
      names: { DE2: "Bayern", DED: "Sachsen" },
    };
    const initial: DatasetConnection = {
      processId: "fetch_data",
      params: {
        source: "osm",
        feature_type: "lines",
        overture_type: "places",
        area,
        match_mode: "all",
        tag_filters: [{ key: "highway", values: ["primary"] }],
      },
      summary: "OSM lines",
      geometryType: "line",
      fields: [],
      areaChoice,
    };
    const onUse = vi.fn();
    const user = userEvent.setup();
    render(<AddLayerDialog source="connect" workflow={{ initial, onUse }} onClose={vi.fn()} />);

    expect(attribute("button", /^fetch_features_source_osm /, "aria-current")).toBe("true");
    expect(attribute("button", "fetch_features_geometry_line", "aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: "fetch_features_tag" }).textContent).toBe("highway");
    // Values show as chips in the row.
    expect(screen.getByRole("button", { name: "primary" })).toBeInTheDocument();
    // Both regions, as the one piece they were picked in.
    expect(screen.getByRole("button", { name: /filter_panel.area_regions/ })).toBeInTheDocument();

    await waitFor(() => expect(useButton().disabled).toBe(false));
    await user.click(useButton());
    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    expect(onUse.mock.calls[0][0]).toMatchObject({ params: { area }, areaChoice });
  });

  it("starts on OpenStreetMap and Map view, without OGC services, and panning sets the area", async () => {
    const onUse = vi.fn();
    const user = await openOsm({ onUse });

    expect(screen.getByText("filter_panel.area_view")).toBeInTheDocument();
    expect(screen.getByText("fetch_features_area_view_hint")).toBeInTheDocument();
    expect(draw.target).toEqual({ id: "fetch-features-preview", main: false });
    expect(screen.getByTestId("draw-control")).toBeInTheDocument();
    expect(screen.getByText("fetch_data")).toBeInTheDocument();
    expect(screen.queryByText("connect_service")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^connections_new/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /street_network/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /fetch_features_source_overture/ })).toBeInTheDocument();

    await user.click(screen.getByTestId("pan"));
    await waitFor(() => expect(useButton().disabled).toBe(false));
    await user.click(useButton());
    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    expect(onUse.mock.calls[0][0].areaChoice).toEqual({ kind: "view", bbox: [0.2, 47.62, 3.8, 49.8] });
  });

  const saved = (areaChoice?: DatasetConnection["areaChoice"], area: GeoJSON.Polygon = BAVARIA) =>
    ({
      processId: "fetch_data",
      params: {
        source: "osm",
        feature_type: "points",
        overture_type: "places",
        area,
        match_mode: "all",
        tag_filters: [{ key: "amenity", values: ["school"] }],
      },
      summary: "OSM points",
      geometryType: "point",
      fields: [],
      areaChoice,
    }) as DatasetConnection;

  const reopen = (initial: DatasetConnection) => {
    const onUse = vi.fn();
    render(<AddLayerDialog source="connect" workflow={{ initial, onUse }} onClose={vi.fn()} />);
    return onUse;
  };

  it("fetches the box the map shows after another piece replaced the map view and the map moved", async () => {
    const onUse = vi.fn();
    const user = await openOsm({ onUse });
    await pickBayern(user);
    expect(screen.queryByText("filter_panel.area_view")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("pan"));
    await addToArea(user, "view");
    expect(screen.queryByRole("button", { name: /Bayern/ })).not.toBeInTheDocument();
    await waitFor(() => expect(useButton().disabled).toBe(false));
    await user.click(useButton());
    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    expect(onUse.mock.calls[0][0].areaChoice).toEqual({ kind: "view", bbox: [0.2, 47.62, 3.8, 49.8] });
  });

  it("does not take the starting view as an area until the map is moved", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await new Promise((resolve) => setTimeout(resolve, 600));

    expect(getMirrorSize).not.toHaveBeenCalled();
    expect(useButton().disabled).toBe(true);
    expect(screen.queryByText("fetch_features_filters_paused")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("pan"));
    await waitFor(() => expect(getMirrorSize).toHaveBeenCalled());
  });

  it("frames the map on a reopened point, and draws the saved area once", async () => {
    reopen(saved({ kind: "point", lng: 20, lat: 40, km: 5 }));
    const view = mapProps.opened[0] as { bounds: number[] };
    expect(view.bounds[0]).toBeLessThanOrEqual(20);
    expect(view.bounds[2]).toBeGreaterThanOrEqual(20);
    expect(view.bounds[1]).toBeGreaterThan(39);

    cleanup();
    reopen(saved());
    expect(screen.getAllByTestId("source-spatial-draft")).toHaveLength(1);
  });

  it("saves a reopened map view as the map view it was", async () => {
    const view = { kind: "view" as const, bbox: [0.2, 47.62, 3.8, 49.8] as [number, number, number, number] };
    const onUse = reopen(saved(view));
    await waitFor(() => expect(useButton().disabled).toBe(false));
    await userEvent.setup().click(useButton());
    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    expect(onUse.mock.calls[0][0].areaChoice).toEqual(view);
  });

  it("lets filters be deleted while the area is too large", async () => {
    vi.mocked(getMirrorSize).mockResolvedValue({
      estimate: 9e9,
      tooLarge: true,
      filtersCanFit: false,
    } as never);
    reopen(saved({ kind: "point", lng: 11, lat: 48, km: 5 }));
    await waitFor(() => expect(screen.getByText("fetch_features_filters_paused")).toBeInTheDocument());

    expect(
      (screen.getByRole("button", { name: "fetch_features_remove_filter" }) as HTMLButtonElement).disabled
    ).toBe(false);
    expect((screen.getByRole("button", { name: "fetch_features_tag" }) as HTMLButtonElement).disabled).toBe(
      false
    );
  });

  it("offers no second empty filter row until the first has a tag", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByTestId("pan"));
    const addFilter = () =>
      screen.getByRole("button", { name: "fetch_features_add_filter" }) as HTMLButtonElement;
    expect(addFilter().disabled).toBe(false);
    await user.click(addFilter());
    expect(addFilter().disabled).toBe(true);
  });

  it("adds a filter row: a key from the area's list, then its values", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    // The lists are read for an area; panning makes the map view one.
    await user.click(screen.getByTestId("pan"));
    await addFilter(user, "amenity", ["school", "kindergarten"]);
    expect(screen.getByRole("button", { name: "fetch_features_tag" }).textContent).toBe("amenity");
    expect(screen.getByRole("button", { name: "fetch_features_switch_to" }).textContent).toBe(
      "fetch_features_filter_is"
    );
    expect(screen.getByRole("button", { name: "school" })).toBeInTheDocument();
    // The rest as "+N", named by its tooltip listing every value.
    expect(screen.getByRole("button", { name: "school, kindergarten" }).textContent).toBe("+1");
    // Keys already filtered on are not offered again.
    await user.click(screen.getByRole("button", { name: "fetch_features_add_filter" }));
    const list = (await screen.findByText("shop")).closest('[role="dialog"]') as HTMLElement;
    expect(within(list).queryByText("amenity")).toBeNull();
  });

  it("edits a row: is not, no value, and removes it", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByTestId("pan"));
    await addFilter(user, "amenity", ["school"]);

    await user.click(screen.getByRole("button", { name: "fetch_features_switch_to" }));
    expect(screen.getByRole("button", { name: "fetch_features_switch_to" }).textContent).toBe(
      "fetch_features_filter_is_not"
    );

    await user.click(screen.getByRole("button", { name: "fetch_features_values" }));
    await user.click(await screen.findByRole("checkbox", { name: "fetch_features_no_value" }));
    await user.click(screen.getByRole("button", { name: "done" }));
    expect(screen.getByRole("button", { name: "fetch_features_switch_to" }).textContent).toBe(
      "fetch_features_filter_is_not_set"
    );
    expect(screen.getByRole("button", { name: "fetch_features_values" }).textContent).toBe("");

    await user.click(screen.getByRole("button", { name: "fetch_features_values" }));
    await user.click(await screen.findByRole("checkbox", { name: "fetch_features_any_value" }));
    await user.click(screen.getByRole("button", { name: "done" }));
    expect(screen.getByRole("button", { name: "fetch_features_switch_to" }).textContent).toBe(
      "fetch_features_filter_is_set"
    );

    await user.click(screen.getByRole("button", { name: "fetch_features_remove_filter" }));
    expect(screen.queryByRole("button", { name: "fetch_features_tag" })).not.toBeInTheDocument();
    expect(screen.getByText("fetch_features_no_filters")).toBeInTheDocument();
  });

  it("flips a row's condition with its token, and marks an exclusion", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByRole("button", { name: "fetch_features_pick_schools" }));
    const token = () => screen.getByRole("button", { name: "fetch_features_switch_to" });
    expect(token().textContent).toBe("fetch_features_filter_is");
    expect(token().closest("[data-negative]")).toBeNull();

    await user.click(token());
    expect(token().textContent).toBe("fetch_features_filter_is_not");
    expect(token().closest("[data-negative]")).not.toBeNull();
    // The condition reaches the tool: the SQL written from the rows says it too.
    await user.click(screen.getByRole("button", { name: "SQL" }));
    expect((screen.getByLabelText("fetch_features_sql_condition") as HTMLTextAreaElement).value).toBe(
      "(tags['amenity'] IS NULL OR tags['amenity'] NOT IN ('school'))"
    );
  });

  it("places a point on the preview: a circle with its radius, the map framed on it", async () => {
    const onUse = vi.fn();
    const user = await openOsm({ onUse });
    await addToArea(user, "point");
    expect(draw.start).toHaveBeenCalledWith("point");
    expect(screen.getByText("fetch_features_area_pick_on_map")).toBeInTheDocument();
    expect(mapProps.cursor).toBe("crosshair");

    mapProps.fitBounds.mockClear();
    act(() => draw.done?.({ shape: "point", at: [11, 48] }));
    // The map view gave way to the circle, and the map moved to it.
    expect(screen.queryByText("filter_panel.area_view")).not.toBeInTheDocument();
    expect(screen.getByText("filter_panel.area_shape_circle")).toBeInTheDocument();
    expect(mapProps.cursor).toBeUndefined();
    expect(mapProps.fitBounds).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByRole("slider"), { target: { value: 5 } });
    // A new radius moves nothing.
    expect(mapProps.fitBounds).toHaveBeenCalledTimes(1);

    await waitFor(() => expect(useButton().disabled).toBe(false), { timeout: 3000 });
    await user.click(useButton());
    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    expect(onUse.mock.calls[0][0].areaChoice).toEqual({ kind: "point", lng: 11, lat: 48, km: 5 });
  });

  it("adds several pieces to one area, and sends them together", async () => {
    const onUse = vi.fn();
    const user = await openOsm({ onUse });
    await pickBayern(user);
    await addToArea(user, "polygon");
    expect(draw.start).toHaveBeenCalledWith("polygon");
    act(() => draw.done?.({ shape: "polygon", polygons: [SAXONY.coordinates] }));

    await waitFor(() => expect(useButton().disabled).toBe(false), { timeout: 3000 });
    await user.click(useButton());
    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    const connection = onUse.mock.calls[0][0] as DatasetConnection;
    expect(connection.params.area).toEqual({
      type: "MultiPolygon",
      coordinates: [BAVARIA.coordinates, SAXONY.coordinates],
    });
    expect(connection.areaChoice).toEqual({
      kind: "pieces",
      pieces: [
        { kind: "region", nutsIds: ["DE2"], names: { DE2: "Bayern" } },
        { kind: "polygon", ring: SAXONY.coordinates[0].slice(0, -1) },
      ],
    });
  });

  it("edits a drawn polygon on the preview: drawn by the tool alone meanwhile, the map kept still, the edit fetched", async () => {
    const onUse = vi.fn();
    const user = await openOsm({ onUse });
    await addToArea(user, "polygon");
    act(() => draw.done?.({ shape: "polygon", polygons: [SAXONY.coordinates] }));
    const drawn = () =>
      (mapProps.sources["spatial-draft"]?.features ?? []).map((feature) => feature.geometry);
    expect(drawn()).toEqual([SAXONY]);

    mapProps.fitBounds.mockClear();
    await user.click(screen.getByRole("button", { name: "filter_panel.area_edit_piece" }));
    expect(draw.edit).toHaveBeenCalledExactlyOnceWith([SAXONY.coordinates]);
    expect(screen.getByText("filter_panel.area_editing")).toBeInTheDocument();
    // The tool draws the corners: no second outline under them, and no crosshair over them.
    expect(drawn()).toEqual([]);
    expect(mapProps.cursor).toBeUndefined();

    const moved: GeoJSON.Polygon = {
      type: "Polygon",
      coordinates: [
        [
          [12, 50],
          [14.5, 50],
          [14, 51.5],
          [12, 51],
          [12, 50],
        ],
      ],
    };
    act(() => draw.edited?.([moved.coordinates]));
    expect(drawn()).toEqual([moved]);
    expect(mapProps.fitBounds).not.toHaveBeenCalled();

    await waitFor(() => expect(useButton().disabled).toBe(false), { timeout: 3000 });
    await user.click(useButton());
    await waitFor(() => expect(onUse).toHaveBeenCalledTimes(1));
    expect(onUse.mock.calls[0][0].areaChoice).toEqual({
      kind: "polygon",
      ring: moved.coordinates[0].slice(0, -1),
    });
  });

  it("turns a quick pick into a filter row and back", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    const schools = screen.getByRole("button", { name: "fetch_features_pick_schools" });
    await user.click(schools);
    expect(schools.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("amenity")).toBeInTheDocument();
    expect(screen.getByText("school")).toBeInTheDocument();

    // A second pick on the same key joins the same row.
    await user.click(screen.getByRole("button", { name: "fetch_features_pick_kindergartens" }));
    expect(screen.getAllByText("amenity")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "school" })).toBeInTheDocument();
    // The rest as "+N", named by its tooltip listing every value.
    expect(screen.getByRole("button", { name: "school, kindergarten" }).textContent).toBe("+1");

    await user.click(schools);
    expect(schools.getAttribute("aria-pressed")).toBe("false");
    expect(screen.getByText("kindergarten")).toBeInTheDocument();
  });

  it("writes the rows as SQL, and goes back to the same rows when the SQL is unchanged", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByRole("button", { name: "fetch_features_pick_schools" }));
    await user.click(screen.getByRole("button", { name: "SQL" }));
    const condition = screen.getByLabelText("fetch_features_sql_condition") as HTMLTextAreaElement;
    expect(condition.value).toBe("tags['amenity'] IN ('school')");
    // Quick picks build filters, so they wait while a condition is written.
    expect(screen.queryByRole("button", { name: "fetch_features_pick_schools" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "fetch_features_mode_filters" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("amenity")).toBeInTheDocument();
  });

  it("asks before an edited SQL condition gives way to the rows", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByRole("button", { name: "fetch_features_pick_schools" }));
    await user.click(screen.getByRole("button", { name: "SQL" }));
    await user.type(screen.getByLabelText("fetch_features_sql_condition"), " AND true");

    await user.click(screen.getByRole("button", { name: "fetch_features_mode_filters" }));
    expect(screen.getByRole("alert").textContent).toContain("fetch_features_sql_edited_note");
    await user.click(screen.getByRole("button", { name: "fetch_features_keep_sql" }));
    expect((screen.getByLabelText("fetch_features_sql_condition") as HTMLTextAreaElement).value).toContain(
      " AND true"
    );

    await user.click(screen.getByRole("button", { name: "fetch_features_mode_filters" }));
    await user.click(screen.getByRole("button", { name: "fetch_features_use_filters" }));
    expect(screen.queryByLabelText("fetch_features_sql_condition")).not.toBeInTheDocument();
    expect(screen.getByText("amenity")).toBeInTheDocument();
  });

  it("asks only for the size when the map moves and no list is open", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByRole("button", { name: "fetch_features_pick_schools" }));
    vi.mocked(getMirrorSize).mockClear();
    vi.mocked(getMirrorValues).mockClear();
    await user.click(screen.getByTestId("pan"));
    await waitFor(() => expect(getMirrorSize).toHaveBeenCalledTimes(1), { timeout: 3000 });
    await new Promise((resolve) => setTimeout(resolve, 900));
    expect(getMirrorValues).not.toHaveBeenCalled();
  });

  it("stays neutral until the size of a large area is known, then says it is too large", async () => {
    // The size check answers late; the lists answer at once with a small, capped number.
    let answer: (value: unknown) => void = () => undefined;
    vi.mocked(getMirrorSize).mockImplementation(() => new Promise((resolve) => (answer = resolve)) as never);
    vi.mocked(getMirrorValues).mockResolvedValue({ values: [], estimate: 120, complete: true } as never);
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByTestId("pan"));
    await waitFor(() => expect(getMirrorSize).toHaveBeenCalled(), { timeout: 3000 });

    // Before the answer: no count, no warning, and the button waits.
    expect(screen.queryByText(/^fetch_features_estimate$/)).not.toBeInTheDocument();
    expect(screen.queryByText("fetch_features_area_too_large")).not.toBeInTheDocument();
    expect(screen.getByText("fetch_features_estimate_counting")).toBeInTheDocument();
    expect(useButton().disabled).toBe(true);

    // The box and the estimate are neutral too: no green before the first answer.
    expect(screen.getByTestId("view-box").getAttribute("data-size-state")).toBe("unknown");
    expect(screen.getByRole("status", { name: "" }).getAttribute("data-size-state")).toBe("unknown");

    answer({ estimate: 9_000_000, tooLarge: true, filtersCanFit: false });
    expect(await screen.findByText(/fetch_features_too_large_hint/)).toBeInTheDocument();
    expect(useButton().disabled).toBe(true);
  });

  it("turns the box and the estimate to warning together for more than a million unnarrowed features", async () => {
    vi.mocked(getMirrorSize).mockResolvedValue({ estimate: 1_500_000, tooLarge: false } as never);
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByTestId("pan"));
    await waitFor(
      () => expect(screen.getByTestId("view-box").getAttribute("data-size-state")).toBe("too_big"),
      {
        timeout: 3000,
      }
    );
    expect(
      screen
        .getByText(/fetch_features_estimate_over/)
        .closest("[data-size-state]")
        ?.getAttribute("data-size-state")
    ).toBe("too_big");
    // A second large move keeps the state while its size is on its way.
    await user.click(screen.getByTestId("pan"));
    expect(screen.getByTestId("view-box").getAttribute("data-size-state")).toBe("too_big");
  });

  it("says more than the limit instead of a count past it", async () => {
    vi.mocked(getMirrorSize).mockResolvedValue({ estimate: 2_500_000, tooLarge: false } as never);
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByTestId("pan"));
    expect(
      await screen.findByText(/fetch_features_estimate_over/, {}, { timeout: 3000 })
    ).toBeInTheDocument();
  });

  it("shows a sample of the features with their columns, and the columns under details", async () => {
    vi.mocked(getMirrorSample).mockResolvedValue({
      columns: [
        { name: "name", type: "VARCHAR" },
        { name: "amenity", type: "VARCHAR" },
      ],
      rows: [["Grundschule am Park", "school"]],
    });
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByTestId("pan"));
    await user.click(screen.getByRole("tab", { name: "fetch_features_tab_table" }));
    expect(await screen.findByText("Grundschule am Park", {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "amenity" })).toBeInTheDocument();
    expect(vi.mocked(getMirrorSample).mock.calls[0][2]).toBe("osm");

    await user.click(screen.getByRole("tab", { name: "fetch_features_tab_details" }));
    expect(await screen.findByText("amenity", {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it("asks for an area before a sample", async () => {
    const user = await openOsm({ onUse: vi.fn() });
    await user.click(screen.getByRole("tab", { name: "fetch_features_tab_table" }));
    expect(screen.getByText("fetch_features_choose_area_first")).toBeInTheDocument();
    expect(getMirrorSample).not.toHaveBeenCalled();
  });
});
