import { describe, expect, it } from "vitest";

import { ANSWER_TEXT_ATTR, COPY_IGNORE_ATTR, answerHtml, tableHtml, tableText } from "@/lib/assistant/copy";

function answer(html: string): HTMLElement {
  const root = document.createElement("div");
  root.innerHTML = html;
  return root;
}

describe("copying an answer", () => {
  it("takes the answer texts as rendered, without the copy buttons and what is no text", () => {
    const root = answer(
      `<div ${ANSWER_TEXT_ATTR}><p><strong>Ergebnis</strong></p></div>` +
        `<div>a step list</div>` +
        `<div ${ANSWER_TEXT_ATTR}><div><div ${COPY_IGNORE_ATTR}><button>copy</button></div>` +
        `<table><tr><td>A</td></tr></table></div></div>`
    );
    const html = answerHtml(root) ?? "";
    expect(html).toContain("<strong>Ergebnis</strong>");
    expect(html).toContain("<table>");
    expect(html).not.toContain("a step list");
    expect(html).not.toContain("button");
    expect(answerHtml(answer("<div>no text</div>"))).toBeNull();
    expect(answerHtml(null)).toBeNull();
  });

  it("copies a table as rows of cells a spreadsheet pastes, a cell on one line", () => {
    const root = answer(
      "<table><thead><tr><th>Klasse</th><th>Einwohner</th></tr></thead>" +
        "<tbody><tr><td>A</td><td>2.760</td></tr><tr><td>keine\nKlasse</td><td>237</td></tr></tbody></table>"
    );
    const table = root.querySelector("table") as HTMLTableElement;
    expect(tableText(table)).toBe("Klasse\tEinwohner\nA\t2.760\nkeine Klasse\t237");
    expect(tableHtml(table)).toMatch(/^<table>[\s\S]*<\/table>$/);
  });
});
