import { describe, expect, it } from "vitest";

import {
  PENDING_VIEW_MS,
  dropPendingView,
  keepPendingView,
  takePendingView,
} from "@/lib/assistant/mapBridge";

describe("a view waiting for its project's map", () => {
  it("is taken once, the newest one, and not after it waited too long", () => {
    keepPendingView("p1", { mode: "2d" }, 1000);
    keepPendingView("p1", { mode: "3d" }, 2000);
    expect(takePendingView("p1", 3000)).toEqual({ mode: "3d" });
    expect(takePendingView("p1", 3000)).toBeNull();
    keepPendingView("p1", { mode: "2d" }, 0);
    expect(takePendingView("p1", PENDING_VIEW_MS + 1)).toBeNull();
    keepPendingView("p2", { mode: "2d" });
    dropPendingView("p2");
    expect(takePendingView("p2")).toBeNull();
  });
});
