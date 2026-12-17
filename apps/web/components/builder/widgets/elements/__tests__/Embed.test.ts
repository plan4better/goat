import { describe, expect, it, vi } from "vitest";

import {
  embedDocument,
  embedHash,
  embedSandbox,
  embedUrl,
  selectedFilterValues,
} from "@/components/builder/widgets/elements/Embed";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

const cityFilter = (layer_id: number, ...names: string[]) => ({
  layer_id,
  filter: { op: "or", args: names.map((n) => ({ op: "=", args: [{ property: "name" }, n] })) },
});

describe("selectedFilterValues", () => {
  it("returns the values the filter widget selected on the configured layer and field", () => {
    const filters = [cityFilter(7, "Dresden", "Leipzig"), cityFilter(1, "Köln")];
    expect(selectedFilterValues(filters, 7, "name")).toEqual(["Dresden", "Leipzig"]);
  });

  it("ignores other fields and returns nothing without a layer or field", () => {
    const filters = [cityFilter(7, "Dresden")];
    expect(selectedFilterValues(filters, 7, "id")).toEqual([]);
    expect(selectedFilterValues(filters, undefined, "name")).toEqual([]);
    expect(selectedFilterValues(filters, 7, "")).toEqual([]);
  });
});

describe("embedUrl", () => {
  it("fills in the filter values and the link value, encoded", () => {
    expect(embedUrl("https://x.de/p?a={filter}&d={link}", ["Köln", "A&B, C"], "x y")).toBe(
      "https://x.de/p?a=K%C3%B6ln,A%26B%2C%20C&d=x%20y"
    );
    expect(embedUrl("https://x.de/p?a={filter}&d={link}", [], "")).toBe("https://x.de/p?a=&d=");
  });

  it("accepts only http(s) addresses", () => {
    expect(embedUrl("javascript:alert(1)", [], "")).toBeUndefined();
    expect(embedUrl("data:text/html,x", [], "")).toBeUndefined();
    expect(embedUrl("/map", [], "")).toBeUndefined();
    expect(embedUrl("https://", [], "")).toBeUndefined();
    expect(embedUrl(undefined, [], "")).toBeUndefined();
  });

  it("does not let a filter value choose the address", () => {
    expect(embedUrl("{filter}", ["https://evil.example"], "")).toBeUndefined();
  });
});

describe("embedDocument", () => {
  it("puts the values at the start of the head", () => {
    expect(embedDocument("<!doctype html><html><head><title>x</title></head></html>", ["Köln"], "a")).toBe(
      '<!doctype html><html><head><script>window.embed={"filter":["Köln"],"link":"a"}</script><title>x</title></head></html>'
    );
    expect(embedDocument("<p>Hi</p>", [], "")).toBe(
      '<!doctype html><script>window.embed={"filter":[],"link":""}</script><p>Hi</p>'
    );
    expect(embedDocument(" ", [], "")).toBeUndefined();
  });

  it("does not let a value break out of the script", () => {
    for (const value of ["</script><script>alert(1)</script>", "</SCRIPT><SCRIPT>alert(1)</SCRIPT>"]) {
      const html = embedDocument("<p></p>", [value], value) ?? "";
      // Every "<" in a value is escaped, so the document has only the one tag it puts in itself.
      expect(html.split("<").length - 1).toBe("<!doctype html><script></script><p></p>".split("<").length - 1);
    }
  });
});

describe("embedSandbox", () => {
  it("never gives HTML code an origin", () => {
    expect(embedSandbox(undefined, "https://goat.de")).not.toContain("allow-same-origin");
  });

  it("lets a page keep its origin only when that is not the app's own", () => {
    expect(embedSandbox("https://other.de/p", "https://goat.de")).toContain("allow-same-origin");
    expect(embedSandbox("https://goat.de/p", "https://goat.de")).not.toContain("allow-same-origin");
    expect(embedSandbox("https://other.de/p", "https://goat.de")).not.toContain("allow-top-navigation");
  });
});

describe("embedHash", () => {
  it("matches the link name, with or without a value", () => {
    expect(embedHash("#download", "download")).toEqual({ value: "" });
    expect(embedHash("#download=a%20b", "download")).toEqual({ value: "a b" });
    expect(embedHash("#downloads", "download")).toBeNull();
    expect(embedHash("#download=%", "download")).toBeNull();
    expect(embedHash("", undefined)).toBeNull();
  });
});
