import { describe, expect, it } from "vitest";

import { ApiError, apiErrorOf, detailOf, reasonsOf, statusOf } from "@/lib/api/apiError";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("apiErrorOf", () => {
  it("keeps the status and core's detail", async () => {
    const error = await apiErrorOf(json(400, { detail: "User has already been invited" }));
    expect(error).toBeInstanceOf(ApiError);
    expect(statusOf(error)).toBe(400);
    expect(detailOf(error)).toBe("User has already been invited");
  });

  it("keeps the status of an answer without a JSON body", async () => {
    const error = await apiErrorOf(new Response("Bad gateway", { status: 502 }));
    expect(statusOf(error)).toBe(502);
    expect(detailOf(error)).toBeUndefined();
  });

  it("drops a detail that is not text (validation errors)", async () => {
    const error = await apiErrorOf(json(422, { detail: [{ loc: ["body"], msg: "bad" }] }));
    expect(detailOf(error)).toBeUndefined();
    expect(reasonsOf(error)).toEqual([]);
  });

  it("keeps a validation error's value check messages as its reasons, never a missing field's", async () => {
    const error = await apiErrorOf(
      json(422, {
        detail: [
          { type: "missing", loc: ["body", "name"], msg: "Field required" },
          {
            type: "value_error",
            loc: ["body", "url"],
            msg: "Value error, The service address holds a backslash, a space or a control character",
          },
        ],
      })
    );
    expect(statusOf(error)).toBe(422);
    expect(detailOf(error)).toBeUndefined();
    expect(reasonsOf(error)).toEqual([
      "The service address holds a backslash, a space or a control character",
    ]);
    expect(reasonsOf(new Error("x"))).toEqual([]);
  });

  it("reads the status and detail of an SWR fetcher error too", () => {
    const fetcherError = Object.assign(new Error("x"), { status: 403, info: { detail: "no" } });
    expect(statusOf(fetcherError)).toBe(403);
    expect(detailOf(fetcherError)).toBe("no");
    expect(statusOf("nope")).toBeUndefined();
  });
});
