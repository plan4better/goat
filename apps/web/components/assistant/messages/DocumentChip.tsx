"use client";

import ImageOutlined from "@mui/icons-material/ImageOutlined";
import PictureAsPdfOutlined from "@mui/icons-material/PictureAsPdfOutlined";
import { Chip } from "@mui/material";
import { useTranslation } from "react-i18next";

import { isImageType } from "@/lib/assistant/documents";

import { chipSx } from "@/components/assistant/messages/ContextChips";

interface DocumentChipProps {
  name: string;
  pages: number;
  /** Missing on messages stored before images could be attached: a PDF. */
  mediaType?: string;
  /** A second line of the tooltip, such as the scanned pages of a PDF. */
  note?: string;
  onDelete?: () => void;
}

/** A file attached to a conversation: in the composer before it is sent, under its message after. */
export default function DocumentChip({ name, pages, mediaType, note, onDelete }: DocumentChipProps) {
  const { t } = useTranslation("common");
  const image = isImageType(mediaType);
  // An image is one page: its name says enough.
  const label = image ? name : t("assistant_document_chip", { name, count: pages });
  return (
    <Chip
      size="small"
      variant="outlined"
      icon={image ? <ImageOutlined sx={{ fontSize: 15 }} /> : <PictureAsPdfOutlined sx={{ fontSize: 15 }} />}
      label={label}
      // The label is cut in the dock: the tooltip holds the whole name.
      title={[label, note].filter(Boolean).join("\n")}
      onDelete={onDelete}
      sx={(theme) => ({ ...chipSx(theme), maxWidth: 240 })}
    />
  );
}
