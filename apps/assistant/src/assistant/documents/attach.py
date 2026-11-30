"""Attaching a file to a conversation: the limits, reading its text once when
it is attached, and reading its scanned text when an answer opens the page.

An attached file is a scratch file of its conversation: kept with it, deleted
with it and after ``RETENTION_DAYS`` unused, never in My Content (a file meant
to stay goes into a folder's Documents). PDFs and images (PNG, JPEG, WebP,
GIF).

Every file is read in a locked-down child process (``documents.sandbox``),
never in the service. Attaching reads each page's text of a PDF with PDFium,
which is local and quick, and lists on each page what of it is scanned (a
scanned page, or images of scanned text on a page with text). An image is
normalized once (``documents.images``: oriented, metadata dropped, scaled,
JPEG) and stored as that, as a file of one scanned page. The scans are read
by OCR only when an answer opens the page with ``document_read``
(``read_scans_of``), with the answer's model, once: the text read is stored
with the page. So a scan nobody reads costs nothing, attaching takes a second
or two, and the OCR of an answer is charged with the answer.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from assistant.documents import sandbox
from assistant.documents.errors import PdfUnreadable

#: As core's limit for documents in a folder (``DOCUMENTS_MAX_FILE_SIZE``).
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
MAX_DOCUMENTS_PER_CONVERSATION = 10
#: Pages one file may have; a longer one is refused (``DocumentTooLong``).
MAX_PAGES = 2000
#: Scans one read of pages reads by OCR, each a model call; the pages after
#: keep theirs for the next read.
MAX_OCR_SCANS = 10
RETENTION_DAYS = 30
RETENTION = timedelta(days=RETENTION_DAYS)
PDF_MEDIA_TYPE = "application/pdf"
#: An attached image as stored, whatever it came as (``documents.images``).
IMAGE_MEDIA_TYPE = "image/jpeg"

#: Reads scans, given as (key, PNG), into their texts by key; a scan it could
#: not read is missing from the result.
ReadScans = Callable[[list[tuple[int, bytes]]], Awaitable[dict[int, str]]]
#: Put before the text OCR read from an image on a page with text.
OCR_BLOCK_LABEL = "[Scanned text on this page, read by OCR]"


def sniff(data: bytes) -> str | None:
    """The file's type by its first bytes, not its name; None for any other."""
    # A PDF's header may follow a few bytes of junk, which readers accept.
    if b"%PDF-" in data[:1024]:
        return PDF_MEDIA_TYPE
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


class UnsupportedFile(ValueError):  # noqa: N818
    """Neither a PDF nor one of the image types."""


@dataclass(frozen=True)
class Attached:
    """A file as stored: its type, its bytes (an image normalized) and pages."""

    media_type: str
    data: bytes
    pages: list[dict[str, Any]]


async def attach(data: bytes) -> Attached:
    """Reads an uploaded file in the sandbox. Raises ``UnsupportedFile``,
    ``PdfUnreadable``, ``ImageUnreadable`` (``ImageTooLarge``),
    ``DocumentTooLong`` and ``sandbox.SandboxFailed``."""
    kind = sniff(data)
    if kind is None:
        raise UnsupportedFile(
            "Only PDFs and images (PNG, JPEG, WebP, GIF) can be attached."
        )
    if kind == PDF_MEDIA_TYPE:
        return Attached(PDF_MEDIA_TYPE, data, await read_document(data))
    image = await sandbox.normalize_image(data)
    page = {"page": 1, "text": "", "ocr": False, "unread": False, "scans": [None]}
    return Attached(IMAGE_MEDIA_TYPE, image.data, [page])


class DocumentTooLong(ValueError):  # noqa: N818
    """The file has more than ``MAX_PAGES`` pages."""


async def read_document(data: bytes) -> list[dict[str, Any]]:
    """Each page as stored: ``{"page", "text", "ocr", "unread", "scans"}``.
    ``scans``: the page's scanned parts not read yet, None for the whole page
    (a scanned page) or the position of an image of scanned text
    (``PdfPage.text_images``); ``ocr``: some of its text was read by OCR;
    ``unread``: the last read of a scan on it failed. Raises
    ``PdfUnreadable``, and ``DocumentTooLong`` rather than storing a file cut
    off after ``MAX_PAGES`` pages that nobody is told about."""
    pages = await sandbox.read_pages(data, MAX_PAGES + 1)
    if len(pages) > MAX_PAGES:
        raise DocumentTooLong(f"A file may have at most {MAX_PAGES} pages.")
    return [
        {
            "page": page.number,
            "text": page.text,
            "ocr": False,
            "unread": False,
            "scans": [None] if page.needs_ocr else list(page.text_images),
        }
        for page in pages
    ]


def _with_text(
    page: dict[str, Any], read: dict[int | None, str], tried: list[int | None]
) -> dict[str, Any]:
    """``page`` with the scans read put in: a scanned page's text is what OCR
    read; a page with text gets each block after its own, under
    ``OCR_BLOCK_LABEL``. A scan tried but not read stays listed for the next
    read, and marks the page unread."""
    text = page["text"]
    if None in read:
        text = read[None].strip()
    blocks = [
        read[position].strip()
        for position in tried
        if position is not None and position in read and read[position].strip()
    ]
    parts = [text, *(f"{OCR_BLOCK_LABEL}\n{block}" for block in blocks)]
    return {
        **page,
        "text": "\n\n".join(part for part in parts if part),
        "ocr": bool(page.get("ocr")) or bool(read),
        "unread": len(read) < len(tried),
        "scans": [s for s in page.get("scans") or [] if s not in read],
    }


async def read_scans_of(
    data: bytes,
    pages: list[dict[str, Any]],
    read_scans: ReadScans,
    media_type: str = PDF_MEDIA_TYPE,
) -> list[dict[str, Any]]:
    """Reads the scans of ``pages`` (as stored), at most ``MAX_OCR_SCANS`` in
    page order, and returns the pages whose scans were tried, as they are to be
    stored. A PDF's scans are rendered in the sandbox; an image is its stored,
    normalized self. A scan that cannot be rendered or that the model does not
    read stays listed: a later read tries it again."""
    wanted = [
        (page["page"], position)
        for page in pages
        for position in page.get("scans") or []
    ][:MAX_OCR_SCANS]
    if not wanted:
        return []
    images: list[bytes | None]
    if media_type.startswith("image/"):
        images = [data if position is None else None for _, position in wanted]
    else:
        try:
            images = await sandbox.scan_pngs(data, wanted)
        except (sandbox.SandboxFailed, PdfUnreadable):
            images = [None] * len(wanted)
    keyed = [(key, image) for key, image in enumerate(images) if image is not None]
    texts = await read_scans(keyed) if keyed else {}
    tried: dict[int, list[int | None]] = {}
    read: dict[int, dict[int | None, str]] = {}
    for key, (number, position) in enumerate(wanted):
        tried.setdefault(number, []).append(position)
        if key in texts:
            read.setdefault(number, {})[position] = texts[key]
    return [
        _with_text(page, read.get(page["page"], {}), tried[page["page"]])
        for page in pages
        if page["page"] in tried
    ]


def unread_scans(pages: list[dict[str, Any]]) -> list[int]:
    """The pages that hold scanned text not read yet."""
    return [page["page"] for page in pages if page.get("scans")]
