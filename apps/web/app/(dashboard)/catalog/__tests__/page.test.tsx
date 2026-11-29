import { fireEvent, render, screen } from "@testing-library/react";
import { withNuqsTestingAdapter } from "nuqs/adapters/testing";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { TemplateRead, TemplateUseResult } from "@/lib/validations/template";

import CatalogPage from "@/app/(dashboard)/catalog/page";

const { pushMock, useCatalogDatasetsMock, facets } = vi.hoisted(() => ({
  pushMock: vi.fn(),
  useCatalogDatasetsMock: vi.fn(),
  facets: { isError: undefined as unknown },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: pushMock }) }));

vi.mock("@/lib/api/catalog", async (importOriginal) => ({
  catalogErrorMessage: (await importOriginal<typeof import("@/lib/api/catalog")>()).catalogErrorMessage,
  useCatalogAggregations: () => ({ aggregations: [], isLoading: false }),
  useCatalogDatasets: useCatalogDatasetsMock,
}));
vi.mock("@/lib/api/favorites", () => ({
  useFavoriteStars: () => ({ starred: {}, toggleStar: vi.fn() }),
}));
vi.mock("@/hooks/catalog/useCatalogFacetSections", () => ({
  useCatalogFacetSections: () => ({
    sections: [],
    facetLabel: (v: string) => v,
    optionLabel: (v: string) => v,
    isError: facets.isError,
  }),
}));
vi.mock("@/lib/catalog/card", () => ({
  datasetCard: (dataset: { id: string }) => ({ title: dataset.id, href: `/catalog/${dataset.id}` }),
}));
vi.mock("@/components/dashboard/catalog/CatalogCard", () => ({
  default: ({ card }: { card: { title: string } }) => <div>card {card.title}</div>,
}));

// The dataset sidebar/toolbar are the STAC-backed half of the page — kept
// out of scope here so the test can focus on the tab switch itself.
vi.mock("@/components/dashboard/catalog/CatalogFilterPanel", () => ({
  default: () => <div data-testid="filter-panel" />,
}));
vi.mock("@/components/dashboard/catalog/CatalogToolbar", () => ({
  default: () => <div data-testid="catalog-toolbar" />,
}));

const templateBrowserOnUse = vi.fn();
vi.mock("@/components/templates/TemplateBrowser", () => ({
  default: (props: { mode: string; initialSource?: string; onUse: (t: TemplateRead) => void }) => {
    templateBrowserOnUse.mockImplementation(props.onUse);
    return (
      <div data-testid="template-browser" data-mode={props.mode} data-source={props.initialSource ?? ""}>
        <button onClick={() => props.onUse(templateFixture)}>use-template</button>
      </div>
    );
  },
}));

const useTemplateFlowOnDone = vi.fn();
vi.mock("@/components/templates/UseTemplateFlow", () => ({
  default: (props: { onDone: (result: TemplateUseResult) => void }) => {
    useTemplateFlowOnDone.mockImplementation(props.onDone);
    return (
      <div data-testid="use-template-flow">
        <button onClick={() => props.onDone(templateUseResultFixture)}>finish</button>
      </div>
    );
  },
}));

const templateFixture: TemplateRead = {
  datasets_needing_share: [],
  id: "11111111-1111-1111-1111-111111111111",
  name: "Starter",
  description: null,
  categories: [],
  thumbnail_url: null,
  space_id: "22222222-2222-2222-2222-222222222222",
  folder_id: "33333333-3333-3333-3333-333333333333",
  created_by: null,
  payload_kind: "project",
  kinds: ["layout"],
  inputs: [],
  ships_data: false,
  catalog_status: "published",
  source_ref: {},
  my_role: "viewer",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const templateUseResultFixture: TemplateUseResult = {
  project_id: "44444444-4444-4444-4444-444444444444",
  workflow_id: null,
  layout_id: null,
  added_layer_project_ids: [],
  unresolved_inputs: [],
  copy_jobs: [],
};

const renderPage = (searchParams?: string) =>
  render(<CatalogPage />, { wrapper: withNuqsTestingAdapter({ searchParams }) });

describe("CatalogPage — Templates tab", () => {
  beforeEach(() => {
    pushMock.mockReset();
    useCatalogDatasetsMock.mockReset();
    useCatalogDatasetsMock.mockReturnValue({
      datasets: [],
      total: 0,
      isLoading: false,
      isValidating: false,
    });
  });

  it("defaults to the datasets tab, with the dataset grid intact", () => {
    renderPage();

    expect(screen.getByTestId("filter-panel")).toBeInTheDocument();
    expect(screen.getByTestId("catalog-toolbar")).toBeInTheDocument();
    expect(screen.queryByTestId("template-browser")).not.toBeInTheDocument();
  });

  it("switches to the Templates tab, hiding the dataset sidebar/grid", () => {
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: "templates" }));

    // Read off the DOM property rather than a matcher: the repo's ESLint
    // setup reads jest-dom's `toHaveAttribute` as Playwright's (async)
    // matcher of the same name.
    const browser = screen.getByTestId("template-browser");
    expect(browser.getAttribute("data-mode")).toBe("inline");
    // Inline mode is the GOAT shelf by itself, so the tab passes no source
    // of its own and offers nothing that would change it.
    expect(browser.getAttribute("data-source")).toBe("");
    expect(screen.queryByTestId("filter-panel")).not.toBeInTheDocument();
    expect(screen.queryByTestId("catalog-toolbar")).not.toBeInTheDocument();
  });

  it("deep links to ?tab=templates, rendering the browser on first paint", () => {
    renderPage("?tab=templates");

    expect(screen.getByTestId("template-browser")).toBeInTheDocument();
    expect(screen.queryByTestId("filter-panel")).not.toBeInTheDocument();
  });

  it("opens Use template on a pick and navigates to the result on done", () => {
    renderPage("?tab=templates");

    fireEvent.click(screen.getByRole("button", { name: "use-template" }));
    expect(screen.getByTestId("use-template-flow")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "finish" }));
    expect(pushMock).toHaveBeenCalledWith(`/map/${templateUseResultFixture.project_id}`);
    expect(screen.queryByTestId("use-template-flow")).not.toBeInTheDocument();
  });
});

describe("CatalogPage — a failed search", () => {
  /** The fetcher's error for a refused request, with the catalog's `{code, description}` body. */
  const refused = (description?: string) =>
    Object.assign(new Error("x"), {
      status: 400,
      info: description ? { code: 400, description } : undefined,
    });
  const TOO_MANY = "A search takes at most 100 NUTS regions; this one has 101.";
  const rows = { datasets: [{ id: "a" }, { id: "b" }], total: 2, isLoading: false, isValidating: false };

  beforeEach(() => {
    useCatalogDatasetsMock.mockReset();
    facets.isError = undefined;
  });

  it("shows the server's message where the results were, without their rows or count", () => {
    useCatalogDatasetsMock.mockReturnValue({ ...rows, isError: refused(TOO_MANY) });
    renderPage();

    expect(screen.getByText(TOO_MANY)).toBeInTheDocument();
    expect(screen.queryByText(/^card /)).not.toBeInTheDocument();
    expect(screen.queryByText("catalog_result_range")).not.toBeInTheDocument();
    expect(screen.queryByText("no_catalog_dataset_found")).not.toBeInTheDocument();
  });

  it("shows a generic line when the server gave no message", () => {
    useCatalogDatasetsMock.mockReturnValue({ ...rows, isError: refused() });
    renderPage();
    expect(screen.getByText("catalog_search_failed")).toBeInTheDocument();
  });

  it("keeps the results when only the facet counts fail, with their message above them", () => {
    useCatalogDatasetsMock.mockReturnValue(rows);
    facets.isError = refused(TOO_MANY);
    const { unmount } = renderPage();
    expect(screen.getAllByText(/^card /).map((el) => el.textContent)).toEqual(["card a", "card b"]);
    const message = screen.getByText(TOO_MANY);
    expect(
      message.compareDocumentPosition(screen.getByText("card a")) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    unmount();

    facets.isError = refused();
    renderPage();
    expect(screen.getByText("catalog_counts_failed")).toBeInTheDocument();
  });

  it("shows the message once when the search and its counts both fail", () => {
    useCatalogDatasetsMock.mockReturnValue({ ...rows, isError: refused(TOO_MANY) });
    facets.isError = refused(TOO_MANY);
    renderPage();
    expect(screen.getAllByText(TOO_MANY)).toHaveLength(1);
    expect(screen.queryByText(/^card /)).not.toBeInTheDocument();
  });

  it("shows no skeletons next to the message while a failed search is retried", () => {
    useCatalogDatasetsMock.mockReturnValue({
      datasets: [],
      total: undefined,
      isLoading: true,
      isValidating: true,
      isError: Object.assign(new Error("x"), {
        status: 503,
        info: { code: 503, description: "out of memory" },
      }),
    });
    const { container } = renderPage();
    expect(screen.getByText("out of memory")).toBeInTheDocument();
    expect(container.querySelector(".MuiSkeleton-root")).toBeNull();
  });

  it("shows the rows again once a search answers", () => {
    useCatalogDatasetsMock.mockReturnValue({
      ...rows,
      datasets: [],
      total: undefined,
      isError: refused(TOO_MANY),
    });
    const { rerender } = renderPage();
    expect(screen.getByText(TOO_MANY)).toBeInTheDocument();

    useCatalogDatasetsMock.mockReturnValue(rows);
    rerender(<CatalogPage />);
    expect(screen.queryByText(TOO_MANY)).not.toBeInTheDocument();
    expect(screen.getAllByText(/^card /).map((el) => el.textContent)).toEqual(["card a", "card b"]);
  });
});
