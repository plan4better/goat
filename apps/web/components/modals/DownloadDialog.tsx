import { Box, MenuItem, Select, Stack, Typography } from "@mui/material";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";

export interface DownloadOption {
  value: string;
  label: string;
}

/** A captioned select, as the download dialog lays out each of its choices. */
export const DownloadSelect = ({
  id,
  caption,
  value,
  options,
  disabled,
  onChange,
}: {
  id: string;
  caption: string;
  value: string | null;
  options: DownloadOption[];
  disabled?: boolean;
  onChange: (value: string) => void;
}) => (
  <Box>
    <Typography variant="caption">{caption}</Typography>
    <Select
      fullWidth
      disabled={disabled}
      sx={{ my: 2 }}
      id={id}
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value as string)}>
      {options.map((option) => (
        <MenuItem key={option.value} value={option.value}>
          {option.label}
        </MenuItem>
      ))}
    </Select>
  </Box>
);

/**
 * The download dialog: what is downloaded, in which format, and the button
 * that starts the export job. Shared by everything that downloads (a layer, a
 * bundle), so a download looks and behaves the same wherever it starts;
 * `children` holds the choices only one of them has, such as a layer's CRS.
 *
 * `blockedMessage` replaces the choices when the item cannot be downloaded,
 * leaving only the way out.
 */
const DownloadDialog = ({
  open,
  onClose,
  subtitle,
  formats,
  format,
  onFormatChange,
  isBusy,
  disabled,
  onDownload,
  blockedMessage,
  children,
}: {
  open: boolean;
  onClose?: () => void;
  subtitle: ReactNode;
  formats: DownloadOption[];
  format: string | null;
  onFormatChange: (format: string) => void;
  isBusy: boolean;
  disabled?: boolean;
  onDownload: () => void;
  blockedMessage?: string;
  children?: ReactNode;
}) => {
  const { t } = useTranslation("common");
  return (
    <AppDialog
      open={open}
      onClose={() => onClose?.()}
      icon={ICON_NAME.DOWNLOAD}
      title={t("download")}
      subtitle={subtitle}
      maxWidth={444}
      closeDisabled={isBusy}
      footer={
        blockedMessage ? (
          <AppDialogFooter primaryLabel={t("close")} onPrimary={() => onClose?.()} />
        ) : (
          <AppDialogFooter
            onCancel={onClose}
            cancelDisabled={isBusy}
            primaryLabel={t("download")}
            onPrimary={onDownload}
            primaryDisabled={disabled || !format}
            primaryLoading={isBusy}
          />
        )
      }>
      {blockedMessage ? (
        <Typography variant="body2" sx={{ py: 2 }}>
          {blockedMessage}
        </Typography>
      ) : (
        <Stack spacing={2} sx={{ py: 2 }}>
          <DownloadSelect
            id="download-simple-select"
            caption={t("download_type")}
            value={format}
            options={formats}
            disabled={isBusy}
            onChange={onFormatChange}
          />
          {children}
        </Stack>
      )}
    </AppDialog>
  );
};

export default DownloadDialog;
