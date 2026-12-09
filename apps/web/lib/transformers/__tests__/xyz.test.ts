import { describe, expect, it } from "vitest";

import { oneSubdomain } from "@/lib/transformers/xyz";

describe("oneSubdomain", () => {
  it.each([
    ["https://{s}.tile.example.org/{z}/{x}/{y}.png", "https://a.tile.example.org/{z}/{x}/{y}.png"],
    ["https://{switch:t0,t1}.example.org/{z}/{x}/{y}.png", "https://t0.example.org/{z}/{x}/{y}.png"],
    ["https://{switch:a}.example.org/{z}/{x}/{y}.png", "https://a.example.org/{z}/{x}/{y}.png"],
    // The TMS row stays for whoever fills the template.
    ["https://tiles{switch:0,1}.example.org/{z}/{x}/{-y}.png", "https://tiles0.example.org/{z}/{x}/{-y}.png"],
    ["https://tile.example.org/{z}/{x}/{y}.png", "https://tile.example.org/{z}/{x}/{y}.png"],
  ])("takes %s as GOAT's server requests it", (template, filled) => {
    expect(oneSubdomain(template)).toBe(filled);
  });

  it("gives the host core and the gateway compare a sign-in with", () => {
    expect(new URL(oneSubdomain("https://{switch:t0,t1}.example.org/{z}/{x}/{y}.png")).hostname).toBe(
      "t0.example.org"
    );
  });
});
