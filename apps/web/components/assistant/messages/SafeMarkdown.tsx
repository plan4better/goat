"use client";

import { Box, IconButton, Link, Tooltip } from "@mui/material";
import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { ANSWER_TEXT_ATTR, COPY_IGNORE_ATTR, tableHtml, tableText } from "@/lib/assistant/copy";
import { NUMERIC_CELL, rehypeNumericColumns } from "@/lib/assistant/tables";
import { copyRich, copyText } from "@/lib/utils/clipboard";

const SAFE_PROTOCOLS = /^(https?:|mailto:)/i;

/** A link target the dock may render: http(s), mailto, or a path inside GOAT. */
export function safeHref(href: string | undefined): string | undefined {
  const value = href?.trim();
  if (!value) return undefined;
  // "//host" and "/\host" leave GOAT (browsers read a backslash as a slash).
  if (value.startsWith("/")) return /^\/[\\/]/.test(value) ? undefined : value;
  return SAFE_PROTOCOLS.test(value) ? value : undefined;
}

const COPIED_MS = 1500;

/**
 * A small copy button at the top right of a table or a code block, shown while the pointer is over the block (always
 * on touch screens). It is left out of what the answer's own Copy takes (`COPY_IGNORE_ATTR`).
 */
function BlockCopy({ label, copy }: { label: string; copy: () => Promise<boolean> }) {
  const { t } = useTranslation("common");
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), COPIED_MS);
    return () => window.clearTimeout(timer);
  }, [copied]);
  return (
    <Box
      {...{ [COPY_IGNORE_ATTR]: "" }}
      className="block-copy"
      sx={{ position: "absolute", top: 0, right: 0, zIndex: 1 }}>
      <Tooltip title={copied ? t("copied") : t(label)}>
        <IconButton
          size="small"
          aria-label={t(label)}
          onClick={() => void copy().then((ok) => ok && setCopied(true))}
          sx={{ p: "3px", bgcolor: "background.paper", "&:hover": { bgcolor: "background.paper" } }}>
          <Icon
            iconName={copied ? ICON_NAME.CHECK : ICON_NAME.COPY}
            style={{ fontSize: 13, color: "inherit" }}
          />
        </IconButton>
      </Tooltip>
    </Box>
  );
}

/** Shows a block's copy button on hover or keyboard focus, and always without a hover (touch). */
const BLOCK_SX = {
  position: "relative",
  "& .block-copy": { opacity: 0, transition: "opacity 120ms" },
  "&:hover .block-copy, &:focus-within .block-copy": { opacity: 1 },
  "@media (hover: none)": { "& .block-copy": { opacity: 1 } },
} as const;

/** The table inside a block, for its copy button. */
function tableIn(ref: RefObject<HTMLDivElement | null>): HTMLTableElement | null {
  return ref.current?.querySelector("table") ?? null;
}

/** A code block with a button that copies its code as text. */
function CodeBlock({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLPreElement>(null);
  return (
    <Box sx={BLOCK_SX}>
      <BlockCopy
        label="assistant_copy_code"
        copy={() => copyText(ref.current?.textContent?.trimEnd() ?? "")}
      />
      <pre ref={ref}>{children}</pre>
    </Box>
  );
}

/** How far a table fades out at a side it can still be scrolled to. */
const FADE = "24px";

/**
 * A table wider than the dock scrolls on its own instead of widening the
 * answer. Overlay scrollbars give no cue that there is more, so a side that
 * can still be scrolled to fades out, only while it can. The fade is a mask:
 * it works on any background, light or dark.
 */
function ScrollingTable({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [edges, setEdges] = useState({ start: false, end: false });
  const measure = useCallback(() => {
    const element = ref.current;
    if (!element) return;
    const start = element.scrollLeft > 1;
    const end = element.scrollLeft + element.clientWidth < element.scrollWidth - 1;
    setEdges((current) => (current.start === start && current.end === end ? current : { start, end }));
  }, []);
  useLayoutEffect(() => {
    measure();
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    // The dock changes width, and a streamed table grows as its rows come in.
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    if (element.firstElementChild) observer.observe(element.firstElementChild);
    return () => observer.disconnect();
  }, [measure]);
  const mask =
    edges.start || edges.end
      ? `linear-gradient(to right, ${edges.start ? "transparent" : "#000"} 0, #000 ${edges.start ? FADE : "0px"}, #000 calc(100% - ${edges.end ? FADE : "0px"}), ${edges.end ? "transparent" : "#000"} 100%)`
      : undefined;
  // The copy button sits outside the scroller, so the fade never hides it. A table copies as rows of cells
  // (spreadsheets) and as HTML (documents).
  const copyTable = async () => {
    const table = tableIn(ref);
    return table ? copyRich(tableText(table), tableHtml(table)) : false;
  };
  return (
    <Box sx={{ ...BLOCK_SX, my: "8px" }}>
      <BlockCopy label="assistant_copy_table" copy={copyTable} />
      <Box
        ref={ref}
        onScroll={measure}
        data-fade-start={edges.start || undefined}
        data-fade-end={edges.end || undefined}
        sx={{ overflowX: "auto", maskImage: mask, WebkitMaskImage: mask }}>
        <table>{children}</table>
      </Box>
    </Box>
  );
}

const COMPONENTS: Components = {
  a: ({ node: _, href, children }) => {
    const safe = safeHref(href);
    if (!safe) return <>{children}</>;
    return (
      <Link href={safe} target="_blank" rel="noopener noreferrer nofollow">
        {children}
      </Link>
    );
  },
  table: ({ node: _, children }) => <ScrollingTable>{children}</ScrollingTable>,
  pre: ({ node: _, children }) => <CodeBlock>{children}</CodeBlock>,
};

const REMARK_PLUGINS = [remarkGfm];
const REHYPE_PLUGINS = [rehypeNumericColumns];

const PROSE_SX = {
  fontSize: 13.5,
  lineHeight: 1.6,
  letterSpacing: "0.1px",
  color: "text.primary",
  overflowWrap: "anywhere",
  "& p": { my: "8px" },
  "& :first-of-type": { mt: 0 },
  "& :last-child": { mb: 0 },
  "& strong": { fontWeight: 700 },
  "& code": { fontFamily: "monospace", fontSize: 12.5 },
  "& pre": { whiteSpace: "pre-wrap", fontSize: 12 },
  "& ul, & ol": { pl: "20px", my: "8px" },
  "& li + li": { mt: "4px" },
  "& table": { borderCollapse: "collapse", fontSize: 12.5, lineHeight: 1.45 },
  "& th, & td": {
    px: "8px",
    py: "4px",
    borderBottom: 1,
    borderColor: "divider",
    textAlign: "left",
    verticalAlign: "top",
    overflowWrap: "normal",
  },
  // Headers wrap between their words like any cell: a long one does not widen its column.
  "& th": { fontWeight: 700 },
  "& th:first-of-type, & td:first-of-type": { pl: 0 },
  // The class outranks the cells' element selectors, so it overrides their left alignment; an
  // alignment the answer set itself comes as an inline style and still wins.
  [`& .${NUMERIC_CELL}`]: { textAlign: "right", fontVariantNumeric: "tabular-nums" },
} as const;

/**
 * An answer as safe Markdown (spec §10) with GitHub's extensions (tables,
 * strikethrough, bare links): no images (nothing loads by itself), no raw
 * HTML, and links only to safe targets, opened in a new tab. A table's numeric
 * columns are right-aligned (`rehypeNumericColumns`). The URL transform
 * and the link component both apply `safeHref`, so a link that fails it
 * renders as its plain text.
 */
export default function SafeMarkdown({ children }: { children: string }) {
  // Marked as an answer's text: the answer's Copy takes its HTML from here (`answerHtml`).
  return (
    <Box sx={PROSE_SX} {...{ [ANSWER_TEXT_ATTR]: "" }}>
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
        skipHtml
        disallowedElements={["img"]}
        urlTransform={(url) => safeHref(url) ?? ""}
        components={COMPONENTS}>
        {children}
      </ReactMarkdown>
    </Box>
  );
}
