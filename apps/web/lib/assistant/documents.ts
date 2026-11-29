import { readAssistantError } from "@/lib/assistant/errors";
import { assistantFetch, assistantUrl, authHeaders } from "@/lib/assistant/http";
import type { ConversationDocument } from "@/lib/assistant/types";
import { extensionOf } from "@/lib/utils/dataFiles";

/** As the assistant service's MAX_DOCUMENT_BYTES: the same limit as a document in a folder. */
export const MAX_DOCUMENT_MIB = 50;
/** Mirrors the service's MAX_PAGES. */
export const MAX_DOCUMENT_PAGES = 2000;
/** As its MAX_DOCUMENTS_PER_CONVERSATION. */
export const MAX_DOCUMENTS_PER_CONVERSATION = 10;
/** As its documents.images.MAX_PIXELS, in millions. */
export const MAX_IMAGE_MEGAPIXELS = 64;

/** What can be attached, as the service tells a file by its first bytes: PDFs and these images. */
const ATTACHABLE_TYPES = ["application/pdf", "image/png", "image/jpeg", "image/webp", "image/gif"];
const ATTACHABLE_EXTENSIONS = ["pdf", "png", "jpg", "jpeg", "webp", "gif"];
export const DOCUMENT_ACCEPT = [...ATTACHABLE_TYPES, ...ATTACHABLE_EXTENSIONS.map((e) => `.${e}`)].join(",");

/** By its type, or by its name where the browser knows no type for it. */
export const isAttachable = (file: File): boolean =>
  ATTACHABLE_TYPES.includes(file.type) || ATTACHABLE_EXTENSIONS.includes(extensionOf(file));

/** An attached image is stored as a JPEG whatever it came as; a file without a type is a PDF. */
export const isImageType = (mediaType: string | undefined): boolean => !!mediaType?.startsWith("image/");

/**
 * Attaches a PDF or an image to the conversation: a scratch file of that
 * conversation, read once by the service (a PDF's text page by page; scanned
 * pages and images when an answer opens them). Throws AssistantRequestError
 * with `document_too_large`, `document_too_long`, `image_too_large`,
 * `document_unsupported`, `document_unreadable` or `too_many_documents`.
 */
export async function attachDocument(conversationId: string, file: File): Promise<ConversationDocument> {
  const form = new FormData();
  form.append("file", file, file.name);
  const response = await fetch(assistantUrl(`/conversations/${conversationId}/documents`), {
    method: "POST",
    headers: await authHeaders(),
    body: form,
  });
  if (!response.ok) throw await readAssistantError(response);
  return (await response.json()) as ConversationDocument;
}

/** Every file of the conversation, sent with a message or not, oldest first. */
export const listDocuments = (conversationId: string): Promise<ConversationDocument[]> =>
  assistantFetch<ConversationDocument[]>(`/conversations/${conversationId}/documents`);

export const removeDocument = (conversationId: string, documentId: string): Promise<void> =>
  assistantFetch<void>(`/conversations/${conversationId}/documents/${documentId}`, { method: "DELETE" });

/** The i18n key that explains why attaching failed, by the service's code. */
export function attachErrorKey(code: string | undefined): string {
  switch (code) {
    case "document_too_large":
      return "assistant_document_too_large";
    case "document_too_long":
      return "assistant_document_too_long";
    case "image_too_large":
      return "assistant_image_too_large";
    case "document_unsupported":
      return "assistant_document_unsupported";
    case "document_unreadable":
      return "assistant_document_unreadable";
    case "too_many_documents":
      return "assistant_document_too_many";
    default:
      return "assistant_document_failed";
  }
}
