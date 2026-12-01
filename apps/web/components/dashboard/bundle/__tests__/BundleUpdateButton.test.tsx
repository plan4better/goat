import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { BundleRead } from "@/lib/api/bundles";

import BundleUpdateButton from "@/components/dashboard/bundle/BundleUpdateButton";

const { rebuildMock, mutateJobsMock, trackMock, dispatchMock, toastMock } = vi.hoisted(() => ({
  rebuildMock: vi.fn(),
  mutateJobsMock: vi.fn(),
  trackMock: vi.fn(),
  dispatchMock: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("react-toastify", () => ({ toast: toastMock }));
vi.mock("@/lib/api/bundleEdits", () => ({
  rebuildBundleArtifact: (...args: unknown[]) => rebuildMock(...args),
}));
vi.mock("@/lib/api/processes", () => ({ refreshJobLists: (...args: unknown[]) => mutateJobsMock(...args) }));
vi.mock("@/lib/api/bundles", () => ({ trackBundleBuild: (...args: unknown[]) => trackMock(...args) }));
vi.mock("@/hooks/store/ContextHooks", () => ({
  useAppDispatch: () => dispatchMock,
  useAppSelector: () => [],
}));

const failedBundle = {
  id: "b1",
  status: "ready",
  artifacts_from_layers: true,
  artifacts: [{ kind: "pt_network_graph", state: "failed", build_status: "failed" }],
} as unknown as BundleRead;

describe("BundleUpdateButton", () => {
  beforeEach(() => vi.clearAllMocks());

  it("says the rebuild started once it has, even if the jobs list cannot be refreshed", async () => {
    rebuildMock.mockResolvedValue({ jobID: "job-1" });
    mutateJobsMock.mockRejectedValue(new Error("offline"));
    render(<BundleUpdateButton bundle={failedBundle} />);

    fireEvent.click(screen.getByRole("button", { name: "update_bundle" }));

    await waitFor(() => expect(toastMock.success).toHaveBeenCalledWith("bundle_update_started"));
    expect(toastMock.error).not.toHaveBeenCalled();
    expect(trackMock).toHaveBeenCalledWith("b1", "job-1");
    expect(dispatchMock).toHaveBeenCalled();
  });

  it("says the rebuild did not start when it could not be queued", async () => {
    rebuildMock.mockRejectedValue(new Error("refused"));
    render(<BundleUpdateButton bundle={failedBundle} />);

    fireEvent.click(screen.getByRole("button", { name: "update_bundle" }));

    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith("bundle_update_failed_to_start"));
    expect(toastMock.success).not.toHaveBeenCalled();
    expect(trackMock).not.toHaveBeenCalled();
  });
});
