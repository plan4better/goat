"use client";

import { DialogContentText } from "@mui/material";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";
import { mutate } from "swr";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import { detailOf } from "@/lib/api/apiError";
import { deleteConnection, refreshConnections, useConnectionUsage } from "@/lib/api/connections";
import { refreshContentFeed } from "@/lib/api/content";
import { projectLayersKey } from "@/lib/api/projects";
import { sharedWithNames } from "@/lib/utils/content";
import type { Connection } from "@/lib/validations/connection";

import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";

/** Values that may hold `&` or `<` (a connection's or a team's name): React escapes them once, i18next must not as
 * well. */
const PLAIN = { escapeValue: false };

/**
 * Deleting a connection: what uses it and who loses it, then the trash. Its layers stay and show a missing source
 * message until it is restored.
 */
const ConnectionDeleteDialog = ({
  connection,
  projectId,
  onClose,
  onDeleted,
}: {
  connection: Connection;
  /** The project the dialog is open in, whose layer list is read again after the delete. */
  projectId?: string;
  onClose: () => void;
  onDeleted?: () => void;
}) => {
  const { t } = useTranslation("common");
  const { usage, isError } = useConnectionUsage(connection.id);
  const [isBusy, setIsBusy] = useState(false);
  const audience = sharedWithNames(connection).join(", ");
  // The usage route failed: the dialog says the layers could not be counted and what deleting does to them anyway.
  const uncounted = !usage && !!isError;

  const confirm = async () => {
    setIsBusy(true);
    try {
      await deleteConnection(connection.id);
    } catch (error) {
      setIsBusy(false);
      toast.error(detailOf(error) ?? t("error"));
      return;
    }
    void refreshConnections();
    refreshContentFeed();
    if (projectId) void mutate(projectLayersKey(projectId));
    setIsBusy(false);
    toast.success(t("deleted_moved_to_trash"));
    onDeleted?.();
    onClose();
  };

  return (
    <AppDialog
      open
      onClose={onClose}
      icon={ICON_NAME.TRASH}
      tone="warning"
      title={t("connection_delete_title", { name: connection.name, interpolation: PLAIN })}
      closeDisabled={isBusy}
      footer={
        <AppDialogFooter
          onCancel={onClose}
          cancelDisabled={isBusy}
          primaryLabel={t("connection_delete_confirm")}
          onPrimary={() => void confirm()}
          primaryColor="error"
          primaryLoading={isBusy}
          // What it breaks is said before it can be confirmed: the counts, or why there are none.
          primaryDisabled={!usage && !uncounted}
        />
      }>
      {uncounted && (
        <DialogContentText role="alert">{t("connection_delete_usage_unknown")}</DialogContentText>
      )}
      {/* Nothing to say while the counts load, or when no layer uses it. */}
      {!!usage?.layer_count && (
        <DialogContentText>
          {t("connection_delete_body", { layers: usage.layer_count, projects: usage.project_count })}
        </DialogContentText>
      )}
      {audience && (
        <DialogContentText sx={{ mt: usage?.layer_count || uncounted ? 2 : 0 }}>
          {t("connection_delete_audience", { audience, interpolation: PLAIN })}
        </DialogContentText>
      )}
    </AppDialog>
  );
};

export default ConnectionDeleteDialog;
