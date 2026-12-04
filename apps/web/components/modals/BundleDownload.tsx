import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";

import { bundleExportFormats, exportBundle } from "@/lib/api/bundles";
import { useJobs } from "@/lib/api/processes";
import { setRunningJobIds } from "@/lib/store/jobs/slice";
import { creditsErrorMessage } from "@/lib/utils/credits";

import { useAppDispatch, useAppSelector } from "@/hooks/store/ContextHooks";

import DownloadDialog from "@/components/modals/DownloadDialog";

interface BundleDownloadDialogProps {
  open: boolean;
  onClose?: () => void;
  bundle: { id: string; name: string; bundle_type: string };
}

/**
 * Downloading a bundle: the dataset download dialog's flow, for a bundle.
 *
 * Same dialog (`DownloadDialog`), same job flow, same tray: a bundle is written out in its source
 * format by the `bundle_export` job, and the jobs tray downloads the file when
 * it is ready, as it does for a layer. The formats are the ones its type
 * declares in `BUNDLE_TYPES`.
 */
const BundleDownloadModal: React.FC<BundleDownloadDialogProps> = ({ open, onClose, bundle }) => {
  const { t } = useTranslation("common");
  const dispatch = useAppDispatch();
  const runningJobIds = useAppSelector((state) => state.jobs.runningJobIds);
  const { mutate } = useJobs({ read: false });

  const formats = bundleExportFormats(bundle.bundle_type);
  const [format, setFormat] = useState(formats[0]);
  const [isBusy, setIsBusy] = useState(false);

  const handleDownload = async () => {
    try {
      setIsBusy(true);
      const job = await exportBundle(bundle.id);
      if (job?.jobID) {
        await mutate();
        dispatch(setRunningJobIds([...runningJobIds, job.jobID]));
      }
      toast.info(t("export_started"));
    } catch (error) {
      toast.error(creditsErrorMessage(error, t, `${t("error_downloading")} ${bundle.name}`));
    } finally {
      setIsBusy(false);
      onClose?.();
    }
  };

  return (
    <DownloadDialog
      open={open}
      onClose={onClose}
      subtitle={bundle.name}
      formats={formats.map((type) => ({ value: type, label: t(type) }))}
      format={format ?? null}
      onFormatChange={setFormat}
      isBusy={isBusy}
      onDownload={() => void handleDownload()}
    />
  );
};

export default BundleDownloadModal;
