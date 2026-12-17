import CloseIcon from "@mui/icons-material/Close";
import { Box, Button, Dialog, DialogContent, DialogTitle, IconButton, Typography } from "@mui/material";
import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import type { EmbedElementSchema } from "@/lib/validations/widget";

import { useAppSelector } from "@/hooks/store/ContextHooks";

export const DEFAULT_EMBED_HEIGHT = 400;

/** The values a filter widget selected on the given layer and field (CQL "or" of "="). */
export const selectedFilterValues = (
  filters: { layer_id: number; filter: object }[],
  layerProjectId: number | undefined,
  field: string | undefined
): string[] => {
  if (!layerProjectId || !field) return [];
  const values: string[] = [];
  const walk = (node: unknown) => {
    if (!node || typeof node !== "object") return;
    const n = node as { op?: string; args?: unknown[] };
    if (n.op === "=" && Array.isArray(n.args) && n.args.length === 2) {
      const [prop, value] = n.args as [{ property?: string }, unknown];
      if (prop?.property === field && value !== undefined && value !== null) values.push(String(value));
      return;
    }
    n.args?.forEach(walk);
  };
  filters.filter((f) => f.layer_id === layerProjectId).forEach((f) => walk(f.filter));
  return values;
};

/** "#<name>" or "#<name>=<value>" in the address opens the dialog, e.g. from a link in a layer's description. */
export const embedHash = (hash: string, name: string | undefined): { value: string } | null => {
  if (!name) return null;
  const [key, ...rest] = hash.replace(/^#/, "").split("=");
  if (key !== name) return null;
  try {
    return { value: decodeURIComponent(rest.join("=")) };
  } catch {
    return null;
  }
};

/** The page's address with `{filter}` and `{link}` filled in; undefined unless it is an http(s) address. */
export const embedUrl = (
  template: string | undefined,
  filterValues: string[],
  link: string
): string | undefined => {
  const filled = (template ?? "")
    .trim()
    .replaceAll("{filter}", filterValues.map(encodeURIComponent).join(","))
    .replaceAll("{link}", encodeURIComponent(link));
  if (!/^https?:\/\//i.test(filled)) return undefined;
  try {
    return new URL(filled).href;
  } catch {
    return undefined;
  }
};

/** The code as a document that knows the filter values and the link value (`window.embed`); undefined without code.
 * The values go in as JSON with "<" escaped, so none of them can close the script element. */
export const embedDocument = (
  html: string | undefined,
  filterValues: string[],
  link: string
): string | undefined => {
  if (!html?.trim()) return undefined;
  const values = JSON.stringify({ filter: filterValues, link }).replaceAll("<", "\\u003c");
  const script = `<script>window.embed=${values}</script>`;
  const head = /<head(\s[^>]*)?>/i.exec(html);
  if (!head) return `<!doctype html>${script}${html}`;
  const end = head.index + head[0].length;
  return html.slice(0, end) + script + html.slice(end);
};

/** What the page may do. It keeps its own origin (storage, video players) only where that is not GOAT's:
 * a page of GOAT's own origin with scripts and its origin could reach the app around it. HTML code (no `url`)
 * would run with GOAT's origin, so it never keeps one. */
export const embedSandbox = (url: string | undefined, ownOrigin: string): string => {
  const allowed = [
    "allow-scripts",
    "allow-forms",
    "allow-popups",
    "allow-popups-to-escape-sandbox",
    "allow-downloads",
  ];
  if (url && new URL(url).origin !== ownOrigin) allowed.push("allow-same-origin");
  return allowed.join(" ");
};

type Content = { url: string; html?: undefined } | { url?: undefined; html: string };

const contentOf = (
  setup: EmbedElementSchema["setup"],
  filterValues: string[],
  link: string
): Content | null => {
  if (setup?.source === "html") {
    const html = embedDocument(setup.html, filterValues, link);
    return html ? { html } : null;
  }
  const url = embedUrl(setup?.url, filterValues, link);
  return url ? { url } : null;
};

const Frame = ({ content, title, height }: { content: Content; title: string; height: number | string }) => (
  <Box
    component="iframe"
    src={content.url}
    srcDoc={content.html}
    title={title}
    sandbox={embedSandbox(content.url, window.location.origin)}
    referrerPolicy="strict-origin-when-cross-origin"
    allow="fullscreen"
    sx={{ display: "block", width: "100%", height, border: 0 }}
  />
);

const EmbedElementWidget = ({ config }: { config: EmbedElementSchema }) => {
  const { t } = useTranslation("common");
  const { setup, options } = config;
  const temporaryFilters = useAppSelector((state) => state.map.temporaryFilters);
  const titleId = useId();
  // What the open dialog shows: fixed on opening, so a later filter change does not reload the page.
  const [dialogContent, setDialogContent] = useState<Content | null>(null);

  const isDialog = setup?.display === "dialog";
  const filterValues = useMemo(
    () => selectedFilterValues(temporaryFilters, setup?.layer_project_id, setup?.filter_field),
    [temporaryFilters, setup?.layer_project_id, setup?.filter_field]
  );
  const content = useMemo(() => contentOf(setup, filterValues, ""), [setup, filterValues]);
  const buttonLabel = setup?.button_label || t("embed_open", { defaultValue: "Open" });
  const frameTitle = setup?.dialog_title || setup?.title || buttonLabel;

  const handleOpen = useCallback(
    (link = "") => setDialogContent(contentOf(setup, filterValues, link)),
    [setup, filterValues]
  );

  // Open from a "#<name>" link, on load and on later clicks, then drop the hash again.
  useEffect(() => {
    if (!isDialog || !setup?.link_name) return;
    const fromHash = () => {
      const target = embedHash(window.location.hash, setup.link_name);
      if (!target) return;
      handleOpen(target.value);
      window.history.replaceState(
        window.history.state,
        "",
        window.location.pathname + window.location.search
      );
    };
    fromHash();
    window.addEventListener("hashchange", fromHash);
    return () => window.removeEventListener("hashchange", fromHash);
  }, [isDialog, setup?.link_name, handleOpen]);

  return (
    <Box sx={{ width: "100%" }}>
      {setup?.title && (
        <Typography variant="body1" fontWeight="bold" align="left" gutterBottom>
          {setup.title}
        </Typography>
      )}
      {isDialog ? (
        <Button variant="outlined" fullWidth onClick={() => handleOpen()} disabled={!content}>
          {buttonLabel}
        </Button>
      ) : content ? (
        <Frame content={content} title={frameTitle} height={setup?.height || DEFAULT_EMBED_HEIGHT} />
      ) : (
        <Typography variant="body2" color="text.secondary">
          {t("embed_empty", { defaultValue: "Enter the address of a web page or HTML code." })}
        </Typography>
      )}
      {options?.description && (
        <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
          {options.description}
        </Typography>
      )}
      {isDialog && (
        <Dialog
          open={!!dialogContent}
          onClose={() => setDialogContent(null)}
          fullWidth
          maxWidth="md"
          aria-labelledby={titleId}>
          <DialogTitle id={titleId} sx={{ pr: 6 }}>
            {frameTitle}
            <IconButton
              aria-label={t("close", { defaultValue: "Close" })}
              onClick={() => setDialogContent(null)}
              sx={{ position: "absolute", right: 8, top: 8 }}>
              <CloseIcon fontSize="small" />
            </IconButton>
          </DialogTitle>
          <DialogContent sx={{ p: 0, overflow: "hidden" }}>
            {dialogContent && (
              <Frame content={dialogContent} title={frameTitle} height="min(720px, calc(100dvh - 150px))" />
            )}
          </DialogContent>
        </Dialog>
      )}
    </Box>
  );
};

export default EmbedElementWidget;
