import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Job } from "@/lib/api/processes";
import { claimJobAnnouncement } from "@/lib/utils/jobAnnouncement";

import JobsPopper from "@/components/jobs/JobsPopper";

const { useJobsMock, toastMock } = vi.hoisted(() => ({
  useJobsMock: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn(), dismiss: vi.fn() },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, vars?: Record<string, unknown>) => (vars ? `${key}:${JSON.stringify(vars)}` : key),
  }),
}));
vi.mock("react-toastify", () => ({ toast: toastMock }));
vi.mock("@/lib/api/processes", () => ({
  useJobs: () => useJobsMock(),
  dismissJob: vi.fn(),
}));

const exportJob = (status: Job["status"]): Job =>
  ({
    jobID: "job-1",
    processID: "layer_export",
    status,
    result:
      status === "successful"
        ? { download_url: "https://s3.example/export.zip", file_name: "export.zip" }
        : undefined,
  }) as unknown as Job;

const setJobs = (jobs: Job[]) => useJobsMock.mockReturnValue({ jobs: { jobs }, mutate: vi.fn() });

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("JobsPopper auto-download", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
    fetchMock.mockResolvedValue({ ok: true, blob: async () => new Blob(["zip"]) });
    vi.stubGlobal("fetch", fetchMock);
    URL.createObjectURL = vi.fn(() => "blob:export");
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("downloads an export that finishes while the tab is open", async () => {
    setJobs([exportJob("running")]);
    const { rerender } = render(<JobsPopper />);

    setJobs([exportJob("successful")]);
    rerender(<JobsPopper />);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("https://s3.example/export.zip"));
    expect(toastMock.success).toHaveBeenCalledTimes(1);
  });

  it("opens a link signed to be saved as a file in a hidden frame, not in place of the app", async () => {
    const url = "https://s3.example/feed.zip?response-content-disposition=attachment&X-Amz-Signature=x";
    const job = (status: Job["status"]) =>
      ({
        ...exportJob(status),
        processID: "bundle_export",
        result: status === "successful" ? { download_url: url, file_name: "feed_gtfs.zip" } : undefined,
      }) as unknown as Job;
    fetchMock.mockResolvedValue({ ok: true, status: 206 });
    setJobs([job("running")]);
    const { rerender } = render(<JobsPopper />);

    setJobs([job("successful")]);
    rerender(<JobsPopper />);

    await waitFor(() => expect(document.querySelector("iframe")?.getAttribute("src")).toBe(url));
    // Only its first byte was asked for, to see that it answers.
    expect(fetchMock).toHaveBeenCalledWith(url, { headers: { Range: "bytes=0-0" } });
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    document.querySelector("iframe")?.remove();
  });

  it("says a link that answers with an error failed, and opens nothing", async () => {
    const url = "https://s3.example/gone.zip?response-content-disposition=attachment&X-Amz-Signature=x";
    const job = (status: Job["status"]) =>
      ({
        ...exportJob(status),
        processID: "bundle_export",
        result: status === "successful" ? { download_url: url, file_name: "gone.zip" } : undefined,
      }) as unknown as Job;
    fetchMock.mockResolvedValue({ ok: false, status: 404 });
    setJobs([job("running")]);
    const { rerender } = render(<JobsPopper />);

    setJobs([job("successful")]);
    rerender(<JobsPopper />);

    await waitFor(() => expect(toastMock.error).toHaveBeenCalled());
    expect(document.querySelector("iframe")).toBeNull();
  });

  it("offers no download once the link has expired, and says why", async () => {
    // Signed a year ago for a day: the tray lists jobs for longer than that.
    const expired = "https://s3.example/feed.zip?X-Amz-Date=20251130T120000Z&X-Amz-Expires=86400";
    setJobs([
      {
        ...exportJob("successful"),
        created: "2025-11-30T12:00:00Z",
        result: { download_url: expired, file_name: "feed.zip" },
      } as unknown as Job,
    ]);
    render(<JobsPopper />);
    fireEvent.click(screen.getByRole("button"));

    const download = await screen.findByLabelText("download_link_expired");
    expect(download.querySelector("button")?.disabled ?? (download as HTMLButtonElement).disabled).toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("stays quiet when another tab already announced the export", async () => {
    setJobs([exportJob("running")]);
    const { rerender } = render(<JobsPopper />);

    await claimJobAnnouncement("job-1");
    setJobs([exportJob("successful")]);
    rerender(<JobsPopper />);
    await flush();

    expect(fetchMock).not.toHaveBeenCalled();
    expect(toastMock.success).not.toHaveBeenCalled();
  });
});

describe("JobsPopper template copies", () => {
  const copyJob = (status: Job["status"]): Job =>
    ({
      jobID: "copy-1",
      processID: "layer_copy",
      status,
      created: "2026-10-10T21:00:00Z",
      message: status === "failed" ? "Layer does not exist" : undefined,
      inputs: { layer_name: "Vorhaben (Eingabe)", layer_project_ids: [748] },
    }) as unknown as Job;

  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
  });

  it.each(["running", "failed"] as const)(
    "names a %s copy after its dataset, and keeps it in the tray",
    async (status) => {
      setJobs([copyJob(status)]);
      render(<JobsPopper />);

      fireEvent.click(screen.getByRole("button"));

      const label = `layer_copy_named:${JSON.stringify({ name: "Vorhaben (Eingabe)" })}`;
      await waitFor(() => expect(screen.getByText(new RegExp(escape(label)))).toBeInTheDocument());
    }
  );
});

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
