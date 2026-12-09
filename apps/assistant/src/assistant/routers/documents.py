"""Files attached to a conversation (``assistant.documents``): attach a PDF
or an image, list the conversation's files, remove one.

A file is read in a sandboxed child process when it is attached: a PDF's text
page by page, an image normalized; scanned text and images are read by OCR
when an answer opens the page (``assistant.documents.attach``). A run lists
the conversation's files in its note and reads them with ``document.read``.

The upload's body is read by the route itself, not by FastAPI, which would
parse all of it before any check: the caller, the conversation and its count
of files are checked first, a slot is taken, and the body is read only up to
the size a file may have (``_form``), so a body of any size is refused once it
has grown past that, before more of it is read or stored.
"""

import asyncio
import hashlib
import weakref
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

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
#: Bytes a body may hold on top of the file: the multipart framing, the
#: part's headers and its file name.
MULTIPART_ALLOWANCE = 64 * 1024
#: Uploads read and attached at once. One waiting for a slot has none of its
#: file read yet, so the files held in memory are bounded.
UPLOAD_SLOTS = 4
#: The body as the route reads it (``openapi_extra``): one file, ``file``.
UPLOAD_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}

#: One limit per event loop: a semaphore belongs to the loop it waited in.
_slots: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)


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


def _slot() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    slot = _slots.get(loop)
    if slot is None:
        slot = _slots[loop] = asyncio.Semaphore(UPLOAD_SLOTS)
    return slot


def _too_large() -> HTTPException:
    return _refusal(
        413,
        "document_too_large",
        f"A file may be at most {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB.",
    )


def _no_file() -> RequestValidationError:
    """As FastAPI answers a form without its ``file`` field."""
    return RequestValidationError(
        [{"type": "missing", "loc": ("body", "file"), "msg": "Field required"}]
    )


class _TooLarge(MultiPartException):
    """The body has grown past what a file and its framing may take. A
    ``MultiPartException``, so the parser closes the file it spooled."""


async def _bounded(request: Request, most: int) -> AsyncGenerator[bytes, None]:
    """The request's body, chunk by chunk, whatever its Content-Length says:
    ``_TooLarge`` once more than ``most`` bytes have arrived."""
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > most:
            raise _TooLarge("The body is too large.")
        yield chunk


async def _form(request: Request) -> FormData:
    """The multipart body, read up to ``MAX_DOCUMENT_BYTES`` and
    ``MULTIPART_ALLOWANCE``; one file at most."""
    async with aclosing(
        _bounded(request, MAX_DOCUMENT_BYTES + MULTIPART_ALLOWANCE)
    ) as stream:
        parser = MultiPartParser(request.headers, stream, max_files=1, max_fields=10)
        try:
            return await parser.parse()
        except _TooLarge as exc:
            raise _too_large() from exc
        except MultiPartException as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        except ClientDisconnect as exc:
            # As FastAPI answers a body it could not read.
            raise HTTPException(
                status_code=400, detail="There was an error parsing the body"
            ) from exc


@router.post("", status_code=201, openapi_extra=UPLOAD_BODY)
async def attach_document(
    conversation_id: UUID,
    request: Request,
    principal: Principal = Depends(get_principal),
) -> DocumentRead:
    services = _services(request)
    repo = services.repo
    conversation = await _owned(request, conversation_id, principal)
    await _require_access(repo, conversation, principal.user_id)
    if (
        len(await repo.list_documents(conversation_id))
        >= MAX_DOCUMENTS_PER_CONVERSATION
    ):
        raise _refusal(
            409,
            "too_many_documents",
            f"A conversation holds at most {MAX_DOCUMENTS_PER_CONVERSATION} files.",
        )
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise _no_file()
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_DOCUMENT_BYTES + MULTIPART_ALLOWANCE:
        raise _too_large()

    async with _slot():
        form = await _form(request)
        try:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise _no_file()
            name = _name(file.filename)
            data = await file.read(MAX_DOCUMENT_BYTES + 1)
        finally:
            await form.close()
        if len(data) > MAX_DOCUMENT_BYTES:
            raise _too_large()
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
            name,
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


@router.get("/{document_id}/image")
async def document_image(
    conversation_id: UUID,
    document_id: UUID,
    request: Request,
    principal: Principal = Depends(get_principal),
) -> Response:
    """An attached image as stored (a JPEG), for the chat to show it to its
    owner; a PDF has no picture here."""
    await _owned(request, conversation_id, principal)
    repo = _services(request).repo
    listed = {str(row["id"]): row for row in await repo.list_documents(conversation_id)}
    row = listed.get(str(document_id))
    if row is None or not str(row.get("media_type") or "").startswith("image/"):
        raise _refusal(404, "document_not_found", "Document not found")
    data = await repo.document_data(conversation_id, document_id)
    if data is None:
        raise _refusal(404, "document_not_found", "Document not found")
    return Response(
        content=data,
        media_type=str(row["media_type"]),
        headers={"Cache-Control": "private, max-age=3600"},
    )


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
