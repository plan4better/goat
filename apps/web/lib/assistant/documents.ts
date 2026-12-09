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

/**
 * The files a paste into the composer carries that can be attached. A screenshot comes as `image.png` (or with no
 * name) and gets one with the time, so two of them are told apart in the list.
 */
export function pastedFiles(data: DataTransfer | null, now: Date = new Date()): File[] {
  if (!data) return [];
  const items = Array.from(data.items ?? [])
    .filter((item) => item.kind === "file")
    .map((item) => item.getAsFile())
    .filter((file): file is File => file !== null);
  const files = items.length ? items : Array.from(data.files ?? []);
  const stamp = now.toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
  return files.filter(isAttachable).map((file, index) => {
    if (file.name && file.name !== "image.png") return file;
    const extension = file.type.split("/")[1] ?? "png";
    const suffix = files.length > 1 ? `-${index + 1}` : "";
    return new File([file], `pasted-${stamp}${suffix}.${extension}`, { type: file.type });
  });
}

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

/** The pictures of attached images shown in the chat, by document: read once per tab. */
const imageUrls = new Map<string, Promise<string | null>>();

/**
 * An attached image as the chat shows it (`GET .../documents/{id}/image`, the owner's own), as an object URL; null
 * when it cannot be read. The request carries the user's sign-in, so an `<img>` cannot fetch it itself.
 */
export function documentImageUrl(conversationId: string, documentId: string): Promise<string | null> {
  const known = imageUrls.get(documentId);
  if (known) return known;
  const loading = (async () => {
    try {
      const response = await fetch(
        assistantUrl(`/conversations/${conversationId}/documents/${documentId}/image`),
        {
          headers: await authHeaders(),
        }
      );
      if (!response.ok) return null;
      return URL.createObjectURL(await response.blob());
    } catch {
      return null;
    }
  })();
  imageUrls.set(documentId, loading);
  // A failed read is tried again the next time the image is shown.
  void loading.then((url) => {
    if (url === null) imageUrls.delete(documentId);
  });
  return loading;
}
