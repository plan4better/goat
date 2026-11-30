import { describe, expect, it } from "vitest";

import { DOCUMENT_ACCEPT, attachErrorKey, isAttachable, isImageType } from "@/lib/assistant/documents";

const file = (name: string, type = "") => new File(["x"], name, { type });

describe("attached files", () => {
  it("takes PDFs and the image types the service reads, by type or by name", () => {
    for (const taken of [
      file("plan.pdf", "application/pdf"),
      file("Foto.JPG"),
      file("screenshot", "image/png"),
      file("karte.webp", "image/webp"),
      file("skizze.gif"),
      file("scan.jpeg"),
    ])
      expect(isAttachable(taken)).toBe(true);
    for (const refused of [
      file("netz.geojson"),
      file("foto.heic", "image/heic"),
      file("logo.svg", "image/svg+xml"),
      file("plan.tiff", "image/tiff"),
      file("bericht.docx"),
    ])
      expect(isAttachable(refused)).toBe(false);
    // The file dialog offers the same set.
    expect(DOCUMENT_ACCEPT).toBe(
      "application/pdf,image/png,image/jpeg,image/webp,image/gif,.pdf,.png,.jpg,.jpeg,.webp,.gif"
    );
  });

  it("knows an image by its stored type; a file without one is a PDF", () => {
    expect(isImageType("image/jpeg")).toBe(true);
    expect(isImageType("application/pdf")).toBe(false);
    expect(isImageType(undefined)).toBe(false);
  });

  it("explains each refusal of the service, and any other failure in general", () => {
    expect(
      [
        "document_too_large",
        "document_too_long",
        "image_too_large",
        "document_unsupported",
        "document_unreadable",
        "too_many_documents",
      ].map(attachErrorKey)
    ).toEqual([
      "assistant_document_too_large",
      "assistant_document_too_long",
      "assistant_image_too_large",
      "assistant_document_unsupported",
      "assistant_document_unreadable",
      "assistant_document_too_many",
    ]);
    expect(attachErrorKey("internal_error")).toBe("assistant_document_failed");
    expect(attachErrorKey(undefined)).toBe("assistant_document_failed");
  });
});
