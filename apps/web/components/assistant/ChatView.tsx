"use client";

import { useChat } from "@ai-sdk/react";
import { Alert, Box, Button, CircularProgress, Stack, Typography, useTheme } from "@mui/material";
import type { ChatStatus } from "ai";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { refreshAssistantStatus } from "@/lib/api/assistant";
import { refreshCreditBalance } from "@/lib/api/usage";
import { announceRunEnd, lastAnswer, runEndOf } from "@/lib/assistant/announce";
import { type AskCardState, answersCard, askCardOf, askCardState, openAskCard } from "@/lib/assistant/ask";
import { type Translate, fitContext, plain, plainTranslate, stripContext } from "@/lib/assistant/chips";
import { refreshConversationLists } from "@/lib/assistant/conversations";
import {
  MAX_DOCUMENTS_PER_CONVERSATION,
  MAX_DOCUMENT_MIB,
  MAX_DOCUMENT_PAGES,
  MAX_IMAGE_MEGAPIXELS,
  attachDocument,
  attachErrorKey,
  isAttachable,
  listDocuments,
  removeDocument,
} from "@/lib/assistant/documents";
import { AssistantApiError, assistantErrorKey, toRequestError } from "@/lib/assistant/errors";
import { getMapBridge } from "@/lib/assistant/mapBridge";
import {
  type AskInComposer,
  type QueuedMessage,
  addPendingRun,
  clearAskChoices,
  clearFirstMessage,
  getAskInComposer,
  getDraft,
  listenForDocumentDrops,
  removePendingRun,
  saveDraft,
  setAskInComposer,
  setDockState,
  takeHandedOverFiles,
  useActiveSurface,
  useDockState,
} from "@/lib/assistant/store";
import { cancelAssistantRun, createAssistantTransport, fetchConversation } from "@/lib/assistant/transport";
import type {
  AnswerFeedback,
  AskAnswer,
  AssistantMessage,
  ConversationDocument,
  Locale,
  PageContext,
} from "@/lib/assistant/types";

import { useAiCredits } from "@/hooks/assistant/useAiCredits";

import AskPanel from "@/components/assistant/AskPanel";
import Composer, { UnsentMessages } from "@/components/assistant/Composer";
import { useDockActions } from "@/components/assistant/DockActions";
import QueuedItem from "@/components/assistant/QueuedItem";
import DockNote from "@/components/assistant/messages/DockNote";
import MessageList from "@/components/assistant/messages/MessageList";
import {
  composerFooterSx,
  focusRing,
  mutedText,
  neutralPillSx,
  pillButtonSx,
} from "@/components/assistant/styles";
import { useComposerContext } from "@/components/assistant/useComposerContext";
import { useFitRunResults } from "@/components/assistant/useFitRunResults";
import { useFollowMapEdits } from "@/components/assistant/useFollowMapEdits";
import { useFollowStyleEdits } from "@/components/assistant/useFollowStyleEdits";
import { useFollowTypedUndo } from "@/components/assistant/useFollowTypedUndo";
import { useFollowWorkflowEdits } from "@/components/assistant/useFollowWorkflowEdits";
import { useLayerAddRefresh } from "@/components/assistant/useLayerAddRefresh";
import { useMapSnapshots } from "@/components/assistant/useMapSnapshots";
import { useOpenCreatedWorkflows } from "@/components/assistant/useOpenCreatedWorkflows";
import { useWorkflowRunRefresh } from "@/components/assistant/useWorkflowRunRefresh";

/** How long Stop waits for the server's own end of the run before it drops the connection. */
export const STOP_GRACE_MS = 5000;
const STOP_POLL_MS = 50;

export type ReadOnlyReason =
  | { kind: "elsewhere"; projectId: string; projectName: string | null }
  | { kind: "lost" };

export interface ChatViewProps {
  conversationId: string;
  title: string;
  /** The project the conversation is bound to; null while unbound. */
  projectId: string | null;
  projectName: string | null;
  initialMessages: AssistantMessage[];
  /** The user's ratings of the loaded answers, by answer id. */
  initialFeedback?: Record<string, AnswerFeedback>;
  activeRunId: string | null;
  /** Re-attach to the active run on mount (a fresh chat only, Global Constraints). */
  resume: boolean;
  readOnly: ReadOnlyReason | null;
  /** The page's project is not known yet: neither the composer nor a read-only notice. */
  waiting?: boolean;
  /** The message that created this conversation, sent once on mount. */
  firstMessage: { text: string; context: PageContext | null } | null;
  /** The first message went out (the parent stops passing it). */
  onFirstMessageSent?: () => void;
  /** Remount with fresh state after a dropped connection. */
  onReconnect: () => void;
  /** The server bound the conversation to a project (a send from a project page, or a 409 naming it). */
  onBound?: (projectId: string, projectName: string | null) => void;
  /**
   * The server refused a request because the user lost access to a project of
   * the conversation. `messages` is what the chat holds then, without a refused send.
   */
  onAccessLost?: (messages: AssistantMessage[]) => void;
  big?: boolean;
}

/** Everything from the newest user message on: what the server refused to store. */
export function dropLastUserMessage(list: AssistantMessage[]): AssistantMessage[] {
  for (let index = list.length - 1; index >= 0; index -= 1) {
    if (list[index].role === "user") return list.slice(0, index);
  }
  return list;
}

const hasRunStatus = (message: AssistantMessage | undefined) =>
  !!message && message.role === "assistant" && message.parts.some((part) => part.type === "data-run-status");

const isBusy = (status: ChatStatus) => status === "submitted" || status === "streaming";

/** The ids of the files the messages went with (their `data-documents` parts). */
function sentDocumentIds(messages: AssistantMessage[]): Set<string> {
  const ids = new Set<string>();
  for (const message of messages) {
    for (const part of message.parts) {
      if (part.type === "data-documents") part.data.forEach((document) => ids.add(document.id));
    }
  }
  return ids;
}

/** How a card stands in a stored conversation; null when the conversation holds no such card. */
function storedCardState(messages: AssistantMessage[], cardId: string): AskCardState | null {
  const index = messages.findIndex(
    (message) =>
      message.role === "assistant" &&
      message.parts.some((part) => part.type === "data-ask" && askCardOf(part.data)?.card_id === cardId)
  );
  return index < 0 ? null : askCardState(messages, index, cardId);
}

/** The run of this conversation ended: forget it as pending, refresh the history (titles), announce it. */
function endRun(conversationId: string, message: AssistantMessage, title: string, t: Translate): void {
  removePendingRun(conversationId);
  void refreshConversationLists();
  void announceRunEnd({ conversationId, messageId: message.id, title, status: runEndOf(message) }, t);
}

function ReadOnlyNotice({ reason }: { reason: ReadOnlyReason }) {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const actions = useDockActions();
  const newHere = (
    <Button
      variant="outlined"
      color="inherit"
      size="small"
      onClick={actions.newConversationHere}
      sx={neutralPillSx(theme)}>
      {t("assistant_new_here")}
    </Button>
  );
  if (reason.kind === "lost") {
    return (
      <Stack gap="10px" alignItems="flex-start">
        <DockNote tone="info">{t("assistant_lost_access")}</DockNote>
        {newHere}
      </Stack>
    );
  }
  return (
    <Stack gap="10px">
      <Typography sx={{ fontSize: 13, lineHeight: 1.5, color: mutedText }}>
        {reason.projectName
          ? t("assistant_readonly_elsewhere", plain({ name: reason.projectName }))
          : t("assistant_readonly_elsewhere_unnamed")}
      </Typography>
      <Stack direction="row" gap="8px" flexWrap="wrap">
        <Button
          variant="contained"
          size="small"
          onClick={() => void actions.openInProject(reason.projectId)}
          sx={{ ...pillButtonSx, "&&": { ...pillButtonSx["&&"], px: "18px" } }}>
          {t("assistant_open_in_project")}
        </Button>
        {newHere}
      </Stack>
    </Stack>
  );
}

/**
 * One conversation with AI SDK v7 `useChat`. Mounted per conversation (and
 * per reconnect): the parent keys it, so a chat never carries state from
 * another conversation or from before a dropped connection.
 */
export default function ChatView(props: ChatViewProps) {
  const { conversationId } = props;
  const { t, i18n } = useTranslation("common");
  const dock = useDockState();
  const surface = useActiveSurface();
  const composer = useComposerContext(conversationId);
  const credits = useAiCredits();
  const activeRun = useRef(props.activeRunId);
  const locale = useRef<Locale>("en");
  const lastSent = useRef("");
  const sentFirst = useRef(false);
  /**
   * Set while a request of ours is out: only its refusal may undo a message (a
   * resume never does). "queued" when it carries the queued message, "answer"
   * when it carries an ask card's answer.
   */
  const inFlight = useRef<"send" | "queued" | "answer" | null>(null);
  /**
   * Set while a send waits for the map page's pending style saves: a further
   * send waits, and a typed message is queued, as while an answer runs.
   */
  const settling = useRef(false);
  const [settlePending, setSettlePending] = useState(false);
  /** The project an unbound conversation becomes bound to when the server accepts the send. */
  const pendingBind = useRef<{ projectId: string; name: string | null } | null>(null);
  /** A TypeError the AI SDK did not recognise as a dropped connection (Safari: "Load failed"). */
  const brokeOff = useRef(false);
  const statusRef = useRef<ChatStatus>("ready");
  const scrollRef = useRef<HTMLDivElement>(null);
  // Restored after a remount (expanding or collapsing the dock); see `saveDraft`.
  const [draft, setDraft] = useState(() => getDraft(conversationId)?.text ?? "");
  const changeDraft = (value: string) => {
    setDraft(value);
    saveDraft(conversationId, { text: value });
  };
  // Sent while an answer ran: kept next to the draft, so a remount still shows it.
  const [queued, setQueuedState] = useState<QueuedMessage | null>(
    () => getDraft(conversationId)?.queued ?? null
  );
  const setQueued = (value: QueuedMessage | null) => {
    setQueuedState(value);
    saveDraft(conversationId, { queued: value });
  };
  // Files attached for the next message (uploaded already), kept with the draft. One a stored
  // message went with is not offered again.
  const [documents, setDocumentsState] = useState<ConversationDocument[]>(() => {
    const sent = sentDocumentIds(props.initialMessages);
    return (getDraft(conversationId)?.documents ?? []).filter((document) => !sent.has(document.id));
  });
  const updateDocuments = (change: (current: ConversationDocument[]) => ConversationDocument[]) =>
    setDocumentsState((current) => {
      const next = change(current);
      saveDraft(conversationId, { documents: next });
      return next;
    });
  /**
   * The ids of the conversation's files, sent or not: the service's list, the draft's
   * and those attached since. What counts against MAX_DOCUMENTS_PER_CONVERSATION.
   */
  const [heldDocuments, setHeldDocuments] = useState<ReadonlySet<string>>(
    () => new Set(documents.map((document) => document.id))
  );
  /** Files removed in this chat: a list read before the removal does not bring them back. */
  const removedDocuments = useRef(new Set<string>());
  const [uploading, setUploading] = useState<{ key: string; name: string }[]>([]);
  const attach = async (files: File[]) => {
    for (const file of files) {
      if (!isAttachable(file)) {
        toast.error(t("assistant_document_unsupported"));
        continue;
      }
      if (file.size > MAX_DOCUMENT_MIB * 1024 * 1024) {
        toast.error(t("assistant_document_too_large", { mb: MAX_DOCUMENT_MIB }));
        continue;
      }
      const key = `${file.name}:${file.size}:${Date.now()}:${Math.random()}`;
      setUploading((current) => [...current, { key, name: file.name }]);
      try {
        const document = await attachDocument(conversationId, file);
        setHeldDocuments((current) => new Set(current).add(document.id));
        // The conversation's list may have brought it already.
        updateDocuments((current) =>
          current.some((held) => held.id === document.id) ? current : [...current, document]
        );
      } catch (error) {
        const code = error instanceof AssistantApiError ? error.code : undefined;
        toast.error(
          t(attachErrorKey(code), {
            mb: MAX_DOCUMENT_MIB,
            pages: MAX_DOCUMENT_PAGES,
            megapixels: MAX_IMAGE_MEGAPIXELS,
            count: MAX_DOCUMENTS_PER_CONVERSATION,
          })
        );
      } finally {
        setUploading((current) => current.filter((upload) => upload.key !== key));
      }
    }
  };
  const detach = (documentId: string) => {
    removedDocuments.current.add(documentId);
    setHeldDocuments((current) => new Set([...current].filter((id) => id !== documentId)));
    updateDocuments((current) => current.filter((document) => document.id !== documentId));
    // A file not sent yet is only a scratch file: removing the chip deletes it.
    void removeDocument(conversationId, documentId).catch(() => undefined);
  };
  const attachRef = useRef(attach);
  attachRef.current = attach;
  useEffect(() => {
    // Files the new conversation's composer handed over, and files dropped on the dock.
    const handedOver = takeHandedOverFiles(conversationId);
    if (handedOver.length) void attachRef.current(handedOver);
    return listenForDocumentDrops((files) => void attachRef.current(files));
  }, [conversationId]);
  /** Adds `text` to the queued message (before or after its text), or queues it. */
  const queue = (
    text: string,
    { reason = null, first = false }: { reason?: string | null; first?: boolean } = {}
  ) => {
    // The store, not the state: a callback of an older render may call this.
    const current = getDraft(conversationId)?.queued?.text;
    setQueued({ text: current ? (first ? `${text}\n${current}` : `${current}\n${text}`) : text, reason });
  };
  /**
   * Send the queued message once nothing runs: set when an answer ended
   * normally, or by "Send now". A failed or stopped answer does not set it.
   */
  const [releaseQueued, setReleaseQueued] = useState(false);
  /** The queued message's send was refused: its item shows the reason, the transcript does not. */
  const [queueRefused, setQueueRefused] = useState(false);
  /** A Stop is under way; a send now could be cancelled by its late second cancel. */
  const [stopping, setStopping] = useState(false);
  const [disconnected, setDisconnected] = useState(false);
  const [stopError, setStopError] = useState<string | null>(null);
  /**
   * Stop was pressed before the server started the run: that cancel may have
   * found no run to stop, so it is sent again once the stream starts.
   */
  const cancelAgain = useRef(false);
  /** Set by a send: once the server accepts it, the history is read again (it shows the run). */
  const refreshOnAccept = useRef(false);
  /** The composer's chips and sources clear only when the server accepted a message of the composer's. */
  const resetOnAccept = useRef(false);
  /** The ids of the files the message on its way went with: they leave the draft once the server takes it. */
  const documentsOnAccept = useRef<string[]>([]);
  /** The open ask card the message on its way answers or passes over: its picks go once the server takes it. */
  const passedCard = useRef<string | null>(null);
  // Resume is decided at mount: useChat would resume a live chat if it turned true later.
  const [resume] = useState(props.resume);
  /**
   * The run this chat resumed at mount is replaying (a page load, a reconnect):
   * a card it brings was open already, so it does not take the focus. It ends
   * with that run, or with a send of this chat.
   */
  const replaying = useRef(props.resume);
  const replayRan = useRef(false);

  useEffect(() => {
    locale.current = i18n.language?.startsWith("de") ? "de" : "en";
  }, [i18n.language]);

  // One transport per conversation; the run id and the language are read when used.
  const transport = useMemo(
    () =>
      createAssistantTransport(conversationId, {
        getActiveRunId: () => activeRun.current,
        getLocale: () => locale.current,
      }),
    [conversationId]
  );

  const reportBinding = () => {
    const binding = pendingBind.current;
    pendingBind.current = null;
    if (binding) props.onBound?.(binding.projectId, binding.name);
  };

  /**
   * The server accepted the send: it bound the conversation, the history marks
   * it as running, and after a message of the composer's the composer starts afresh.
   */
  const accepted = () => {
    reportBinding();
    if (refreshOnAccept.current) {
      refreshOnAccept.current = false;
      void refreshConversationLists();
    }
    if (resetOnAccept.current) {
      resetOnAccept.current = false;
      composer.reset();
      // They went with the message; a file attached or put back since stays for the next one.
      const sent = documentsOnAccept.current;
      updateDocuments((current) => current.filter((document) => !sent.includes(document.id)));
    }
    if (passedCard.current) {
      clearAskChoices(passedCard.current);
      passedCard.current = null;
    }
  };

  const { messages, sendMessage, stop, status, error, setMessages, clearError } = useChat<AssistantMessage>({
    id: conversationId,
    messages: props.initialMessages,
    resume,
    transport,
    onError: (err) => {
      const refused = toRequestError(err);
      /** The chat's messages now, read from the chat itself (this callback's render may be older). */
      let live: AssistantMessage[] | null = null;
      if (refused && inFlight.current) {
        // Refused before anything was stored: the message is not part of the
        // conversation. Its text, chips and sources go back into the composer;
        // a queued message goes back into the queue, ahead of what was queued since.
        setMessages((list) => (live = dropLastUserMessage(list)));
        // A refused answer leaves the composer as it is: with its message dropped, the card is open again.
        if (inFlight.current === "queued") {
          queue(lastSent.current, { reason: assistantErrorKey(refused), first: true });
          setQueueRefused(true);
        } else if (inFlight.current === "send") changeDraft(lastSent.current);
        // The server refuses an answer that no longer fits its card (answered
        // already, in another tab): the stored conversation shows how it stands.
        if (inFlight.current === "answer" && refused.code === "invalid_answer") {
          toast.info(t("assistant_ask_cannot_answer"));
          props.onReconnect();
        }
        removePendingRun(conversationId);
        pendingBind.current = null;
        refreshOnAccept.current = false;
        resetOnAccept.current = false;
        passedCard.current = null;
        if (refused.code === "conversation_bound" && refused.projectId)
          props.onBound?.(refused.projectId, null);
      } else if (!refused && err instanceof TypeError) {
        brokeOff.current = true;
      }
      if (refused?.code === "ai_credits_used_up") {
        // The composer gives way to the used-up line at once; the balance read again keeps it there.
        setDockState({
          aiCreditsUsedUp: { resetsOn: refused.resetsOn ?? null, onTrial: refused.onTrial ?? false },
        });
        void refreshCreditBalance();
        // The refusal holds only while /status says GOAT AI answers, which a 402 proves.
        void refreshAssistantStatus();
      }
      if (refused?.code === "project_access_lost") {
        if (live === null) setMessages((list) => (live = list));
        props.onAccessLost?.(live ?? []);
      }
    },
    onFinish: ({ message, isDisconnect, isAbort, isError }) => {
      replaying.current = false;
      inFlight.current = null;
      activeRun.current = null;
      cancelAgain.current = false;
      // The server answered with parts: it accepted the run, so it bound the conversation.
      if (message.role === "assistant" && message.parts.length > 0) accepted();
      pendingBind.current = null;
      refreshOnAccept.current = false;
      resetOnAccept.current = false;
      passedCard.current = null;
      if (isDisconnect || brokeOff.current) {
        brokeOff.current = false;
        // The run goes on server side; a reconnect (fresh chat) shows the rest.
        setDisconnected(true);
        return;
      }
      // A connection this view dropped itself (closed dock, other conversation)
      // or a refused request did not end the run.
      const ended = (!isAbort && !isError) || hasRunStatus(message);
      if (ended && message.role === "assistant") {
        // The answer may have used AI credits: the ring shows the pool as it is now.
        void refreshCreditBalance();
        // React escapes the title itself; the toast takes a plain string.
        endRun(
          conversationId,
          message,
          props.title || lastSent.current || t("assistant_untitled"),
          plainTranslate(t)
        );
        // Only an answer that ended normally sends the queued message by itself.
        if (runEndOf(message) === "succeeded" && getDraft(conversationId)?.queued) setReleaseQueued(true);
      }
    },
  });

  /** Read when the conversation's files arrive: the messages then, and whether they show which files went. */
  const filesSeen = useRef({ messages, lost: false });
  // After lost access the messages hold the user's words only, not the files they went with.
  filesSeen.current = { messages, lost: props.readOnly?.kind === "lost" };
  useEffect(() => {
    let alive = true;
    // The draft lives in memory: files attached before a reload are still the conversation's.
    // Those no message went with come back as chips; all of them count against the limit.
    listDocuments(conversationId).then(
      (stored) => {
        if (!alive || filesSeen.current.lost) return;
        const kept = stored.filter((document) => !removedDocuments.current.has(document.id));
        setHeldDocuments((current) => new Set([...current, ...kept.map((document) => document.id)]));
        const sent = sentDocumentIds(filesSeen.current.messages);
        const unsent = kept.filter((document) => !sent.has(document.id));
        if (!unsent.length) return;
        setDocumentsState((current) => {
          const added = unsent.filter((document) => !current.some((held) => held.id === document.id));
          if (!added.length) return current;
          const next = [...added, ...current];
          saveDraft(conversationId, { documents: next });
          return next;
        });
      },
      // Not known: the composer goes on with the draft's files.
      () => undefined
    );
    return () => {
      alive = false;
    };
  }, [conversationId]);

  const busy = isBusy(status);
  /** The conversation's open ask card, from its messages alone. */
  const liveCard = openAskCard(messages);
  const liveId = liveCard?.card_id ?? null;
  /** The open card the dock asks with: none while the page's project is not known, or in a read-only conversation. */
  const openCard = props.waiting || props.readOnly ? null : liveCard;
  const openId = openCard?.card_id ?? null;
  // A workflow the running answer creates opens in the editor when the page allows.
  useOpenCreatedWorkflows(messages, props.initialMessages);
  // A workflow the running answer edits loads in the open editor.
  useFollowWorkflowEdits(messages, props.initialMessages);
  // A style the running answer edits is drawn by the open map and taken by its open style editor.
  useFollowStyleEdits(messages, props.initialMessages);
  // What the running answer changes of the map is read again by the open map page, and a view it asks for is shown.
  useFollowMapEdits(messages, props.initialMessages);
  useMapSnapshots(messages, props.initialMessages, conversationId);
  // What a typed undo of the running answer wrote back is followed as the Undo button's reply is.
  useFollowTypedUndo(messages, props.initialMessages);
  // The page reads the job lists (the Workflows canvas) and layers that a run changes.
  useWorkflowRunRefresh(messages, props.initialMessages);
  // The map shows the result of a run the answer started when it shows none of it yet.
  useFitRunResults(messages, props.initialMessages, props.projectId);
  // The page reads the project's layers again when an answer adds a dataset to it.
  useLayerAddRefresh(messages, props.initialMessages);
  useEffect(() => {
    statusRef.current = status;
    if (replaying.current) {
      // The replay ran and has stopped (it found no run, or the run ended).
      if (isBusy(status)) replayRan.current = true;
      else if (replayRan.current) replaying.current = false;
    }
    if (status !== "streaming") return;
    // Streaming means the server accepted the send (or the replay began).
    accepted();
    if (cancelAgain.current) {
      cancelAgain.current = false;
      void cancelAssistantRun(conversationId).catch(() => undefined);
    }
  });

  const send = async (
    text: string,
    context: PageContext | null,
    { fromQueue = false, answer }: { fromQueue?: boolean; answer?: AskAnswer } = {}
  ) => {
    const trimmed = text.trim();
    if (!trimmed || busy || settling.current) return;
    lastSent.current = trimmed;
    replaying.current = false;
    inFlight.current = fromQueue ? "queued" : answer ? "answer" : "send";
    const pageProject = context && "project_id" in context ? context.project_id : null;
    pendingBind.current =
      !props.projectId && pageProject
        ? { projectId: pageProject, name: surface?.project?.name ?? null }
        : null;
    // Cleared at once so a remount while the request is out shows no stale text;
    // a refusal puts it back (onError). A queued message or an answer leaves what the user types meanwhile.
    if (fromQueue) setQueued(null);
    else if (!answer) changeDraft("");
    setQueueRefused(false);
    setStopError(null);
    setDisconnected(false);
    cancelAgain.current = false;
    refreshOnAccept.current = true;
    // An answer is not the composer's message: the draft's sources and chips stay.
    resetOnAccept.current = !answer;
    passedCard.current = answer ? answer.card_id : openId;
    // The open map page's pending style saves go first, so the answer reads the styles the user sees. A wait cut
    // short (time up, a failed save, the chat closed meanwhile) still sends.
    const bridge = surface?.project ? getMapBridge(surface.project.id) : null;
    if (bridge) {
      settling.current = true;
      setSettlePending(true);
      try {
        await bridge.settle();
      } catch {
        // The saves stay with the page; the message goes out.
      } finally {
        settling.current = false;
        setSettlePending(false);
      }
    }
    addPendingRun({
      conversationId,
      title: props.title || trimmed.slice(0, 80),
      since: Date.now(),
      // RunWatcher announces only a newer answer than this one.
      knownAnswerId: lastAnswer(messages)?.id ?? null,
    });
    const parts: AssistantMessage["parts"] = [{ type: "text", text: trimmed }];
    if (context) parts.push({ type: "data-context", data: context });
    // Files attached for this message go with it; an answer to a card leaves them for the next.
    const attached = answer ? [] : documents;
    documentsOnAccept.current = attached.map((document) => document.id);
    if (attached.length)
      parts.push({
        type: "data-documents",
        data: attached.map((document) => ({
          id: document.id,
          name: document.name,
          pages: document.page_count,
          media_type: document.media_type,
        })),
      });
    // The answer rides on the message's metadata: its card reads itself answered at once.
    const metadata = {
      ...(answer ? { answer } : {}),
      ...(attached.length ? { documents: attached.map((document) => document.id) } : {}),
    };
    await sendMessage(Object.keys(metadata).length ? { parts, metadata } : { parts }, {
      body: { context },
    });
  };
  // Read through a ref: `send` is new on every render, and the first-message
  // timer below must be armed once, not again on each render.
  const sendRef = useRef(send);
  const firstSentRef = useRef(props.onFirstMessageSent);
  const contextRef = useRef(composer.context);
  useEffect(() => {
    sendRef.current = send;
    firstSentRef.current = props.onFirstMessageSent;
    contextRef.current = composer.context;
  });

  /**
   * Set when this chat unmounts. A Stop still waiting then gives up without a
   * late cancel: the reopened conversation may run a new answer by then. An
   * answer whose stored conversation was being read is not sent.
   */
  const unmounted = useRef(false);
  /** Set while an ask card's answer is on its way; a second Send waits. */
  const answering = useRef(false);
  const [answerPending, setAnswerPending] = useState(false);
  /**
   * Sends an ask card's answer as the next message, with the page's own context:
   * the draft's sources and removed chips belong to the draft. The stored
   * conversation is read first: when another tab answered the card meanwhile, or
   * passed it over with a typed reply, nothing goes out and the chat loads
   * again, so the card shows how it stands.
   */
  const sendAnswer = async (answer: AskAnswer, text: string) => {
    if (answering.current || busy || stopping || settling.current) return;
    answering.current = true;
    setAnswerPending(true);
    const page = stripContext(surface ? surface.getContext() : null, new Set());
    const context = page && fitContext(page);
    try {
      let stored: AssistantMessage[] | null = null;
      try {
        stored = (await fetchConversation(conversationId)).messages;
      } catch {
        // Not known: the answer goes out, and a refusal shows as for any message.
      }
      // Closed meanwhile (another conversation, a reload): nothing goes out, nothing is announced.
      if (unmounted.current) return;
      const answered = !!stored && answersCard(stored, answer.card_id);
      if (stored && (answered || storedCardState(stored, answer.card_id)?.superseded)) {
        toast.info(t(answered ? "assistant_ask_already_answered" : "assistant_ask_passed_over"));
        props.onReconnect();
        return;
      }
      // The send of the newest render, which sees the chat as it is after the read.
      await sendRef.current(text, context, { answer });
    } finally {
      answering.current = false;
      setAnswerPending(false);
    }
  };

  /**
   * Send in the panel: the answer goes out, and the panel gives way to the
   * composer. The card in the transcript, which turns "Answered", takes the
   * focus, so it does not fall back to the page. The chat does the scrolling.
   */
  const answerCard = (answer: AskAnswer, text: string) => {
    scrollRef.current
      ?.querySelector<HTMLElement>(`[data-ask-card=${JSON.stringify(answer.card_id)}]`)
      ?.focus({ preventScroll: true });
    void sendAnswer(answer, text);
  };

  /**
   * Why the composer holds the open card instead of the panel (see
   * `AskInComposer`). Kept in the store for a chat mounted again; the state renders a change.
   */
  const [heldFor, setHeldFor] = useState<{ cardId: string; why: AskInComposer | null } | null>(null);
  const inComposer = !openId ? null : heldFor?.cardId === openId ? heldFor.why : getAskInComposer(openId);
  const holdInComposer = (cardId: string, why: AskInComposer | null) => {
    setAskInComposer(cardId, why);
    setHeldFor({ cardId, why });
  };
  /** "Reply in text instead" hands the composer the focus as it takes the panel's place. */
  const [focusComposer, setFocusComposer] = useState(false);
  useEffect(() => {
    if (focusComposer) setFocusComposer(false);
  }, [focusComposer]);
  /** The panel opens during the session (a card that came, the way back): it takes the focus. */
  const [focusPanel, setFocusPanel] = useState(false);
  const replyInText = (cardId: string) => {
    holdInComposer(cardId, "reply");
    setFocusComposer(true);
  };
  const answerQuestions = (cardId: string) => {
    holdInComposer(cardId, null);
    setFocusPanel(true);
  };
  /** Raised by the transcript's waiting line: the panel moves the focus in. */
  const [panelFocusRequest, setPanelFocusRequest] = useState(0);
  const footerRef = useRef<HTMLDivElement>(null);
  /**
   * The card last seen open in the messages. One that opens during the session
   * (it came, or a refused answer opened it again) takes the focus into the
   * panel; one that comes while the person types in the composer stays with
   * the composer. A card that was open already (a reload, a remount, access
   * back, the replay of a resumed run) leaves the focus be. Decided before the
   * paint, so the panel does not flash.
   */
  const [seen, setSeen] = useState(liveId);
  useLayoutEffect(() => {
    if (seen === liveId) return;
    setSeen(liveId);
    if (!openId) return;
    const active = document.activeElement;
    if (draft.trim() && active instanceof HTMLTextAreaElement && footerRef.current?.contains(active)) {
      setAskInComposer(openId, "typing");
      setHeldFor({ cardId: openId, why: "typing" });
    } else if (!getAskInComposer(openId) && !replaying.current) setFocusPanel(true);
  }, [liveId, seen, openId, draft]);
  const panelCard = openCard && seen === liveId && !inComposer ? openCard : null;
  const panelOpen = !!panelCard;
  /**
   * The way back to the card the composer holds, for either reason, whatever the draft
   * holds (it waits behind the panel): "Answer the questions" above the composer and the
   * transcript's waiting line. Not while a message is queued: once it goes, it passes the
   * card over.
   */
  const wayBack = !!openCard && !!inComposer && !queued;
  /** The transcript's waiting line: into the panel, or the panel in the composer's place. */
  const showAsk = (cardId: string) => {
    if (panelCard?.card_id === cardId) setPanelFocusRequest((count) => count + 1);
    else if (openId === cardId && wayBack) answerQuestions(cardId);
  };
  // The panel read `autoFocus` when it mounted: a later mount (access back) leaves the focus be.
  useEffect(() => {
    if (panelOpen && focusPanel) setFocusPanel(false);
  }, [panelOpen, focusPanel]);

  useEffect(() => {
    const first = props.firstMessage;
    if (!first || sentFirst.current) return;
    // React StrictMode mounts, unmounts and mounts again, and useChat's cleanup
    // stops the chat in between: the send waits for the mount that stays.
    const timer = window.setTimeout(() => {
      if (sentFirst.current) return;
      sentFirst.current = true;
      clearFirstMessage(conversationId);
      firstSentRef.current?.();
      void sendRef.current(first.text, first.context);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [conversationId, props.firstMessage]);

  const readOnly = !!props.readOnly;
  // The queued message goes once nothing runs and no Stop is still settling (its late
  // cancel could stop the new run). The flag is cleared first: a further pass sends nothing.
  // An answer on its way, or a send waiting for the map page's style saves, counts as running.
  useEffect(() => {
    if (!releaseQueued || busy || stopping || answerPending || settlePending || props.waiting || readOnly)
      return;
    setReleaseQueued(false);
    const next = getDraft(conversationId)?.queued;
    if (next) void sendRef.current(next.text, contextRef.current, { fromQueue: true });
  }, [releaseQueued, busy, stopping, answerPending, settlePending, props.waiting, readOnly, conversationId]);

  // The queued item and the ask panel take room from the transcript: its newest message stays in view.
  useEffect(() => {
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [messages, status, queued, panelOpen]);
  /**
   * The transcript shows its end: a footer that grows (a taller question in the panel) and
   * a transcript that grows after it rendered (a card whose details load later) keep it there.
   * Growth the person caused (a step group they opened) leaves the view alone: a click or a
   * key in the transcript ends the follow until the next scroll decides again.
   */
  const atEnd = useRef(true);
  const contentRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const footer = footerRef.current;
    const content = contentRef.current;
    const element = scrollRef.current;
    if (!footer || !content || !element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (atEnd.current) element.scrollTop = element.scrollHeight;
    });
    observer.observe(footer);
    observer.observe(content);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (dock.review?.conversationId !== conversationId) return;
    const target = scrollRef.current?.querySelector(`[data-part-id=${JSON.stringify(dock.review.partId)}]`);
    if (!target) return;
    (target as HTMLElement).scrollIntoView?.({ block: "center" });
    setDockState({ review: null });
  }, [dock.review, conversationId, messages]);

  /** The pending poll of `settled`, so an unmount can clear it at once. */
  const stopWait = useRef<{ timer: ReturnType<typeof setTimeout>; resolve: () => void } | null>(null);
  useEffect(() => {
    // StrictMode unmounts and mounts again: the mount that stays is live.
    unmounted.current = false;
    return () => {
      unmounted.current = true;
      const wait = stopWait.current;
      stopWait.current = null;
      if (wait) {
        clearTimeout(wait.timer);
        wait.resolve();
      }
    };
  }, []);

  /** True when the stream ended by itself within STOP_GRACE_MS (or the chat unmounted). */
  const settled = async (): Promise<boolean> => {
    const deadline = Date.now() + STOP_GRACE_MS;
    while (Date.now() < deadline) {
      if (unmounted.current || !isBusy(statusRef.current)) return true;
      await new Promise<void>((resolve) => {
        const timer = setTimeout(() => {
          stopWait.current = null;
          resolve();
        }, STOP_POLL_MS);
        stopWait.current = { timer, resolve };
      });
    }
    return unmounted.current || !isBusy(statusRef.current);
  };

  const stopRun = async () => {
    setStopError(null);
    // Before the stream starts the server may not have begun the run yet; its
    // cancel then finds nothing, and the run would go on (spec §6.1.5).
    cancelAgain.current = statusRef.current === "submitted";
    try {
      // Stop the run on the server: stop() alone only drops this connection.
      await cancelAssistantRun(conversationId);
    } catch (err) {
      if (unmounted.current) return;
      // The server could not be told; free the composer now. The run may go on,
      // so "Send now" does not send: the queued message stays.
      setReleaseQueued(false);
      cancelAgain.current = false;
      setStopError(assistantErrorKey(err));
      await stop();
      removePendingRun(conversationId);
      return;
    }
    // The cancelled run's stream ends with its run-status part ("Stopped."), live
    // as after a reload; only a stream that does not end is dropped.
    const ended = await settled();
    // Unmounted meanwhile: useChat's cleanup dropped the connection, and a late
    // cancel could stop a run started since in the reopened conversation.
    if (unmounted.current) return;
    if (!ended) {
      // Tell the server once more (the run may have started since), then drop the connection.
      cancelAgain.current = false;
      await cancelAssistantRun(conversationId).catch(() => undefined);
      await stop();
    }
    removePendingRun(conversationId);
  };

  const onStop = async () => {
    setStopping(true);
    try {
      await stopRun();
    } finally {
      if (!unmounted.current) setStopping(false);
    }
  };

  /**
   * Send, or queue while an answer runs; with a message queued already, the text
   * joins it. An ask card's answer on its way counts as running: the typed
   * message goes after it.
   */
  const submit = () => {
    const text = draft.trim();
    if (!text) return;
    const running = busy || stopping || answerPending || settling.current;
    if (!running && !queued) {
      void send(draft, composer.context);
      return;
    }
    queue(text);
    changeDraft("");
    // Nothing runs: the joined message goes at once.
    if (!running) setReleaseQueued(true);
  };

  /** "Send now": stop the running answer the way Stop does, then send the queued message. */
  const sendNow = () => {
    setReleaseQueued(true);
    if (busy && !stopping) void onStop();
  };

  /** "Remove": nothing is queued any more, and its text goes back into the composer. */
  const removeQueued = () => {
    if (!queued) return;
    setQueued(null);
    setReleaseQueued(false);
    changeDraft(draft.trim() ? `${queued.text}\n${draft}` : queued.text);
  };

  const last = messages[messages.length - 1];
  // A dropped connection has its own banner; a failed run its own note.
  // A refusal the read-only notice explains needs no second note, nor an answer
  // the server no longer takes: the chat loads again, and a toast says why.
  const refusedCode = toRequestError(error)?.code;
  // The composer shows the used-up line in its place once no answer runs.
  const usedUpShown = !!credits.usedUp && !busy && !props.waiting && !props.readOnly && !panelCard;
  // Once the AI credits no longer hold the dock back (an own connection answers, a later
  // balance shows credits left), their 402 is stale. useChat keeps an error until the next
  // send, so it is cleared before paint instead of turning up under the conversation.
  const usedUp = !!credits.usedUp;
  const wasUsedUp = useRef(usedUp);
  useLayoutEffect(() => {
    if (wasUsedUp.current && !usedUp && toRequestError(error)?.code === "ai_credits_used_up") clearError();
    wasUsedUp.current = usedUp;
  }, [usedUp, error, clearError]);
  const explained =
    refusedCode === "invalid_answer" ||
    // The used-up line says it where the composer stood. Without the line (the ask panel,
    // a status that does not know yet that GOAT AI answers) the error says it.
    (refusedCode === "ai_credits_used_up" && usedUpShown) ||
    (!!props.readOnly && (refusedCode === "project_access_lost" || refusedCode === "conversation_bound"));
  // A refused queued message shows the reason in its own item.
  const errorKey =
    error && !disconnected && !explained && !queueRefused && !hasRunStatus(last)
      ? assistantErrorKey(error)
      : null;
  // A read-only conversation sends nothing: what the user wrote stays readable (and copyable).
  const unsent = [queued?.text ?? "", draft].filter((text) => text.trim());

  return (
    <Stack sx={{ flex: 1, minHeight: 0 }}>
      <Box
        ref={scrollRef}
        onScroll={(event) => {
          const element = event.currentTarget;
          atEnd.current = element.scrollHeight - element.scrollTop - element.clientHeight < 8;
        }}
        onPointerDown={() => {
          atEnd.current = false;
        }}
        onKeyDown={() => {
          atEnd.current = false;
        }}
        sx={{ flex: 1, overflowY: "auto", px: props.big ? "24px" : "16px", py: props.big ? "24px" : "18px" }}>
        <Stack ref={contentRef} gap="14px" sx={{ maxWidth: props.big ? 720 : "none", mx: "auto" }}>
          <MessageList
            messages={messages}
            busy={busy}
            conversationId={conversationId}
            conversationProjectId={props.projectId}
            projectName={props.projectName}
            readOnly={!!props.readOnly}
            feedback={props.initialFeedback}
            panelAskId={panelCard?.card_id ?? null}
            heldAskId={wayBack && openCard ? openCard.card_id : null}
            onShowAsk={showAsk}
          />
          {disconnected && (
            <Alert
              severity="warning"
              action={
                <Button color="inherit" size="small" onClick={props.onReconnect}>
                  {t("assistant_reconnect")}
                </Button>
              }>
              {t("assistant_disconnected")}
            </Alert>
          )}
          {errorKey && <Alert severity="error">{t(errorKey)}</Alert>}
          {stopError && <Alert severity="error">{t(stopError)}</Alert>}
        </Stack>
      </Box>
      <Box ref={footerRef} sx={composerFooterSx(props.big)}>
        <Box sx={{ maxWidth: props.big ? 720 : "none", mx: "auto" }}>
          {props.waiting ? (
            <Box sx={{ display: "flex", justifyContent: "center", py: "8px" }}>
              <CircularProgress size={20} />
            </Box>
          ) : props.readOnly ? (
            <Stack gap="12px">
              {/* A refused or queued message stays readable (and copyable) when the composer gives way to the notice. */}
              {unsent.length > 0 && <UnsentMessages texts={unsent} />}
              <ReadOnlyNotice reason={props.readOnly} />
            </Stack>
          ) : (
            <>
              {queued && (
                // While the AI credits are used up a send would only be refused: the message waits.
                <QueuedItem
                  queued={queued}
                  onSendNow={credits.usedUp ? undefined : sendNow}
                  onRemove={removeQueued}
                />
              )}
              {panelCard ? (
                // The open card asks in the composer's place; the draft waits behind it.
                <AskPanel
                  key={panelCard.card_id}
                  card={panelCard}
                  busy={busy || stopping || answerPending || settlePending}
                  onSend={answerCard}
                  onReplyInText={() => replyInText(panelCard.card_id)}
                  autoFocus={focusPanel}
                  focusRequest={panelFocusRequest}
                  onStop={busy ? () => void onStop() : undefined}
                />
              ) : (
                <>
                  {openCard && wayBack && (
                    <Button
                      variant="outlined"
                      size="small"
                      onClick={() => answerQuestions(openCard.card_id)}
                      startIcon={<Icon iconName={ICON_NAME.COMMENT} style={{ fontSize: 11 }} />}
                      sx={(theme) => ({ ...pillButtonSx, mb: "10px", ...focusRing(theme) })}>
                      {t("assistant_ask_return")}
                    </Button>
                  )}
                  <Composer
                    conversationId={conversationId}
                    draft={draft}
                    onDraftChange={changeDraft}
                    busy={busy}
                    queueWhileBusy
                    onSend={submit}
                    onStop={() => void onStop()}
                    chips={composer.chips}
                    onRemoveChip={composer.removeChip}
                    mentionsEnabled={composer.mentionsEnabled}
                    onAddSource={composer.addSource}
                    sourcesFull={composer.sourcesFull}
                    excludeProjectId={composer.projectId}
                    documents={documents}
                    uploading={uploading}
                    onAttach={readOnly ? undefined : (files) => void attach(files)}
                    onRemoveDocument={detach}
                    documentsFull={heldDocuments.size + uploading.length >= MAX_DOCUMENTS_PER_CONVERSATION}
                    big={props.big}
                    autoFocus={focusComposer}
                  />
                </>
              )}
            </>
          )}
        </Box>
      </Box>
    </Stack>
  );
}
