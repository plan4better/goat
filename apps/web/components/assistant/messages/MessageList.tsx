"use client";

import { Box, Button, Stack, Typography, useTheme } from "@mui/material";
import type { DynamicToolUIPart, TextUIPart } from "ai";
import { type ReactNode, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { GOATLogoIconOnlyGreen } from "@p4b/ui/assets/svg/GOATLogoIconOnlyGreen";
import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { answerChanges, hasChanges, savesChange } from "@/lib/assistant/answerChanges";
import { type AskCardState, askCardOf, askCardState, askStepReturned } from "@/lib/assistant/ask";
import { contextChips, plainTranslate } from "@/lib/assistant/chips";
import { answerHtml } from "@/lib/assistant/copy";
import { isImageType } from "@/lib/assistant/documents";
import { CREATE_WORKFLOW_TOOLS, SHOW_TOOLS, itemKey, shownGroups, uniqueGroups } from "@/lib/assistant/items";
import { mapEdit, viewUndoKey } from "@/lib/assistant/mapEdits";
import { messageTime } from "@/lib/assistant/messageTimes";
import { stepNames, stepRunning } from "@/lib/assistant/stepLabels";
import {
  hasProposalUndo,
  markProposal,
  takeProposalUndo,
  useActiveSurface,
  useDockState,
} from "@/lib/assistant/store";
import type { Restored } from "@/lib/assistant/transport";
import type { AnswerFeedback, AssistantMessage, MessageDocument, PageContext } from "@/lib/assistant/types";
import { runsUndoneByWords, typedRestores } from "@/lib/assistant/undoReply";

import AnswerDetails from "@/components/assistant/messages/AnswerDetails";
import AskCard from "@/components/assistant/messages/AskCard";
import CaveatNote from "@/components/assistant/messages/CaveatNote";
import { AttachedImage, MapSnapshotImage } from "@/components/assistant/messages/ChatImage";
import ContextChips from "@/components/assistant/messages/ContextChips";
import CopyAnswer from "@/components/assistant/messages/CopyAnswer";
import DocumentChip from "@/components/assistant/messages/DocumentChip";
import FeedbackButtons from "@/components/assistant/messages/FeedbackButtons";
import MessageTime from "@/components/assistant/messages/MessageTime";
import ProposalCard from "@/components/assistant/messages/ProposalCard";
import ResultCards from "@/components/assistant/messages/ResultCards";
import RunStatusNote from "@/components/assistant/messages/RunStatusNote";
import SafeMarkdown from "@/components/assistant/messages/SafeMarkdown";
import StepGroup from "@/components/assistant/messages/StepGroup";
import UndoAnswer, { UndoNote } from "@/components/assistant/messages/UndoAnswer";
import WorkflowRunNote from "@/components/assistant/messages/WorkflowRunNote";
import { accentSoft, accentText, pillButtonSx, shimmerSx } from "@/components/assistant/styles";

export interface MessageListProps {
  messages: AssistantMessage[];
  busy: boolean;
  conversationId: string;
  conversationProjectId: string | null;
  projectName: string | null;
  readOnly: boolean;
  /** The user's ratings, by answer id (from the loaded conversation). */
  feedback?: Record<string, AnswerFeedback>;
  /**
   * The ask card the panel at the dock's foot asks: its place here shows a
   * line. Null or absent: no panel (an open card the composer holds shows its questions here).
   */
  panelAskId?: string | null;
  /** The open ask card the composer holds: its questions show here, with the line that opens the panel. */
  heldAskId?: string | null;
  /** The waiting line of the open card: shows its panel (focus into it, or open it in the composer's place). */
  onShowAsk?: (cardId: string) => void;
}

const lastProposalId = (messages: AssistantMessage[]): string | null => {
  for (let m = messages.length - 1; m >= 0; m -= 1) {
    const parts = messages[m].parts;
    for (let p = parts.length - 1; p >= 0; p -= 1) {
      const part = parts[p];
      if (part.type === "data-proposal") return part.id ?? `${messages[m].id}:${p}`;
    }
  }
  return null;
};

/** The space between messages; a question's time sits in the space below it. */
const MESSAGE_GAP = "20px";

/** The tools that create a workflow: each one an answer created gets its card, not only the last. */
const CREATES: ReadonlySet<string> = new Set<string>(CREATE_WORKFLOW_TOOLS);

/**
 * The project the answer at `index` read when a call named none: the one of
 * the page its question was sent from (the question's context).
 */
const openProjectOf = (messages: AssistantMessage[], index: number): string | null => {
  const question = messages.findLast((message, at) => at < index && message.role === "user");
  const context = question?.parts.find((part) => part.type === "data-context")?.data as
    | PageContext
    | undefined;
  return context && "project_id" in context ? context.project_id : null;
};

function UserMessage({
  message,
  projectName,
  time,
  conversationId,
}: {
  message: AssistantMessage;
  projectName: string | null;
  time: number | null;
  conversationId: string;
}) {
  const { t } = useTranslation("common");
  const text = message.parts
    .filter((part): part is TextUIPart => part.type === "text")
    .map((part) => part.text)
    .join("");
  const context = message.parts.find((part) => part.type === "data-context")?.data as PageContext | undefined;
  const chips = contextChips(context ?? null, projectName ?? undefined, plainTranslate(t));
  const documents =
    (message.parts.find((part) => part.type === "data-documents")?.data as MessageDocument[] | undefined) ??
    [];
  return (
    <Stack
      gap="6px"
      alignItems="flex-end"
      sx={{
        position: "relative",
        // The time shows on hover or keyboard focus of the message, and always without a
        // hover (touch), as the answers' actions do.
        "& .message-time": { opacity: 0, transition: "opacity 120ms" },
        "&:hover .message-time, &:focus-within .message-time": { opacity: 1 },
        "@media (hover: none)": { "& .message-time": { opacity: 1 } },
      }}>
      <Box
        sx={(theme) => ({
          maxWidth: "85%",
          px: "14px",
          py: "9px",
          borderRadius: "14px 14px 4px 14px",
          bgcolor: accentSoft(theme),
          whiteSpace: "pre-wrap",
          overflowWrap: "anywhere",
        })}>
        {/* The colour goes on the text itself: the theme's body variants carry their own. */}
        <Typography sx={{ fontSize: 13.5, fontWeight: 400, lineHeight: 1.45, color: "text.primary" }}>
          {text}
        </Typography>
      </Box>
      {(chips.length > 0 || documents.length > 0) && (
        <Stack direction="row" flexWrap="wrap" gap="6px" justifyContent="flex-end">
          {documents.map((document) =>
            isImageType(document.media_type) ? (
              <AttachedImage
                key={document.id}
                conversationId={conversationId}
                documentId={document.id}
                name={document.name}
              />
            ) : (
              <DocumentChip
                key={document.id}
                name={document.name}
                pages={document.pages}
                mediaType={document.media_type}
              />
            )
          )}
          <ContextChips chips={chips} />
        </Stack>
      )}
      {/* Out of the flow, in the gap below the message: it reserves no space. */}
      {time !== null && (
        <Box className="message-time" sx={{ position: "absolute", top: "100%", right: 0, mt: "2px" }}>
          <MessageTime time={time} />
        </Box>
      )}
    </Stack>
  );
}

/**
 * The answer is still coming. `quiet` while a step runs, whose line shimmers
 * instead: the line keeps its place and stays mounted, so the transcript does
 * not jump at every step and a screen reader does not announce it again.
 */
function AnsweringLine({ quiet = false }: { quiet?: boolean }) {
  const { t } = useTranslation("common");
  return (
    <Stack
      direction="row"
      gap="8px"
      alignItems="center"
      role="status"
      data-quiet={quiet || undefined}
      sx={{ opacity: quiet ? 0 : 1 }}>
      <GOATLogoIconOnlyGreen style={{ width: 14, height: 14 }} />
      <Typography sx={(theme) => ({ fontSize: 12.5, ...(quiet ? {} : shimmerSx(theme)) })}>
        {t("assistant_running")}
      </Typography>
    </Stack>
  );
}

/**
 * The way back from the view a `map_update` step showed on the map, while the page that applied it keeps one (the
 * newest applied view of the open map page): pressing it puts the camera, mode and projection back, once.
 */
function PreviousView({ toolCallId, projectId }: { toolCallId: string; projectId: string }) {
  const { t } = useTranslation("common");
  const theme = useTheme();
  // The way back is kept outside React: the dock's state changes when one is kept or taken, the surface when
  // the page that keeps it goes.
  useDockState();
  const surface = useActiveSurface();
  const key = viewUndoKey(toolCallId);
  if (surface?.surface !== "project.map" || surface.project?.id !== projectId || !hasProposalUndo(key)) {
    return null;
  }
  const back = () => {
    // Taken first, so a second press cannot run it again.
    try {
      takeProposalUndo(key)?.();
    } finally {
      markProposal(key, null);
    }
  };
  return (
    <Box sx={{ mt: "-8px" }}>
      <Button
        size="small"
        variant="text"
        onClick={back}
        startIcon={<Icon iconName={ICON_NAME.UNDO} style={{ fontSize: 11, color: "inherit" }} />}
        sx={{
          ...pillButtonSx,
          "&&": { ...pillButtonSx["&&"], px: "10px", py: "3px" },
          color: accentText(theme),
          "& .MuiButton-startIcon": { mr: "5px" },
        }}>
        {t("assistant_view_back")}
      </Button>
    </Box>
  );
}

function Answer({
  message,
  time,
  running,
  openProject,
  latest,
  newestProposal,
  conversationId,
  conversationProjectId,
  readOnly,
  feedback,
  askState,
  panelAskId,
  heldAskId,
  onShowAsk,
  undoneByWords,
  restoredByWords,
}: {
  message: AssistantMessage;
  /** When the answer was given, if known. */
  time: number | null;
  running: boolean;
  /** The project the answer's tools read when a call names none. */
  openProject: string | null;
  /** The newest answer of the conversation. */
  latest: boolean;
  newestProposal: string | null;
  conversationId: string;
  conversationProjectId: string | null;
  readOnly: boolean;
  feedback?: AnswerFeedback;
  /** How an ask card of this answer stands, from the user messages after it. */
  askState: (cardId: string) => AskCardState;
  panelAskId: string | null;
  heldAskId: string | null;
  onShowAsk?: (cardId: string) => void;
  /** A typed undo of a later answer took this answer's changes back. */
  undoneByWords: boolean;
  /** What typed undos of later answers wrote back of this answer's changes. */
  restoredByWords?: Restored[];
}) {
  const { t } = useTranslation("common");
  // The answer as rendered, for Copy's formatted text (its tables, lists and bold).
  const answerRef = useRef<HTMLDivElement>(null);
  const blocks: ReactNode[] = [];
  let tools: DynamicToolUIPart[] = [];
  // Text the run asked for again in the message's language: the answer after it replaces it.
  // A reloaded answer no longer holds such text.
  const replaced = new Set(
    message.parts.flatMap((part) => (part.type === "data-replaced-text" ? part.data.part_ids : []))
  );
  const shownText = (part: TextUIPart) => {
    const partId = part.providerMetadata?.goat?.partId;
    return typeof partId !== "string" || !replaced.has(partId);
  };
  // What the answer's steps named, for every group: a change names the workflow an earlier group read. A
  // failed write that a later group corrected is part of that group's line.
  const answerSteps = message.parts.filter((part): part is DynamicToolUIPart => part.type === "dynamic-tool");
  const names = stepNames(answerSteps);
  // Only the answer's last list of each show tool becomes cards: a model that
  // names them more than once has refined what it points to. Every workflow
  // the answer created gets its card.
  const lastShown = SHOW_TOOLS.filter((name) => !CREATES.has(name))
    .map((name) =>
      message.parts.findLast(
        (part): part is DynamicToolUIPart =>
          part.type === "dynamic-tool" && part.toolName === name && shownGroups(part).length > 0
      )
    )
    .filter((part): part is DynamicToolUIPart => part !== undefined);
  const showsCards = (part: DynamicToolUIPart) => lastShown.includes(part) || CREATES.has(part.toolName);
  // The items the answer shows a card of (each result's first cards only): a workflow's card
  // opens it, its run's line need not.
  const carded = new Set(
    message.parts
      .filter((part): part is DynamicToolUIPart => part.type === "dynamic-tool" && showsCards(part))
      .flatMap((part) => uniqueGroups(shownGroups(part)).flatMap((group) => group.items.map(itemKey)))
  );
  // Each item once in the answer: a repeated create, or a workflow that
  // core_show_items names again, draws no second card.
  const seen = new Set<string>();
  const flush = (key: string) => {
    if (!tools.length) return;
    const group = tools;
    tools = [];
    // The answer's last group is still receiving steps while the answer runs; any other part closed it.
    blocks.push(
      <StepGroup
        key={`steps-${key}`}
        steps={group}
        open={running && key === "end"}
        running={running}
        openProject={openProject}
        names={names}
        answerSteps={answerSteps}
      />
    );
    // Below the group, so the way back shows also when the step's line is folded into the summary.
    group.forEach((part) => {
      const edit = mapEdit(part);
      if (edit?.view) {
        blocks.push(
          <PreviousView
            key={`view-${part.toolCallId}`}
            toolCallId={part.toolCallId}
            projectId={edit.projectId}
          />
        );
      }
    });
    // In the answer's order, when it shows several kinds of cards.
    group.filter(showsCards).forEach((part) => {
      const groups = uniqueGroups(shownGroups(part), seen);
      if (groups.length) {
        blocks.push(<ResultCards key={`results-${key}-${part.toolCallId}`} groups={groups} />);
      }
    });
  };
  message.parts.forEach((part, index) => {
    if (part.type === "dynamic-tool") {
      tools.push(part);
      return;
    }
    if (part.type === "step-start" || part.type === "data-replaced-text") return;
    if (part.type === "text" && !shownText(part)) return;
    flush(String(index));
    if (part.type === "text") {
      blocks.push(<SafeMarkdown key={index}>{part.text}</SafeMarkdown>);
    } else if (part.type === "data-proposal") {
      const partId = part.id ?? `${message.id}:${index}`;
      blocks.push(
        <ProposalCard
          key={partId}
          proposal={part.data}
          partId={partId}
          conversationId={conversationId}
          conversationProjectId={conversationProjectId}
          readOnly={readOnly}
          isLatest={partId === newestProposal}
        />
      );
    } else if (part.type === "data-ask") {
      // A part the dock cannot read shows nothing; the rest of the answer stays.
      const card = askCardOf(part.data);
      if (card) {
        const state = askState(card.card_id);
        // Still coming: the running answer sent the card, its ask step has not returned. The line
        // shows at once, so the card does not change its shape when the panel takes it.
        const coming = running && !readOnly && !askStepReturned(message, card.card_id);
        const open = card.card_id === panelAskId || card.card_id === heldAskId;
        blocks.push(
          <AskCard
            key={card.card_id}
            card={card}
            answer={state.answer}
            superseded={state.superseded}
            waiting={card.card_id === panelAskId || coming}
            held={card.card_id === heldAskId}
            onShow={open && onShowAsk ? () => onShowAsk(card.card_id) : undefined}
          />
        );
      }
    } else if (part.type === "data-caveat") {
      blocks.push(<CaveatNote key={index} data={part.data} />);
    } else if (part.type === "data-run-status") {
      blocks.push(<RunStatusNote key={index} data={part.data} />);
    } else if (part.type === "data-map-snapshot") {
      // The picture of the map the answer looked at, as this tab took it.
      blocks.push(<MapSnapshotImage key={part.id ?? index} requestId={part.data.request_id} />);
    } else if (part.type === "data-workflow-run") {
      const card = itemKey({
        kind: "workflow",
        id: part.data.workflow_id,
        projectId: part.data.project_id,
        title: "",
      });
      blocks.push(
        <WorkflowRunNote key={part.id ?? index} data={part.data} live={running} open={!carded.has(card)} />
      );
    }
  });
  flush("end");
  const text = message.parts
    .filter((part): part is TextUIPart => part.type === "text" && shownText(part))
    .map((part) => part.text)
    .join("\n\n");
  // A stopped or failed answer keeps Copy for what it said; it has details only when it was
  // charged (it ran into its limits, or was stopped after a step), to show what it cost.
  const ended = message.parts.some((part) => part.type === "data-run-status");
  const charged = message.metadata?.usage?.ai_credits !== undefined;
  // A step under way shimmers in its line or its group's summary: one shimmer at a time.
  const stepUnderWay =
    running && message.parts.some((part) => part.type === "dynamic-tool" && stepRunning(part));
  // An answer that saved edits (workflows, styles, the map) offers Undo, also when it then failed without a word.
  // The server's word covers a write of a call that a Stop or the time limit ended: no finished step names it.
  const runId = message.metadata?.run_id;
  const changes = answerChanges(message);
  const undoable =
    !running && !readOnly && !!runId && (message.metadata?.undoable === true || hasChanges(changes));
  // An answer whose only change was a removal has nothing to undo: a line says the layer does not come back.
  const removedOnly = !running && !undoable && changes.layersRemoved && !hasChanges(changes);
  // An ended answer with nothing to copy or rate keeps the row for its time while it offers Undo.
  const actions =
    !running && (text.trim() || !ended || charged || removedOnly || (undoable && time !== null));
  return (
    <Stack
      ref={answerRef}
      gap="14px"
      sx={{
        // The newest answer shows its actions; older ones on hover or keyboard focus, and
        // always without a hover (touch), so a long transcript is not full of icons.
        "& .answer-actions": { opacity: latest ? 1 : 0, transition: "opacity 120ms" },
        "&:hover .answer-actions, &:focus-within .answer-actions": { opacity: 1 },
        "@media (hover: none)": { "& .answer-actions": { opacity: 1 } },
      }}>
      {/* The Undo sits on the lines of the answer's changes, the last one carrying its button. */}
      <UndoAnswer
        conversationId={conversationId}
        runId={undoable && runId ? runId : null}
        changes={changes}
        changeSteps={answerSteps.filter(savesChange).map((step) => step.toolCallId)}
        undone={message.metadata?.undone === true || undoneByWords}
        restores={restoredByWords}>
        {blocks}
      </UndoAnswer>
      {/* Below whatever came so far, between steps (the model decides what to do next) and
          while text streams in; a step under way says what it does instead. */}
      {running && <AnsweringLine quiet={stepUnderWay} />}
      {actions && (
        // The 28px buttons sit 6px out, so their icons start where the answer's text does. The note of
        // a removal that Undo cannot put back wraps to a line of its own below them.
        <Stack
          className="answer-actions"
          direction="row"
          gap="4px"
          alignItems="center"
          flexWrap="wrap"
          sx={{ mt: "-8px", ml: "-6px" }}>
          <CopyAnswer text={text} html={() => answerHtml(answerRef.current)} />
          {(!ended || charged) && <AnswerDetails usage={message.metadata?.usage} />}
          {!ended && (
            <FeedbackButtons conversationId={conversationId} messageId={message.id} initial={feedback} />
          )}
          {time !== null && <MessageTime time={time} />}
          {removedOnly && <UndoNote>{t("assistant_undone_layer_removed")}</UndoNote>}
        </Stack>
      )}
    </Stack>
  );
}

/** The transcript: user messages with their context chips, answers part by part (spec §10). */
export default function MessageList(props: MessageListProps) {
  // The messages shown at mount: one of them without a stored time is not dated
  // (see `messageTime`); a later one arrived through the live stream.
  const [atMount] = useState(() => new Set(props.messages.map((message) => message.id)));
  const timeOf = (message: AssistantMessage, running: boolean): number | null =>
    messageTime(message, { mounted: atMount.has(message.id), running });
  /** The newest answer while the chat is busy: it is still being written. */
  const runs = (index: number) => props.busy && index === props.messages.length - 1;
  const newestProposal = lastProposalId(props.messages);
  const latestAnswer = props.messages.findLast((message) => message.role === "assistant")?.id;
  const undoneByWords = runsUndoneByWords(props.messages);
  const restoredByWords = typedRestores(props.messages);
  // A question's time reserves no space in the flow. Last in the list, with no
  // Answering line after it, the question keeps that space below it in the
  // list, so what follows the list (an alert) does not cover its time.
  const lastQuestion = !props.busy && props.messages.at(-1)?.role === "user";
  return (
    <Stack gap={MESSAGE_GAP} sx={lastQuestion ? { pb: MESSAGE_GAP } : undefined}>
      {props.messages.map((message, index) =>
        message.role === "user" ? (
          <UserMessage
            key={message.id}
            message={message}
            projectName={props.projectName}
            time={timeOf(message, false)}
            conversationId={props.conversationId}
          />
        ) : message.role === "assistant" ? (
          <Answer
            key={message.id}
            message={message}
            time={timeOf(message, runs(index))}
            running={runs(index)}
            openProject={openProjectOf(props.messages, index)}
            latest={message.id === latestAnswer}
            newestProposal={newestProposal}
            conversationId={props.conversationId}
            conversationProjectId={props.conversationProjectId}
            readOnly={props.readOnly}
            feedback={props.feedback?.[message.id]}
            askState={(cardId) => askCardState(props.messages, index, cardId)}
            panelAskId={props.panelAskId ?? null}
            heldAskId={props.heldAskId ?? null}
            onShowAsk={props.onShowAsk}
            undoneByWords={undoneByWords.has(message.metadata?.run_id ?? "")}
            restoredByWords={restoredByWords.get(message.metadata?.run_id ?? "")}
          />
        ) : null
      )}
      {/* Sent, and the answer has not started yet. */}
      {props.busy && props.messages.at(-1)?.role === "user" && <AnsweringLine />}
    </Stack>
  );
}
