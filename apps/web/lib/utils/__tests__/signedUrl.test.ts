import { describe, expect, it } from "vitest";

import { isSignedUrlExpired, signedUrlExpiry } from "@/lib/utils/signedUrl";

const link =
  "https://s3.example/goat/users/u/exports/feed.zip?X-Amz-Date=20261130T133624Z&X-Amz-Expires=86400";

describe("signed link expiry", () => {
  it("is the signing time plus the link's lifetime", () => {
    expect(signedUrlExpiry(link)?.toISOString()).toBe("2026-12-01T13:36:24.000Z");
  });

  it("has expired once that time has passed", () => {
    expect(isSignedUrlExpired(link, new Date("2026-12-01T13:36:23Z"))).toBe(false);
    expect(isSignedUrlExpired(link, new Date("2026-12-01T13:36:24Z"))).toBe(true);
  });

  it("never expires for a link that is not presigned", () => {
    expect(isSignedUrlExpired("https://example.com/report.pdf")).toBe(false);
    expect(isSignedUrlExpired("not a url")).toBe(false);
  });
});
