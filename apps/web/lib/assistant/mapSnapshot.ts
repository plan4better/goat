// A picture of the map for GOAT AI's look at it before it answers (`map.screenshot`): the run asks with a
// `data-map-snapshot` part, the page takes the picture, and the dock posts it back to the run, which hands only what
// its model saw to the conversation.
import { assistantUrl, authHeaders } from "@/lib/assistant/http";
import type { AssistantMessage } from "@/lib/assistant/types";

/** The width a picture is cut down to: enough to read labels, small to send and to look at. */
export const SNAPSHOT_MAX_WIDTH = 1280;
/** How long a picture may take before the page says it has none. */
export const SNAPSHOT_TIMEOUT_MS = 4000;

/** What a map gives for its picture (MapLibre's map). */
export interface SnapshotMap {
  getCanvas(): HTMLCanvasElement;
  once(type: "render", listener: () => void): unknown;
  triggerRepaint(): void;
}

/**
 * The map as drawn, as a JPEG of at most `SNAPSHOT_MAX_WIDTH` pixels; null when it cannot be read. The canvas is
 * read in the frame it is drawn in: WebGL clears it afterwards.
 */
export function captureMap(map: SnapshotMap): Promise<Blob | null> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(null), SNAPSHOT_TIMEOUT_MS);
    const done = (blob: Blob | null) => {
      clearTimeout(timer);
      resolve(blob);
    };
    map.once("render", () => {
      try {
        const canvas = map.getCanvas();
        const scale = Math.min(1, SNAPSHOT_MAX_WIDTH / Math.max(canvas.width, 1));
        const out = document.createElement("canvas");
        out.width = Math.max(1, Math.round(canvas.width * scale));
        out.height = Math.max(1, Math.round(canvas.height * scale));
        const context = out.getContext("2d");
        if (!context) return done(null);
        context.drawImage(canvas, 0, 0, out.width, out.height);
        out.toBlob(done, "image/jpeg", 0.82);
      } catch (error) {
        console.error("Taking a picture of the map failed", error);
        done(null);
      }
    });
    map.triggerRepaint();
  });
}

/** A run's ask for a picture of its project's map. */
export interface SnapshotRequest {
  requestId: string;
  runId: string;
  projectId: string | null;
}

/** Every ask for a picture in `messages`, in order. */
export const snapshotRequests = (messages: AssistantMessage[]): SnapshotRequest[] =>
  messages.flatMap((message) =>
    message.role !== "assistant"
      ? []
      : message.parts.flatMap((part) =>
          part.type === "data-map-snapshot" && part.data?.request_id && part.data.run_id
            ? [
                {
                  requestId: part.data.request_id,
                  runId: part.data.run_id,
                  projectId: part.data.project_id ?? null,
                },
              ]
            : []
        )
  );

/** Hands the run its picture, or says the page has none (its map is not drawn); a failed post is logged. */
export async function sendSnapshot(conversationId: string, request: SnapshotRequest, blob: Blob | null) {
  const path = `/conversations/${conversationId}/runs/${request.runId}/snapshots/${request.requestId}`;
  try {
    await fetch(assistantUrl(blob ? path : `${path}?unavailable=true`), {
      method: "POST",
      headers: { ...(await authHeaders()), ...(blob ? { "Content-Type": blob.type || "image/jpeg" } : {}) },
      body: blob ?? undefined,
    });
  } catch (error) {
    console.error("Sending the picture of the map failed", error);
  }
}

/** The pictures this tab took for the runs' asks, by request: shown under the answer, never stored. */
const takenPictures = new Map<string, string>();
const listeners = new Set<() => void>();

/** Keeps a picture taken for an ask, for the answer to show it. */
export function rememberSnapshot(requestId: string, blob: Blob): void {
  takenPictures.set(requestId, URL.createObjectURL(blob));
  listeners.forEach((listener) => listener());
}

/** The picture taken for an ask in this tab, as an object URL; none after a reload or in another tab. */
export const snapshotPicture = (requestId: string): string | undefined => takenPictures.get(requestId);

export function subscribeSnapshots(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
