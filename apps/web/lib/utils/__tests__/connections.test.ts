import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api/apiError";
import {
  addressCharactersRefused,
  audienceLabel,
  connectionSubtitle,
  failureOf,
  hasUserInfo,
  keyParamsIn,
  railSections,
  titleAsName,
  withoutKeyParams,
} from "@/lib/utils/connections";
import type { Connection, InspectResult } from "@/lib/validations/connection";

const connection = (overrides: Partial<Connection>): Connection => ({
  id: "00000000-0000-4000-8000-000000000001",
  name: "Connection",
  kind: "wms",
  url: "https://maps.example.org/wms",
  config: {},
  delivery: "browser",
  auth_kind: "none",
  allow_public: false,
  restricted: false,
  status: "ok",
  described_at: null,
  shared_with: { teams: [], organizations: [], users: [] },
  pinned: false,
  last_used_at: null,
  host: "maps.example.org",
  ...overrides,
});

/** Interpolates as i18next does, so the label's values are checked too. */
const t = (key: string, values?: Record<string, string>) =>
  key === "connection_shared_with" ? `Shared with ${values?.audience}` : key;

describe("railSections", () => {
  it("lists the pinned connections by name and keeps them out of Recent", () => {
    const items = [
      connection({ id: "a", name: "Zoning", pinned: true, last_used_at: "2026-11-05T10:00:00Z" }),
      connection({ id: "b", name: "Aerial", pinned: true }),
      connection({ id: "c", name: "Rivers", last_used_at: "2026-11-01T10:00:00Z" }),
    ];

    const { pinned, recent } = railSections(items);

    expect(pinned.map((c) => c.id)).toEqual(["b", "a"]);
    expect(recent.map((c) => c.id)).toEqual(["c"]);
  });

  it("keeps the three most recently used, newest first", () => {
    const items = [
      connection({ id: "a", last_used_at: "2026-11-01T10:00:00Z" }),
      connection({ id: "b", last_used_at: "2026-11-04T10:00:00Z" }),
      connection({ id: "c", last_used_at: "2026-11-03T10:00:00Z" }),
      connection({ id: "d", last_used_at: "2026-11-02T10:00:00Z" }),
    ];

    expect(railSections(items).recent.map((c) => c.id)).toEqual(["b", "c", "d"]);
  });

  it("leaves out connections never used, even with places to spare", () => {
    const items = [
      connection({ id: "a", last_used_at: null }),
      connection({ id: "b", last_used_at: "2026-11-01T10:00:00Z" }),
      connection({ id: "c" }),
    ];

    expect(railSections(items).recent.map((c) => c.id)).toEqual(["b"]);
    expect(railSections([connection({ id: "d" })]).recent).toEqual([]);
  });

  it("compares times, not their spelling", () => {
    const items = [
      // 09:30 UTC: older than a, though its text sorts after it.
      connection({ id: "b", last_used_at: "2026-11-05T10:30:00+01:00" }),
      connection({ id: "a", last_used_at: "2026-11-05T09:45:00Z" }),
    ];

    expect(railSections(items).recent.map((c) => c.id)).toEqual(["a", "b"]);
  });

  it("leaves the list it was given in its order", () => {
    const items = [
      connection({ id: "a", name: "B", pinned: true }),
      connection({ id: "b", name: "A", pinned: true }),
      connection({ id: "c", last_used_at: "2026-11-01T10:00:00Z" }),
      connection({ id: "d", last_used_at: "2026-11-02T10:00:00Z" }),
    ];

    railSections(items);

    expect(items.map((c) => c.id)).toEqual(["a", "b", "c", "d"]);
  });
});

describe("connectionSubtitle", () => {
  const PERSONAL = "00000000-0000-4000-8000-0000000000a1";
  const owned = (key: string, values?: Record<string, string>) =>
    key === "owned_by" ? `Owned by ${values?.name}` : key;

  it("names the owner of a connection outside the user's personal space after its host", () => {
    const shared = connection({
      space_id: "00000000-0000-4000-8000-0000000000a9",
      space_kind: "personal",
      space_name: "Lena Schmidt",
    });
    const team = connection({
      space_id: "00000000-0000-4000-8000-0000000000a2",
      space_kind: "team",
      space_name: "Planning",
    });

    expect(connectionSubtitle(shared, PERSONAL, owned)).toBe("maps.example.org · Owned by Lena Schmidt");
    expect(connectionSubtitle(team, PERSONAL, owned)).toBe("maps.example.org · Owned by Planning");
    expect(connectionSubtitle({ ...team, host: "" }, PERSONAL, owned)).toBe("Owned by Planning");
    // Where the line is cut short, the owner comes first.
    expect(connectionSubtitle(shared, PERSONAL, owned, true)).toBe(
      "Owned by Lena Schmidt · maps.example.org"
    );
  });

  it("says only the host of the user's own, of one without a space, and while the personal space is unknown", () => {
    const own = connection({ space_id: PERSONAL, space_kind: "personal", space_name: "Ana Roth" });
    const gallery = connection({ space_id: null, space_kind: null, space_name: null });
    const shared = connection({
      space_id: "00000000-0000-4000-8000-0000000000a9",
      space_kind: "personal",
      space_name: "Lena Schmidt",
    });

    expect(connectionSubtitle(own, PERSONAL, owned)).toBe("maps.example.org");
    expect(connectionSubtitle(gallery, PERSONAL, owned)).toBe("maps.example.org");
    expect(connectionSubtitle(shared, undefined, owned)).toBe("maps.example.org");
    // A space without a name names nobody either.
    expect(connectionSubtitle({ ...shared, space_name: null }, PERSONAL, owned)).toBe("maps.example.org");
  });
});

describe("audienceLabel", () => {
  it("names nobody for a connection with no grant", () => {
    expect(audienceLabel(connection({}), t)).toBeNull();
  });

  it("names organizations, then teams, then people", () => {
    const shared = connection({
      shared_with: {
        users: [{ id: "00000000-0000-4000-8000-000000000003", role: "connection-viewer", name: "Ana Roth" }],
        teams: [{ id: "00000000-0000-4000-8000-000000000002", role: "connection-viewer", name: "Planning" }],
        organizations: [
          { id: "00000000-0000-4000-8000-000000000004", role: "connection-viewer", name: "City of Example" },
        ],
      },
    });

    expect(audienceLabel(shared, t)).toBe("Shared with City of Example, Planning, Ana Roth");
  });

  it("skips a grant without a name, and names nobody when none has one", () => {
    const nameless = { id: "00000000-0000-4000-8000-000000000002", role: "connection-viewer", name: null };
    const named = { id: "00000000-0000-4000-8000-000000000003", role: "connection-editor", name: "Planning" };

    expect(
      audienceLabel(
        connection({ shared_with: { teams: [nameless, named], organizations: [], users: [] } }),
        t
      )
    ).toBe("Shared with Planning");
    expect(
      audienceLabel(connection({ shared_with: { teams: [nameless], organizations: [], users: [] } }), t)
    ).toBeNull();
  });

  it("reads an answer that lacks a bucket, as the unparsed list may", () => {
    const partial = {
      teams: [{ id: "00000000-0000-4000-8000-000000000002", role: "connection-viewer", name: "Planning" }],
    };

    expect(audienceLabel(connection({ shared_with: partial as Connection["shared_with"] }), t)).toBe(
      "Shared with Planning"
    );
    expect(
      audienceLabel(connection({ shared_with: undefined as unknown as Connection["shared_with"] }), t)
    ).toBeNull();
  });
});

describe("keyParamsIn", () => {
  it("names the key parameters of the hint list in the order the address has them", () => {
    expect(keyParamsIn("https://t.example.org/{z}/{x}/{y}.png?token=1&style=a&KEY=2")).toEqual([
      "token",
      "key",
    ]);
  });

  it("matches the names without regard to case and names each once", () => {
    expect(keyParamsIn("https://t.example.org/x?API_KEY=1&Access_Token=2&api_key=3")).toEqual([
      "api_key",
      "access_token",
    ]);
  });

  it("raises nothing for the other names a signed link uses", () => {
    expect(keyParamsIn("https://data.example.org/a.tif?sr=b&sig=c&st=1&sp=r&auth=x")).toEqual([]);
  });

  it("reads only the query, not the path or the fragment", () => {
    expect(keyParamsIn("https://t.example.org/token/{z}/{x}/{y}.png#key=1")).toEqual([]);
    expect(keyParamsIn("not an address")).toEqual([]);
  });
});

describe("withoutKeyParams", () => {
  it("drops every key parameter of the server's list and keeps the rest as typed", () => {
    expect(
      withoutKeyParams("https://t.example.org/{z}/{x}/{y}.png?apikey=abc&style=a%20b&X-Amz-Signature=s")
    ).toBe("https://t.example.org/{z}/{x}/{y}.png?style=a%20b");
  });

  it("leaves no question mark when nothing is left, and keeps the fragment", () => {
    expect(withoutKeyParams("https://geo.example.org/wms?token=1&sig=2#top")).toBe(
      "https://geo.example.org/wms#top"
    );
  });

  it("matches a spelling with dashes, underscores or an encoded name", () => {
    expect(withoutKeyParams("https://x.example.org/a?Subscription-Key=1&api%5Fkey=2&keep=1")).toBe(
      "https://x.example.org/a?keep=1"
    );
  });

  it("also drops the parameters named, in any spelling", () => {
    expect(withoutKeyParams("https://t.example.org/{z}/{x}/{y}.png?my-Key=abc&style=a", ["my_key"])).toBe(
      "https://t.example.org/{z}/{x}/{y}.png?style=a"
    );
  });

  it("returns an address without key parameters unchanged", () => {
    const address = "https://geo.example.org/wms?SERVICE=WMS&&map=/srv/a.map";
    expect(withoutKeyParams(address)).toBe(address);
  });
});

describe("hasUserInfo", () => {
  it("finds a user name or password before the host", () => {
    expect(hasUserInfo("https://user:pass@geo.example.org/wms")).toBe(true);
    expect(hasUserInfo("https://user@geo.example.org/wms")).toBe(true);
    expect(hasUserInfo("user:pass@geo.example.org/wms")).toBe(true);
    expect(hasUserInfo("//user:pass@geo.example.org/wms")).toBe(true);
  });

  it("ignores an @ after the host", () => {
    expect(hasUserInfo("https://geo.example.org/@team/wms?mail=a@example.org#b@c")).toBe(false);
    expect(hasUserInfo("https://geo.example.org/wms")).toBe(false);
  });
});

describe("titleAsName", () => {
  it("keeps a title of up to 255 characters as it is", () => {
    expect(titleAsName("Geoportal Musterstadt")).toBe("Geoportal Musterstadt");
    expect(titleAsName("a".repeat(255))).toBe("a".repeat(255));
  });

  it("cuts a longer title to 255 characters as core counts them, never half of one", () => {
    expect(titleAsName("a".repeat(254) + "𝔊".repeat(10))).toBe("a".repeat(254) + "𝔊");
  });
});

describe("failureOf", () => {
  const answer = (overrides: Partial<InspectResult>): InspectResult => ({
    state: "failed",
    need: [],
    fetched_by: "server",
    ...overrides,
  });

  it("takes the gateway's reason, and calls an unnamed one unrecognised", () => {
    expect(failureOf(answer({ failure: "refused_sign_in" }))).toBe("refused_sign_in");
    expect(failureOf(answer({}))).toBe("unrecognised");
  });

  it("reads documents still missing after the last round as unreachable", () => {
    expect(failureOf(answer({ state: "need_documents", need: ["https://geo.example.org/wms"] }))).toBe(
      "unreachable"
    );
  });
});

describe("addressCharactersRefused", () => {
  const goatlib = "The service address holds a backslash, a space or a control character";
  const core = "The service address contains a control character";

  it("reads the refusal from what the server says, a 400's detail or a 422's reasons alike", () => {
    for (const error of [
      new ApiError(400, goatlib),
      new ApiError(400, core),
      new ApiError(422, undefined, [goatlib]),
      new ApiError(422, undefined, ["A layer's address is text.", core]),
    ])
      expect(addressCharactersRefused(error)).toBe(true);
  });

  it("is false for any other refusal, whatever its status", () => {
    for (const error of [
      new ApiError(400, "Remove the key from the address"),
      new ApiError(422),
      new ApiError(422, undefined, ["A layer's address has at most 2083 characters."]),
      new Error("Failed to fetch"),
      undefined,
    ])
      expect(addressCharactersRefused(error)).toBe(false);
  });
});
