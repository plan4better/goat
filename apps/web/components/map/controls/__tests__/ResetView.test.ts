import { describe, expect, it } from "vitest";

import { resetUrl } from "@/components/map/controls/ResetView";

describe("resetUrl", () => {
  it("drops the viewer's position and keeps everything else", () => {
    expect(resetUrl("https://x.de/map/public/abc?loc=51.3,12.4,10z&lang=de")).toBe(
      "https://x.de/map/public/abc?lang=de"
    );
    expect(resetUrl("https://x.de/map/public/abc?loc=51.3,12.4,10z")).toBe("https://x.de/map/public/abc");
  });
});
