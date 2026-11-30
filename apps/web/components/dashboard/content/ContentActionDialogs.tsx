"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import { detailOf } from "@/lib/api/apiError";
import { useBundle } from "@/lib/api/bundles";
import { refreshConnections, updateConnection } from "@/lib/api/connections";
import { refreshContentFeed } from "@/lib/api/content";
import { useDataset } from "@/lib/api/layers";
import { executeProcessAsync } from "@/lib/api/processes";
import { copyProject, useProject } from "@/lib/api/projects";
import { setRunningJobIds } from "@/lib/store/jobs/slice";
import type { ContentItem } from "@/lib/validations/content";

import { ContentActions } from "@/types/common";

import { useAppDispatch, useAppSelector } from "@/hooks/store/ContextHooks";

import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";
import LabeledField from "@/components/common/LabeledField";
import ContentDialogWrapper from "@/components/modals/ContentDialogWrapper";
import FolderModal from "@/components/modals/Folder";
import MetadataModal from "@/components/modals/Metadata";

interface ContentActionDialogsProps {
  action: ContentActions;
  item: ContentItem;
  onClose: () => void;
}

/** A connection's Rename: its own name through its own route. The folder
 * dialog names folders only, and the connection's view renames in place. */
const ConnectionRenameDialog = ({ item, onClose }: { item: ContentItem; onClose: () => void }) => {
  const { t } = useTranslation("common");
  const [name, setName] = useState(item.name);
  const [busy, setBusy] = useState(false);
  const next = name.trim();

  const save = async () => {
    if (!next) return;
    if (next === item.name) {
      onClose();
      return;
    }
    setBusy(true);
    try {
      await updateConnection(item.id, { name: next });
    } catch (error) {
      setBusy(false);
      toast.error(detailOf(error) ?? t("error"));
      return;
    }
    void refreshConnections();
    refreshContentFeed();
    onClose();
  };

  return (
    <AppDialog
      open
      onClose={onClose}
      icon={ICON_NAME.EDIT}
      title={t("rename")}
      closeDisabled={busy}
      footer={
        <AppDialogFooter
          onCancel={onClose}
          cancelDisabled={busy}
          primaryLabel={t("rename")}
          onPrimary={() => void save()}
          primaryDisabled={!next}
          primaryLoading={busy}
        />
      }>
      <LabeledField
        id="connection-name"
        label={t("name")}
        autoFocus
        autoComplete="off"
        value={name}
        inputProps={{ maxLength: 255 }}
        onChange={(event) => setName(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            void save();
          }
        }}
      />
    </AppDialog>
  );
};

/** Every action this component renders a dialog for — the rest (EXPORT,
 * DUPLICATE) run immediately with no dialog of their own. */
const DIALOG_ACTIONS = new Set([
  ContentActions.EDIT_METADATA,
  ContentActions.DOWNLOAD,
  ContentActions.UPDATE,
]);

/**
 * Bridges the kebab/action-bar picks that reuse today's existing dialogs:
 * a folder's RENAME opens `FolderModal` and a connection's its own small
 * dialog, and EDIT_METADATA/DOWNLOAD/UPDATE
 * for a layer or project load the full object and hand it to
 * `ContentDialogWrapper` exactly as the old datasets/projects pages do.
 * EXPORT and DUPLICATE have no dialog of their own in `ContentDialogWrapper`
 * — on the projects page they are one-shot side effects (start an export
 * job, copy the project) fired straight from the menu pick, so this
 * component reproduces those two handlers verbatim and runs the picked one
 * once on mount.
 */
const ContentActionDialogs = ({ action, item, onClose }: ContentActionDialogsProps) => {
  const { t } = useTranslation("common");
  const router = useRouter();
  const dispatch = useAppDispatch();
  const runningJobIds = useAppSelector((state) => state.jobs.runningJobIds);

  const needsContent = DIALOG_ACTIONS.has(action);
  const { dataset } = useDataset(item.type === "layer" && needsContent ? item.id : "");
  const { project } = useProject(item.type === "project" && needsContent ? item.id : undefined);
  // A bundle describes where its data came from, which is edited in the same
  // dialog. The feed's row carries only a summary, so the bundle itself is
  // loaded for the provenance the form writes back.
  const { bundle } = useBundle(item.type === "bundle" && needsContent ? item.id : null);

  // Guards the one-shot actions against StrictMode's double effect
  // invocation, which would otherwise duplicate the export job or the copy.
  const ran = useRef(false);
  useEffect(() => {
    if (ran.current) return;
    if (action === ContentActions.DUPLICATE && item.type === "project") {
      ran.current = true;
      (async () => {
        try {
          const newProject = await copyProject(item.id);
          toast.success(t("project_duplicated"));
          refreshContentFeed();
          if (newProject?.id) router.push(`/map/${newProject.id}`);
        } catch {
          toast.error(t("error_duplicating_project"));
        } finally {
          onClose();
        }
      })();
    } else if (action === ContentActions.EXPORT && item.type === "project") {
      ran.current = true;
      (async () => {
        try {
          const job = await executeProcessAsync("project_export", { project_id: item.id });
          if (job?.jobID) dispatch(setRunningJobIds([...runningJobIds, job.jobID]));
          toast.info(t("project_export_submitted"));
        } catch {
          toast.error(t("error_exporting_project"));
        } finally {
          onClose();
        }
      })();
    }
  }, [action, item, onClose, router, t, dispatch, runningJobIds]);

  if (action === ContentActions.RENAME && item.type === "connection") {
    return <ConnectionRenameDialog item={item} onClose={onClose} />;
  }

  if (action === ContentActions.RENAME && item.type === "folder") {
    return (
      <FolderModal
        type="update"
        open
        selectedFolder={{ id: item.id, name: item.name }}
        onClose={onClose}
        onEdit={() => {
          refreshContentFeed();
          onClose();
        }}
      />
    );
  }

  // Every dialog `ContentDialogWrapper` renders closes by calling `onClose`
  // whether the edit succeeded or was cancelled (see Metadata/Download/
  // Update); refreshing the feed on every close is a harmless no-op on
  // cancel and picks up a real edit without those modals needing to know
  // about the new Content feed's own SWR key.
  const handleClose = () => {
    refreshContentFeed();
    onClose();
  };

  if (item.type === "layer" && dataset) {
    return <ContentDialogWrapper action={action} type="layer" content={dataset} onClose={handleClose} />;
  }
  if (item.type === "project" && project) {
    return <ContentDialogWrapper action={action} type="project" content={project} onClose={handleClose} />;
  }
  // Straight to the metadata dialog rather than through the wrapper: a bundle's
  // other actions (move, share, delete) have dialogs of their own on the
  // Content page, so this is the only one it ever reaches here.
  if (item.type === "bundle" && bundle && action === ContentActions.EDIT_METADATA) {
    return <MetadataModal open type="bundle" content={bundle} onClose={handleClose} />;
  }

  return null;
};

export default ContentActionDialogs;
