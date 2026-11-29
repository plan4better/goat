"""Files attached to a conversation (``assistant.documents``): attach a PDF
or an image, list the conversation's files, remove one.

A file is read in a sandboxed child process when it is attached: a PDF's text
page by page, an image normalized; scanned text and images are read by OCR
when an answer opens the page (``assistant.documents.attach``). A run lists
the conversation's files in its note and reads them with ``document.read``.
"""

import hashlib
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from pydantic import BaseModel

from assistant.auth import Principal, get_principal
from assistant.documents.attach import (
    MAX_DOCUMENT_BYTES,
    MAX_DOCUMENTS_PER_CONVERSATION,
    DocumentTooLong,
    UnsupportedFile,
    attach,
)
from assistant.documents.errors import ImageTooLarge, ImageUnreadable, PdfUnreadable
from assistant.documents.sandbox import SandboxFailed
from assistant.routers.conversations import (
    _owned,
    _refusal,
    _require_access,
    _services,
)

router = APIRouter(prefix="/conversations/{conversation_id}/documents")

#: A file name as shown and as the model reads it; longer ones are cut.
MAX_NAME_CHARS = 200


class DocumentRead(BaseModel):
    id: UUID
    name: str
    media_type: str
    size_bytes: int
    page_count: int
    #: Pages with scanned text not read yet: read by OCR when an answer opens them.
    scanned_pages: int
    #: Pages with text read by OCR; it may hold reading errors.
    ocr_pages: int
    #: Pages whose last read of a scan failed.
    unread_pages: int
    created_at: datetime


def _name(filename: str | None) -> str:
    name = (filename or "document.pdf").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return (name or "document.pdf")[:MAX_NAME_CHARS]


@router.post("", status_code=201)
async def attach_document(
    conversation_id: UUID,
    request: Request,
    file: UploadFile = File(...),
    principal: Principal = Depends(get_principal),
) -> DocumentRead:
    services = _services(request)
    repo = services.repo
    conversation = await _owned(request, conversation_id, principal)
    await _require_access(repo, conversation, principal.user_id)
    data = await file.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise _refusal(
            413,
            "document_too_large",
            f"A file may be at most {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB.",
        )
    if (
        len(await repo.list_documents(conversation_id))
        >= MAX_DOCUMENTS_PER_CONVERSATION
    ):
        raise _refusal(
            409,
            "too_many_documents",
            f"A conversation holds at most {MAX_DOCUMENTS_PER_CONVERSATION} files.",
        )

    try:
        attached = await attach(data)
    except UnsupportedFile as exc:
        raise _refusal(415, "document_unsupported", str(exc)) from exc
    except ImageTooLarge as exc:
        raise _refusal(413, "image_too_large", str(exc)) from exc
    except (PdfUnreadable, ImageUnreadable, SandboxFailed) as exc:
        raise _refusal(422, "document_unreadable", str(exc)) from exc
    except DocumentTooLong as exc:
        raise _refusal(413, "document_too_long", str(exc)) from exc
    row = await repo.insert_document(
        conversation_id,
        principal.user_id,
        _name(file.filename),
        attached.media_type,
        attached.data,
        hashlib.sha256(attached.data).hexdigest(),
        attached.pages,
    )
    return DocumentRead.model_validate(row)


@router.get("")
async def list_documents(
    conversation_id: UUID,
    request: Request,
    principal: Principal = Depends(get_principal),
) -> list[DocumentRead]:
    await _owned(request, conversation_id, principal)
    rows = await _services(request).repo.list_documents(conversation_id)
    return [DocumentRead.model_validate(row) for row in rows]


@router.delete("/{document_id}", status_code=204)
async def remove_document(
    conversation_id: UUID,
    document_id: UUID,
    request: Request,
    principal: Principal = Depends(get_principal),
) -> Response:
    await _owned(request, conversation_id, principal)
    if not await _services(request).repo.delete_document(conversation_id, document_id):
        raise _refusal(404, "document_not_found", "Document not found")
    return Response(status_code=204)
