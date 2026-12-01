import CancelOutlinedIcon from "@mui/icons-material/CancelOutlined";
import DownloadIcon from "@mui/icons-material/Download";
import { Badge, CircularProgress, IconButton, Tooltip, styled } from "@mui/material";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { type Job, dismissJob, useJobs } from "@/lib/api/processes";
import { claimJobAnnouncement } from "@/lib/utils/jobAnnouncement";
import { jobLabel } from "@/lib/utils/jobLabel";
import { isSignedUrlExpired } from "@/lib/utils/signedUrl";
import { isDownloadJob } from "@/lib/validations/jobs";

import { ArrowPopper as JobStatusMenu } from "@/components/ArrowPoper";
import { HeaderPopoverHeader, HeaderPopoverList } from "@/components/header/HeaderPopover";
import HeaderPopoverPaper, { HEADER_POPOVER_PLACEMENT } from "@/components/header/HeaderPopoverPaper";
import JobProgressItem from "@/components/jobs/JobProgressItem";

const StyledBadge = styled(Badge)(({ theme }) => ({
  "& .MuiBadge-badge": {
    backgroundColor: theme.palette.primary.main,
    color: theme.palette.primary.main,
    boxShadow: `0 0 0 2px ${theme.palette.background.paper}`,
    "&::after": {
      position: "absolute",
      top: 0,
      left: 0,
      width: "100%",
      height: "100%",
      borderRadius: "50%",
      animation: "ripple 1.2s infinite ease-in-out",
      border: "1px solid currentColor",
      content: '""',
    },
  },
  "@keyframes ripple": {
    "0%": {
      transform: "scale(.8)",
      opacity: 1,
    },
    "100%": {
      transform: "scale(2.4)",
      opacity: 0,
    },
  },
}));

export default function JobsPopper() {
  const { t } = useTranslation("common");
  const [open, setOpen] = useState(false);
  const { jobs, mutate } = useJobs({ read: false });
  const [cancellingJobs, setCancellingJobs] = useState<Set<string>>(new Set());

  // Track which export/print jobs have been auto-downloaded to avoid duplicate downloads
  const downloadedJobsRef = useRef<Set<string>>(new Set());
  // Track jobs that were already successful on initial load (don't auto-download these)
  const initialSuccessfulJobsRef = useRef<Set<string> | null>(null);

  /**
   * What the tray is about: jobs the user started.
   *
   * A `hidden` job ran as a side effect of something else — materializing a
   * catalog layer they added, cleaning up after a bundle they removed. The
   * service marks them, so this does not keep its own list. They are reported
   * where they can be identified and acted on: a catalog layer's own row says
   * "Preparing data …" and "Data preparation failed", and re-adding the
   * dataset is the retry. A row here would name neither the layer nor an
   * action — and would appear only for whoever happened to trigger the shared
   * job in the first place.
   */
  const visibleJobs = useMemo(() => jobs?.jobs?.filter((job) => !job.hidden), [jobs?.jobs]);

  // Filter to get running/accepted jobs using OGC status
  const runningJobs = useMemo(() => {
    return visibleJobs?.filter((job) => job.status === "running" || job.status === "accepted");
  }, [visibleJobs]);

  // Handle download for export and print jobs
  const handleDownload = useCallback(
    async (payload: Record<string, unknown> | undefined) => {
      if (!payload) return;
      try {
        const downloadUrl = payload.download_url as string;
        const fileName = (payload.file_name as string) || "export.zip";
        if (!downloadUrl) {
          throw new Error("No download_url in job payload");
        }
        if (isSignedUrlExpired(downloadUrl)) {
          toast.info(t("download_link_expired"));
          return;
        }

        // A link signed to be saved as a file (S3's response-content-disposition)
        // is opened as it is: the browser streams it to disk under the name the
        // link carries, nothing held in memory. A large export, such as a GTFS
        // feed, fails the fetch below otherwise. Opened in a hidden frame, so a
        // link that fails anyway shows its error there rather than in place of
        // the app; asked for its first byte first, so an error it answers with
        // is said here.
        if (new URL(downloadUrl).searchParams.has("response-content-disposition")) {
          const probe = await fetch(downloadUrl, { headers: { Range: "bytes=0-0" } }).catch(() => undefined);
          // No answer at all (a network or CORS refusal) says nothing about the
          // link itself, which the frame may still open.
          if (probe && !probe.ok) throw new Error(`Download link answered ${probe.status}`);
          const frame = document.createElement("iframe");
          frame.style.display = "none";
          frame.src = downloadUrl;
          document.body.appendChild(frame);
          // Long enough for the download to have started; it runs on without the frame.
          setTimeout(() => frame.remove(), 60000);
          return;
        }

        // Fetch the file and create a blob URL for proper download
        // This is needed for cross-origin URLs (like S3) where link.download doesn't work
        const response = await fetch(downloadUrl);
        if (!response.ok) {
          throw new Error(`Failed to fetch file: ${response.status}`);
        }
        const blob = await response.blob();
        const blobUrl = URL.createObjectURL(blob);

        const link = document.createElement("a");
        link.href = blobUrl;
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);

        // Clean up the blob URL
        URL.revokeObjectURL(blobUrl);
      } catch (error) {
        console.error("Download failed:", error);
        toast.error(t("error_downloading") || "Download failed");
      }
    },
    [t]
  );

  // Auto-download completed export and print jobs (only for jobs that complete AFTER initial load)
  useEffect(() => {
    if (!jobs?.jobs) return;

    // On first load, capture which jobs are already successful (don't auto-download these)
    if (initialSuccessfulJobsRef.current === null) {
      initialSuccessfulJobsRef.current = new Set(
        jobs.jobs
          .filter((job) => isDownloadJob(job.processID) && job.status === "successful")
          .map((job) => job.jobID)
      );
      return;
    }

    jobs.jobs.forEach((job) => {
      // Only auto-download jobs that:
      // 1. Produce a file (exports and print_report)
      // 2. Completed successfully
      // 3. Were NOT already successful on initial load
      // 4. Haven't been downloaded yet in this session
      if (
        isDownloadJob(job.processID) &&
        job.status === "successful" &&
        !initialSuccessfulJobsRef.current?.has(job.jobID) &&
        !downloadedJobsRef.current.has(job.jobID)
      ) {
        const result = job.result as Record<string, unknown> | undefined;
        if (result?.download_url) {
          // Mark as downloaded before triggering to prevent race conditions
          downloadedJobsRef.current.add(job.jobID);

          // Every open tab sees the job finish; only one of them downloads it
          void claimJobAnnouncement(job.jobID).then((claimed) => {
            if (!claimed) return;
            toast.dismiss();
            const jobType = jobLabel(job, t);
            toast.success(`"${jobType}" - ${t("job_success")}`);
            handleDownload(result);
          });
        }
      }
    });
  }, [jobs?.jobs, handleDownload, t]);

  // The download button of a finished export or print job. The tray lists
  // jobs for longer than their links last (a day), so an expired link offers
  // no download and says why.
  const renderDownloadButton = (job: Job) => {
    const result = job.result as Record<string, unknown> | undefined;
    const canDownload = job.status === "successful" && result?.download_url;

    if (!canDownload) return undefined;
    const expired = isSignedUrlExpired(result.download_url as string);

    return (
      <Tooltip title={expired ? t("download_link_expired") : t("download")}>
        <span>
          <IconButton
            size="small"
            disabled={expired}
            onClick={() => handleDownload(result)}
            sx={{ fontSize: "1.2rem", color: "success.main" }}>
            <DownloadIcon fontSize="small" />
          </IconButton>
        </span>
      </Tooltip>
    );
  };

  // Handle cancel job
  const handleCancelJob = useCallback(
    async (jobId: string) => {
      setCancellingJobs((prev) => new Set(prev).add(jobId));
      try {
        await dismissJob(jobId);
        mutate();
      } catch (error) {
        console.error("Failed to cancel job:", error);
        toast.error(t("error_cancelling_job") || "Failed to cancel job");
      } finally {
        setCancellingJobs((prev) => {
          const next = new Set(prev);
          next.delete(jobId);
          return next;
        });
      }
    },
    [mutate, t]
  );

  // Helper to render cancel button for running/accepted jobs
  const renderCancelButton = (job: Job) => {
    const canCancel = job.status === "running" || job.status === "accepted";
    if (!canCancel) return undefined;

    const isCancelling = cancellingJobs.has(job.jobID);

    return (
      <Tooltip title={t("cancel")}>
        <IconButton
          size="small"
          onClick={() => handleCancelJob(job.jobID)}
          disabled={isCancelling}
          sx={{ fontSize: "1.2rem", color: "error.main" }}>
          {isCancelling ? (
            <CircularProgress size={16} color="inherit" />
          ) : (
            <CancelOutlinedIcon fontSize="small" />
          )}
        </IconButton>
      </Tooltip>
    );
  };

  // Get action button based on job type and status
  const getActionButton = (job: Job) => {
    // For running/accepted jobs, show cancel button
    if (job.status === "running" || job.status === "accepted") {
      return renderCancelButton(job);
    }
    // For completed jobs, show type-specific buttons
    if (
      job.processID === "layer_export" ||
      job.processID === "bundle_export" ||
      job.processID === "project_export"
    ) {
      return renderDownloadButton(job);
    }
    if (job.processID === "print_report") {
      return renderDownloadButton(job);
    }
    return undefined;
  };

  return (
    <>
      {visibleJobs && visibleJobs.length > 0 && (
        <JobStatusMenu
          content={
            <HeaderPopoverPaper>
              <HeaderPopoverHeader title={t("job_status")} />
              <HeaderPopoverList sx={{ maxHeight: 300, overflowY: "auto", overflowX: "hidden" }}>
                {visibleJobs?.map((job) => (
                  <JobProgressItem
                    key={job.jobID}
                    id={job.jobID}
                    type={job.processID}
                    label={jobLabel(job, t)}
                    status={job.status}
                    name={job.jobID}
                    date={job.updated || job.created || ""}
                    errorMessage={job.status === "failed" ? job.message : undefined}
                    actionButton={getActionButton(job)}
                    inPopover
                  />
                ))}
              </HeaderPopoverList>
            </HeaderPopoverPaper>
          }
          open={open}
          placement={HEADER_POPOVER_PLACEMENT}
          arrow={false}
          onClose={() => setOpen(false)}>
          {visibleJobs && visibleJobs.length > 0 ? (
            <Tooltip title={t("job_status")}>
              <IconButton
                onClick={() => {
                  setOpen(!open);
                }}
                size="small"
                sx={{
                  ...(open && {
                    color: "primary.main",
                  }),
                }}>
                {runningJobs && runningJobs?.length > 0 && (
                  <StyledBadge
                    overlap="circular"
                    anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
                    variant="dot">
                    <Icon fontSize="inherit" iconName={ICON_NAME.BARS_PROGRESS} htmlColor="inherit" />
                  </StyledBadge>
                )}
                {!runningJobs ||
                  (runningJobs?.length === 0 && (
                    <Icon fontSize="inherit" iconName={ICON_NAME.BARS_PROGRESS} htmlColor="inherit" />
                  ))}
              </IconButton>
            </Tooltip>
          ) : (
            <></>
          )}
        </JobStatusMenu>
      )}
    </>
  );
}
