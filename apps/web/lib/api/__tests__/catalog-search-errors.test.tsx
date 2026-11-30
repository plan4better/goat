import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { SWRConfig } from "swr";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { catalogErrorMessage, useCatalogDatasetPages, useCatalogDatasets } from "@/lib/api/catalog";

/**
 * A catalog search that fails (a 400 over a request ceiling, a 503 out of
 * memory) is not answered with the previous filters' results, and a refused one
 * is not asked again unchanged.
 */

const { fetcherMock } = vi.hoisted(() => ({ fetcherMock: vi.fn() }));
vi.mock("@/lib/api/fetcher", () => ({ fetcher: fetcherMock, apiRequestAuth: vi.fn() }));
vi.mock("@/lib/constants", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/constants")>()),
  CATALOG_BASE_URL: "http://catalog.test/stac",
}));

// A cache of its own per test, no deduping, and quick retries.
const wrapper = ({ children }: { children: ReactNode }) => (
  <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0, errorRetryInterval: 10 }}>
    {children}
  </SWRConfig>
);

/** The fetcher's error for a response that is not ok (`lib/api/fetcher.ts`). */
const refused = (status: number, description?: string) =>
  Object.assign(new Error("An error occurred while fetching the data."), {
    status,
    info: description ? { code: status, description } : undefined,
  });

const answer = (ids: string[]) => ({
  type: "FeatureCollection",
  collections: ids.map((id) => ({ id })),
  numberMatched: ids.length,
  links: [],
});

const TOO_MANY = "A search takes at most 100 NUTS regions; this one has 101.";

/** Answers by the `nuts` of the request: `bad` fails with `status`, anything else matches. */
const byRegion = (status = 400) =>
  fetcherMock.mockImplementation(async (url: string) => {
    const nuts = new URL(url, "http://base.test").searchParams.get("nuts");
    if (nuts === "bad") throw refused(status, status === 400 ? TOO_MANY : undefined);
    return answer(nuts === "DE2" ? ["bavaria"] : ["a", "b"]);
  });

const calls = (nuts: string) =>
  fetcherMock.mock.calls.filter(
    ([url]) => new URL(url as string, "http://base.test").searchParams.get("nuts") === nuts
  ).length;

beforeEach(() => fetcherMock.mockReset());

describe("catalogErrorMessage", () => {
  it("reads the catalog's description, else core's detail, else nothing", () => {
    expect(catalogErrorMessage(refused(400, TOO_MANY))).toBe(TOO_MANY);
    expect(catalogErrorMessage(Object.assign(new Error("x"), { status: 400, info: { detail: "no" } }))).toBe(
      "no"
    );
    expect(catalogErrorMessage(refused(502))).toBeUndefined();
  });
});

describe.each([
  [
    "useCatalogDatasets",
    (nuts: string) => {
      const result = useCatalogDatasets({ nuts });
      return { ids: result.datasets.map((d) => d.id), total: result.total, error: result.isError };
    },
  ],
  [
    "useCatalogDatasetPages",
    (nuts: string) => {
      const result = useCatalogDatasetPages({ nuts }, { pageSize: 20 });
      return { ids: result.datasets.map((d) => d.id), total: result.total, error: result.isError };
    },
  ],
])("%s", (_name, useSearch) => {
  it("drops the previous results on a refused search, does not ask it again, and shows a later answer", async () => {
    byRegion();
    const { result, rerender } = renderHook(({ nuts }) => useSearch(nuts), {
      wrapper,
      initialProps: { nuts: "DE1" },
    });
    await waitFor(() => expect(result.current.ids).toEqual(["a", "b"]));

    rerender({ nuts: "bad" });
    await waitFor(() => expect(result.current.error).toBeTruthy());
    expect(result.current.ids).toEqual([]);
    expect(result.current.total).toBeUndefined();
    expect(catalogErrorMessage(result.current.error)).toBe(TOO_MANY);
    // Retries come every 10 ms here: a refused search is asked once.
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(calls("bad")).toBe(1);

    rerender({ nuts: "DE2" });
    await waitFor(() => expect(result.current.ids).toEqual(["bavaria"]));
    expect(result.current.error).toBeUndefined();
  });

  it("retries a server error", async () => {
    byRegion(503);
    renderHook(() => useSearch("bad"), { wrapper });
    await waitFor(() => expect(calls("bad")).toBeGreaterThan(1));
  });
});

describe("useCatalogDatasetPages, page by page", () => {
  /** Two pages of two for DE1, the second failing with `status` when given. */
  const paged = (status?: number) =>
    fetcherMock.mockImplementation(async (url: string) => {
      const query = new URL(url, "http://base.test").searchParams;
      if (query.get("nuts") === "bad") throw refused(400, TOO_MANY);
      const offset = Number(query.get("offset"));
      if (offset > 0 && status) throw refused(status, status === 400 ? TOO_MANY : undefined);
      const ids = offset > 0 ? ["c", "d"] : ["a", "b"];
      return { ...answer(ids), numberMatched: 4 };
    });

  const usePages = (nuts: string) => useCatalogDatasetPages({ nuts }, { pageSize: 2 });

  it("is not loading more after a failed first page", async () => {
    paged();
    const { result } = renderHook(() => usePages("bad"), { wrapper });
    await waitFor(() => expect(result.current.isError).toBeTruthy());
    expect(result.current.datasets).toEqual([]);
    expect(result.current.isLoadingMore).toBe(false);
    expect(result.current.hasMore).toBe(false);
  });

  it.each([400, 503])("keeps the pages on screen when a further page fails with %s", async (status) => {
    paged(status);
    const { result } = renderHook(() => usePages("DE1"), { wrapper });
    await waitFor(() => expect(result.current.datasets.map((d) => d.id)).toEqual(["a", "b"]));

    act(() => {
      result.current.loadMore();
    });
    await waitFor(() => expect(result.current.isError).toBeTruthy());
    expect(result.current.datasets.map((d) => d.id)).toEqual(["a", "b"]);
    expect(result.current.total).toBe(4);
    expect(result.current.isLoadingMore).toBe(false);
    // Not asked for again by scrolling: the error stands under the rows.
    expect(result.current.hasMore).toBe(false);
  });

  it("drops every page of the previous filters when the next search fails", async () => {
    paged();
    const { result, rerender } = renderHook(({ nuts }) => usePages(nuts), {
      wrapper,
      initialProps: { nuts: "DE1" },
    });
    await waitFor(() => expect(result.current.datasets).toHaveLength(2));
    act(() => {
      result.current.loadMore();
    });
    await waitFor(() => expect(result.current.datasets.map((d) => d.id)).toEqual(["a", "b", "c", "d"]));

    rerender({ nuts: "bad" });
    await waitFor(() => expect(result.current.isError).toBeTruthy());
    expect(result.current.datasets).toEqual([]);
    expect(result.current.total).toBeUndefined();
  });
});
