/**
 * What the copy buttons of an answer take from the rendered answer (`SafeMarkdown`): its HTML for apps that paste
 * formatting, a table as rows of cells for spreadsheets. The buttons themselves (`data-copy-ignore`) are left out.
 */

/** Marks the element of an answer's text, `SafeMarkdown`'s root. */
export const ANSWER_TEXT_ATTR = "data-answer-text";
/** Marks what a copy leaves out: the copy buttons of tables and code. */
export const COPY_IGNORE_ATTR = "data-copy-ignore";

/** The HTML of the answer texts inside `root`, in order, without the copy buttons; null when there is none. */
export function answerHtml(root: HTMLElement | null): string | null {
  if (!root) return null;
  const parts = Array.from(root.querySelectorAll<HTMLElement>(`[${ANSWER_TEXT_ATTR}]`)).map((element) => {
    const copy = element.cloneNode(true) as HTMLElement;
    copy.querySelectorAll(`[${COPY_IGNORE_ATTR}]`).forEach((ignored) => ignored.remove());
    return copy.innerHTML;
  });
  const html = parts.join("\n");
  return html.trim() ? html : null;
}

/** A cell's text on one line: tabs and line breaks would split it into more cells or rows. */
function cellText(cell: HTMLTableCellElement): string {
  return (cell.textContent ?? "").replace(/[\t\r\n]+/g, " ").trim();
}

/** A table as tab-separated rows, as spreadsheets paste them: one row a line, one cell a column. */
export function tableText(table: HTMLTableElement): string {
  return Array.from(table.rows)
    .map((row) => Array.from(row.cells).map(cellText).join("\t"))
    .join("\n");
}

/** A table's HTML without the copy buttons, for apps that paste formatted tables. */
export function tableHtml(table: HTMLTableElement): string {
  const copy = table.cloneNode(true) as HTMLTableElement;
  copy.querySelectorAll(`[${COPY_IGNORE_ATTR}]`).forEach((ignored) => ignored.remove());
  return copy.outerHTML;
}
