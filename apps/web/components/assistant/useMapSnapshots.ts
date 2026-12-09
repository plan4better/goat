"use client";

import { useEffect, useRef } from "react";

import { getMapBridge } from "@/lib/assistant/mapBridge";
import { rememberSnapshot, sendSnapshot, snapshotRequests } from "@/lib/assistant/mapSnapshot";
import type { AssistantMessage } from "@/lib/assistant/types";

/** The asks this tab answered, by request: a chat mounts again when the dock expands, and a running answer replays. */
const answered = new Set<string>();

/** Tests: forget the asks answered, as a fresh tab would. */
export function resetAnsweredSnapshots(): void {
  answered.clear();
}

/**
 * Answers a running answer's ask for a picture of its map (`map.screenshot`): the open map page of its project takes
 * it, and the dock posts it back to the run; a page without its map drawn, or another page, says it has none, so the
 * run goes on at once. Never for the conversation as the chat mounted with it: those runs are over.
 */
export function useMapSnapshots(
  messages: AssistantMessage[],
  initialMessages: AssistantMessage[],
  conversationId: string
): void {
  const stored = useRef<Set<string> | null>(null);
  if (stored.current === null) {
    stored.current = new Set(snapshotRequests(initialMessages).map((request) => request.requestId));
  }
  useEffect(() => {
    for (const request of snapshotRequests(messages)) {
      if (stored.current?.has(request.requestId) || answered.has(request.requestId)) continue;
      answered.add(request.requestId);
      const bridge = getMapBridge(request.projectId ?? undefined);
      void (async () => {
        const blob = bridge ? await bridge.snapshot().catch(() => null) : null;
        if (blob) rememberSnapshot(request.requestId, blob);
        await sendSnapshot(conversationId, request, blob);
      })();
    }
  }, [messages, conversationId]);
}
