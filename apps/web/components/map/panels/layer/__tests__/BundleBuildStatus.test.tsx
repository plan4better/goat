import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { SWRConfig } from "swr";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { BundleArtifact, BundleRead } from "@/lib/api/bundles";

import BundleBuildStatus from "@/components/map/panels/layer/BundleBuildStatus";

const { useBundleMock, reloadMock, trackMock, jobsMock } = vi.hoisted(() => ({
  useBundleMock: vi.fn(),
  reloadMock: vi.fn(),
  trackMock: vi.fn(),
  jobsMock: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, vars?: Record<string, unknown>) => (vars ? `${key}:${vars.artifacts}` : key),
    i18n: { exists: () => false },
  }),
}));
vi.mock("@/lib/api/bundles", () => ({
  useBundle: (...args: unknown[]) => useBundleMock(...args),
  bundleBuildJobKey: (id: string) => `bundle-build-job/${id}`,
  trackBundleBuild: (...args: unknown[]) => trackMock(...args),
}));
vi.mock("@/lib/api/processes", () => ({ useJobs: () => ({ jobs: { jobs: jobsMock() } }) }));

const withArtifacts = (...artifacts: Pick<BundleArtifact, "kind" | "state">[]) =>
  useBundleMock.mockReturnValue({
    bundle: { id: "b1", artifacts } as unknown as BundleRead,
    mutate: reloadMock,
  });

/** Its own SWR cache per test; `buildJobId` is what an Update click leaves. */
const renderStatus = (buildJobId?: string, onOpen?: () => void) => {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <SWRConfig
      value={{
        provider: () => new Map(),
        dedupingInterval: 0,
        fallback: buildJobId ? { "bundle-build-job/b1": buildJobId } : {},
      }}>
      {children}
    </SWRConfig>
  );
  return render(<BundleBuildStatus bundleId="b1" onOpen={onOpen} />, { wrapper });
};

describe("BundleBuildStatus", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useBundleMock.mockReset();
    jobsMock.mockReturnValue([]);
  });

  it("shows a spinner naming what is building", () => {
    withArtifacts(
      { kind: "pt_network_graph", state: "building" },
      { kind: "pt_network_linkage", state: "failed" }
    );
    renderStatus();
    expect(screen.getByLabelText("bundle_build_running:pt_network_graph")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toBeInTheDocument();
  });

  it("opens the bundle's properties when the spinner or the warning is clicked", () => {
    const onOpen = vi.fn();
    withArtifacts({ kind: "pt_network_graph", state: "building" });
    const { unmount } = renderStatus(undefined, onOpen);
    fireEvent.click(screen.getByRole("button"));
    unmount();

    withArtifacts({ kind: "pt_network_linkage", state: "failed" });
    renderStatus(undefined, onOpen);
    fireEvent.click(screen.getByRole("button"));
    expect(onOpen).toHaveBeenCalledTimes(2);
  });

  it("warns, naming what failed, once nothing is building", () => {
    withArtifacts(
      { kind: "pt_network_graph", state: "ready" },
      { kind: "pt_network_linkage", state: "failed" }
    );
    renderStatus();
    expect(screen.getByLabelText("bundle_build_failed:pt_network_linkage")).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("shows nothing once every artifact is built", () => {
    withArtifacts({ kind: "street_network_graph", state: "ready" });
    const { container } = renderStatus();
    expect(container).toBeEmptyDOMElement();
  });

  it("shows a build its Update queued as building while the job runs", async () => {
    withArtifacts(
      { kind: "pt_network_graph", state: "failed" },
      { kind: "pt_network_linkage", state: "failed" }
    );
    jobsMock.mockReturnValue([{ jobID: "job-1", status: "accepted" }]);
    renderStatus("job-1");

    expect(
      screen.getByLabelText("bundle_build_running:pt_network_graph, pt_network_linkage")
    ).toBeInTheDocument();
    expect(trackMock).not.toHaveBeenCalled();
  });

  it("forgets the job and reads the bundle again once it has ended", async () => {
    withArtifacts({ kind: "pt_network_graph", state: "failed" });
    jobsMock.mockReturnValue([{ jobID: "job-1", status: "successful" }]);
    renderStatus("job-1");

    await waitFor(() => expect(trackMock).toHaveBeenCalledWith("b1", null));
    expect(reloadMock).toHaveBeenCalled();
  });

  it("polls quickly while building and slowly otherwise", () => {
    withArtifacts({ kind: "street_network_graph", state: "ready" });
    renderStatus();
    const { refreshInterval } = useBundleMock.mock.calls[0][1];
    expect(refreshInterval({ artifacts: [{ state: "building" }] })).toBe(4000);
    expect(refreshInterval({ artifacts: [{ state: "failed" }] })).toBe(30000);
  });
});
