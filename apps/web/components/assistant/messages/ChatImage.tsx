"use client";

import CloseRounded from "@mui/icons-material/CloseRounded";
import { Box, ButtonBase, Dialog, IconButton, Typography } from "@mui/material";
import { useEffect, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";

import { documentImageUrl } from "@/lib/assistant/documents";
import { snapshotPicture, subscribeSnapshots } from "@/lib/assistant/mapSnapshot";

import DocumentChip from "@/components/assistant/messages/DocumentChip";

/**
 * A picture in the chat: a thumbnail at its own width (never stretched to the column, which would centre it), and
 * the whole picture in a dialog on a click. `framed`: a thin border, for a picture the user attached.
 */
function Thumbnail({
  src,
  name,
  caption,
  onDelete,
  framed = true,
}: {
  src: string;
  name: string;
  caption?: string;
  onDelete?: () => void;
  framed?: boolean;
}) {
  const { t } = useTranslation("common");
  const [open, setOpen] = useState(false);
  return (
    <Box
      sx={{
        position: "relative",
        display: "inline-flex",
        flexDirection: "column",
        alignItems: "flex-start",
        alignSelf: "flex-start",
        gap: "4px",
      }}>
      <ButtonBase
        onClick={() => setOpen(true)}
        aria-label={t("assistant_image_open", { name })}
        title={name}
        sx={(theme) => ({
          borderRadius: "8px",
          overflow: "hidden",
          border: framed ? `1px solid ${theme.palette.divider}` : "none",
          lineHeight: 0,
        })}>
        <Box
          component="img"
          src={src}
          alt={name}
          sx={{ display: "block", maxWidth: 180, maxHeight: 120, objectFit: "cover" }}
        />
      </ButtonBase>
      {caption && (
        <Typography variant="caption" color="text.secondary" sx={{ fontSize: 11 }}>
          {caption}
        </Typography>
      )}
      {onDelete && (
        <IconButton
          size="small"
          aria-label={t("assistant_image_remove", { name })}
          onClick={onDelete}
          sx={(theme) => ({
            position: "absolute",
            top: 2,
            right: 2,
            p: "2px",
            bgcolor: theme.palette.background.paper,
            "&:hover": { bgcolor: theme.palette.background.paper },
          })}>
          <CloseRounded sx={{ fontSize: 14 }} />
        </IconButton>
      )}
      <Dialog open={open} onClose={() => setOpen(false)} maxWidth="lg">
        <Box sx={{ position: "relative", lineHeight: 0 }}>
          <Box
            component="img"
            src={src}
            alt={name}
            sx={{ display: "block", maxWidth: "90vw", maxHeight: "85vh", objectFit: "contain" }}
          />
          <IconButton
            aria-label={t("close")}
            onClick={() => setOpen(false)}
            sx={(theme) => ({
              position: "absolute",
              top: 8,
              right: 8,
              bgcolor: theme.palette.background.paper,
              "&:hover": { bgcolor: theme.palette.background.paper },
            })}>
            <CloseRounded />
          </IconButton>
        </Box>
      </Dialog>
    </Box>
  );
}

/**
 * An image attached to the conversation (pasted or chosen), as a picture; the chip it was before while it loads or
 * when it cannot be read.
 */
export function AttachedImage({
  conversationId,
  documentId,
  name,
  onDelete,
}: {
  conversationId: string;
  documentId: string;
  name: string;
  onDelete?: () => void;
}) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void documentImageUrl(conversationId, documentId).then((url) => {
      if (live) setSrc(url);
    });
    return () => {
      live = false;
    };
  }, [conversationId, documentId]);
  if (!src) return <DocumentChip name={name} pages={1} mediaType="image/jpeg" onDelete={onDelete} />;
  return <Thumbnail src={src} name={name} onDelete={onDelete} />;
}

/** The picture of the map this tab took for an answer's look at it (`map_screenshot`); nothing after a reload. */
export function MapSnapshotImage({ requestId }: { requestId: string }) {
  const { t } = useTranslation("common");
  const src = useSyncExternalStore(
    subscribeSnapshots,
    () => snapshotPicture(requestId),
    () => undefined
  );
  if (!src) return null;
  return (
    <Thumbnail
      src={src}
      name={t("assistant_map_snapshot")}
      caption={t("assistant_map_snapshot")}
      framed={false}
    />
  );
}
