/**
 * Asked before a layer's panel or the toolbox takes the right side from an
 * edit being made in the Explorer (decided 9 Dec 2026): as the exit dialog
 * asks before unsaved edits go, but about the edit in progress, which would
 * be cancelled; edits already applied stay. Keep editing (or Esc, or a
 * click outside) stays; Cancel edit lets the panel open.
 */
import { Stack, Typography } from "@mui/material";
import { useTranslation } from "react-i18next";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";

export function CancelDraftDialog({
  open,
  onKeep,
  onCancelEdit,
}: {
  open: boolean;
  onKeep: () => void;
  onCancelEdit: () => void;
}) {
  const { t } = useTranslation("common");
  return (
    <AppDialog
      open={open}
      onClose={onKeep}
      icon={ICON_NAME.EDIT}
      tone="warning"
      title={t("explorer_cancel_draft_title")}
      maxWidth={480}
      footer={
        <AppDialogFooter
          cancelLabel={t("explorer_keep_editing")}
          onCancel={onKeep}
          primaryLabel={t("explorer_cancel_draft")}
          primaryColor="error"
          onPrimary={onCancelEdit}
        />
      }>
      <Stack spacing={2}>
        <Typography variant="body2">{t("explorer_cancel_draft_body")}</Typography>
        <Typography variant="body2" color="text.secondary">
          {t("explorer_cancel_draft_kept")}
        </Typography>
      </Stack>
    </AppDialog>
  );
}
