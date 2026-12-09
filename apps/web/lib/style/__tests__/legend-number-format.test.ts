// The legend honours the full number format (percent, abbreviate, sign, separators, prefix, suffix), and value forms
// (ramps and sizes) take a unit and a format for their end labels and samples.
import { describe, expect, it } from "vitest";

import { buildLegend, classFormat, rangeText } from "@/lib/style/legend";
import { formatNumberText } from "@/lib/style/numberFormat";

const WORDS = { under: "under", to: "to", andMore: "and more" };
const en = { locale: "en-US", words: WORDS };

describe("range labels read the full number format", () => {
  it("percent: a share of 1 reads as a percent, its decimals after it", () => {
    expect(rangeText({ from: 0.25, to: 0.5 }, { ...en, format: { percent: true } })).toBe("25% to 50%");
    expect(rangeText({ to: 0.125 }, { ...en, format: { percent: true, decimals: 1 } })).toBe("under 12.5%");
  });

  it("abbreviate: thousands and millions read short", () => {
    expect(rangeText({ from: 2500, to: 1_200_000 }, { ...en, format: { abbreviate: true } })).toBe(
      "2.5 k to 1.2 M"
    );
  });

  it("always show sign: positive limits carry a plus", () => {
    expect(rangeText({ from: -5, to: 10 }, { ...en, format: { always_show_sign: true } })).toBe("-5 to +10");
  });

  it("prefix, suffix and no separator still work, and the unit follows the last number", () => {
    expect(
      rangeText(
        { from: 1000, to: 2019 },
        { ...en, unit: "m", format: { thousands_separator: false, prefix: "~" } }
      )
    ).toBe("~1000 to ~2019 m");
  });

  it("a format without the new keys reads as before", () => {
    expect(rangeText({ from: 2800, to: 3600 }, { ...en, format: { decimals: 1 } })).toBe(
      "2,800.0 to 3,600.0"
    );
    expect(rangeText({ from: 0.0125, to: 0.5 }, en)).toBe("0.013 to 0.5");
  });

  it("with percent, shares that read the same percent get the decimals that read them apart", () => {
    const c = {
      method: "equal_interval",
      format: { percent: true },
      classes: [{ to: 0.001 }, { from: 0.001, to: 0.004 }, { from: 0.004 }],
    };
    expect(classFormat(c)).toEqual({ percent: true, decimals: 1 });
    expect(classFormat({ ...c, format: { percent: true, decimals: 0 } })).toEqual({
      percent: true,
      decimals: 0,
    });
    // classes that already read apart keep the format
    expect(classFormat({ ...c, classes: [{ to: 0.1 }, { from: 0.1, to: 0.4 }, { from: 0.4 }] })).toEqual({
      percent: true,
    });
  });
});

describe("formatNumberText is the one number formatter", () => {
  it("is what the legend uses", () => {
    expect(formatNumberText(0.5, { percent: true }, "en-US")).toBe("50%");
    expect(formatNumberText(1500, { abbreviate: true }, "en-US")).toBe("1.5 k");
  });
});

const ramp = (extra: object) => ({
  version: "1.0.0",
  kind: "vector",
  symbol: {
    fill: { color: { field: "share", palette: "colorbrewer:Blues", domain: [0, 0.6], ...extra } },
  },
});

describe("ramp ends and size samples carry the value form's unit and format", () => {
  it("a colour ramp section holds the unit and format of its form", () => {
    const legend = buildLegend(ramp({ unit: "%", format: { percent: true } }), {
      geometry: "polygon",
      zoom: 12,
    });
    const section = legend!.sections.find((s) => s.kind === "ramp");
    expect(section).toMatchObject({ kind: "ramp", unit: "%", format: { percent: true } });
  });

  it("a ramp without unit and format has none", () => {
    const legend = buildLegend(ramp({}), { geometry: "polygon", zoom: 12 });
    const section = legend!.sections.find((s) => s.kind === "ramp");
    expect(section).not.toHaveProperty("unit");
    expect(section).not.toHaveProperty("format");
  });

  it("a size section holds the unit and format of its form", () => {
    const doc = {
      version: "1.0.0",
      kind: "vector",
      symbol: {
        marker: {
          color: "#336699",
          size: {
            field: "pop",
            range: [4, 20],
            domain: [0, 1000],
            unit: "people",
            format: { abbreviate: true },
          },
        },
      },
    };
    const legend = buildLegend(doc, { geometry: "point", zoom: 12 });
    const section = legend!.sections.find((s) => s.kind === "sizes");
    expect(section).toMatchObject({ kind: "sizes", unit: "people", format: { abbreviate: true } });
  });
});
