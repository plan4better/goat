import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { rememberSnapshot } from "@/lib/assistant/mapSnapshot";

import { AttachedImage, MapSnapshotImage } from "@/components/assistant/messages/ChatImage";

vi.mock("@/lib/assistant/http", () => ({
  assistantUrl: (path: string) => `https://assistant.test${path}`,
  authHeaders: async () => ({ Authorization: "Bearer t" }),
  assistantFetch: vi.fn(),
}));

const fetchMock = vi.fn(async () => ({
  ok: true,
  blob: async () => new Blob(["jpeg"], { type: "image/jpeg" }),
}));
const created = vi.fn(() => "blob:picture");
beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  URL.createObjectURL = created;
});
afterEach(() => {
  vi.unstubAllGlobals();
  fetchMock.mockClear();
});

describe("pictures in the chat", () => {
  it("shows an attached image with the user's sign-in, and the whole picture on a click", async () => {
    render(<AttachedImage conversationId="c1" documentId="d1" name="Bildschirmfoto.png" />);
    const thumbnail = await screen.findByRole("img", { name: "Bildschirmfoto.png" });
    expect(thumbnail.getAttribute("src")).toBe("blob:picture");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("https://assistant.test/conversations/c1/documents/d1/image");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer t");
    fireEvent.click(screen.getByRole("button", { name: "assistant_image_open" }));
    // The whole picture, in a dialog (the page behind it is hidden from it).
    const dialog = screen.getByRole("dialog");
    expect(dialog.querySelector("img")?.getAttribute("src")).toBe("blob:picture");
  });

  it("shows the map as the answer looked at it once this tab took the picture", () => {
    render(<MapSnapshotImage requestId="r9" />);
    expect(screen.queryByRole("img")).toBeNull();
    act(() => rememberSnapshot("r9", new Blob(["jpeg"], { type: "image/jpeg" })));
    expect(screen.getByRole("img", { name: "assistant_map_snapshot" })).toBeTruthy();
  });

  it("draws the map picture at the left of the answer, without the frame an attached picture has", async () => {
    render(
      <div style={{ display: "flex", flexDirection: "column" }}>
        <MapSnapshotImage requestId="r10" />
        <AttachedImage conversationId="c1" documentId="d2" name="Foto.png" />
      </div>
    );
    act(() => rememberSnapshot("r10", new Blob(["jpeg"], { type: "image/jpeg" })));
    await screen.findByRole("img", { name: "Foto.png" });
    const [map, photo] = screen.getAllByRole("button", { name: "assistant_image_open" });
    expect(getComputedStyle(map.parentElement!).alignSelf).toBe("flex-start");
    expect(getComputedStyle(map).borderStyle).toBe("none");
    expect(getComputedStyle(photo).borderStyle).toBe("solid");
  });
});
