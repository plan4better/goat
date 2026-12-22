import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { PopupBlock } from "@/lib/validations/layer";

import { PopupBlockRenderer } from "@/components/map/popover/PopupBlockRenderer";

/**
 * Display values are in the reader's language ("94,27"). Blocks that use a value as
 * data, a link or a badge's colour lookup, get it unformatted ("94.27").
 */
const shown = { area: "94,27" };
const plain = { area: "94.27" };

describe("PopupBlockRenderer", () => {
  it("builds a button link from the unformatted value", () => {
    const block = {
      id: "b",
      type: "button",
      label: "Open",
      url_template: "https://example.org/?area={{area}}",
      style: "link",
    } as unknown as PopupBlock;
    render(<PopupBlockRenderer block={block} valuesByColumn={shown} plainValuesByColumn={plain} />);
    expect(screen.getByRole("link").getAttribute("href")).toBe("https://example.org/?area=94.27");
  });

  it("looks up a badge colour by the unformatted value", () => {
    const block = {
      id: "c",
      type: "badge",
      field: "area",
      mode: "per_value",
      palette: { "94.27": "#ff0000" },
    } as unknown as PopupBlock;
    render(<PopupBlockRenderer block={block} valuesByColumn={shown} plainValuesByColumn={plain} />);
    expect(screen.getByText("94.27")).toHaveStyle({ backgroundColor: "#ff0000" });
  });

  it("shows text tokens in the reader's language", () => {
    const block = { id: "t", type: "text", html: "<p>{{area}} ha</p>" } as unknown as PopupBlock;
    render(<PopupBlockRenderer block={block} valuesByColumn={shown} plainValuesByColumn={plain} />);
    expect(screen.getByText("94,27 ha")).toBeTruthy();
  });
});
