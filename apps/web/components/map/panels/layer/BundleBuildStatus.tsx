import { CircularProgress, IconButton, Tooltip } from "@mui/material";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { type BundleRead, bundleBuildJobKey, trackBundleBuild, useBundle } from "@/lib/api/bundles";
import { useJobs } from "@/lib/api/processes";
import { artifactKindLabel, bundleIsBuilding } from "@/lib/utils/bundleMeta";
import { isJobRunning } from "@/lib/validations/jobs";

/** While a build runs its rows change state within seconds. Otherwise a build
 *  can still start elsewhere (an edit saved, Update in the bundle's panel), so
 *  the row looks again now and then rather than only on reload. */
const BUILDING_POLL_MS = 4000;
const IDLE_POLL_MS = 30000;

/** The row's other icons: a 15px glyph in a small IconButton padded 4px. */
const GLYPH_PX = 15;
const BUTTON_SX = { p: 0.5 } as const;

const pollInterval = (bundle?: BundleRead) =>
  bundle && bundleIsBuilding(bundle) ? BUILDING_POLL_MS : IDLE_POLL_MS;

/**
 * A bundle group's build, on its row in the layers panel: a spinner while its
 * artifacts are building, and a warning when one of them failed to build,
 * naming which. Nothing once they are built.
 *
 * A build its Update button queued counts as building from the click: the
 * button leaves the job's id under `bundleBuildJobKey`, and the row follows
 * that job in the jobs list the tray keeps (`useJobs`, no polling of its own)
 * until it ends, then reads the bundle again for the outcome.
 *
 * Clicking either opens the bundle's properties (`onOpen`), where the build's
 * state is listed and the Update button is.
 *
 * Reads the bundle through `useBundle`, the cache the bundle's own panel
 * reads, so the two never disagree.
 */
const BundleBuildStatus = ({ bundleId, onOpen }: { bundleId: string; onOpen?: () => void }) => {
  const { t, i18n } = useTranslation("common");
  const { bundle, mutate: reloadBundle } = useBundle(bundleId, { refreshInterval: pollInterval });
  const { data: buildJobId } = useSWR<string | null>(bundleBuildJobKey(bundleId), null);
  const { jobs } = useJobs({ read: false });
  const buildJob = buildJobId ? jobs?.jobs?.find((job) => job.jobID === buildJobId) : undefined;
  const jobEnded = !!buildJob && !isJobRunning(buildJob.status);
  useEffect(() => {
    if (!buildJobId || !jobEnded) return;
    void trackBundleBuild(bundleId, null);
    void reloadBundle();
  }, [buildJobId, jobEnded, bundleId, reloadBundle]);
  const artifacts = bundle?.artifacts ?? [];
  const named = (state: string) =>
    artifacts
      .filter((artifact) => artifact.state === state)
      .map((artifact) => artifactKindLabel(artifact.kind, t, i18n))
      .join(", ");

  const building =
    named("building") ||
    (buildJobId && !jobEnded
      ? artifacts.map((artifact) => artifactKindLabel(artifact.kind, t, i18n)).join(", ")
      : "");
  if (building) {
    const label = t("bundle_build_running", { artifacts: building });
    return (
      <Tooltip title={label} placement="top">
        <IconButton size="small" sx={BUTTON_SX} onClick={onOpen} aria-label={label}>
          <CircularProgress size={GLYPH_PX} thickness={5} />
        </IconButton>
      </Tooltip>
    );
  }
  const failed = named("failed");
  if (failed) {
    const label = t("bundle_build_failed", { artifacts: failed });
    return (
      <Tooltip title={label} placement="top">
        <IconButton size="small" sx={BUTTON_SX} onClick={onOpen} aria-label={label}>
          <Icon iconName={ICON_NAME.WARNING} color="warning" style={{ fontSize: `${GLYPH_PX}px` }} />
        </IconButton>
      </Tooltip>
    );
  }
  return null;
};

export default BundleBuildStatus;
